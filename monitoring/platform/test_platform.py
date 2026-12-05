import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).parent))
from config import render
from gateway import Handler, NoRedirect
from install import get_secret
from grafana_check import check_grafana
import host


def free_port():
    with socket.socket() as stream:
        stream.bind(('127.0.0.1', 0))
        return stream.getsockname()[1]


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return response.read().decode()
    except urllib.error.HTTPError as error:
        error.close()
        raise


class PlatformTests(unittest.TestCase):
    def test_instrumentation_is_repeatable_and_preserves_node_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous_root = host.ROOT
            self.addCleanup(setattr, host, 'ROOT', previous_root)
            host.ROOT = root
            (root / 'runtime.cjs').write_bytes(Path(__file__).with_name('runtime.cjs').read_bytes())
            entry = root / 'app.cjs'
            entry.write_text('console.log(process.env.NODE_OPTIONS)')
            wrapper = root / 'start.sh'
            wrapper.write_text('#!/bin/bash\nexport NODE_OPTIONS="--max-old-space-size=192"\nexec node "' + str(entry) + '"\n')
            config = dict(directory=str(root), wrapper='start.sh', entry='app.cjs', name='fixture', runtime_port=free_port())
            self.assertTrue(host.instrument(config))
            self.assertFalse(host.instrument(config))
            output = subprocess.check_output(['bash', str(wrapper)], text=True, timeout=5)
            self.assertIn('--max-old-space-size=192', output)
            self.assertEqual(output.count('--require='), 1)

    def test_credentials_are_scoped_and_duplicates_rejected(self):
        def item(app):
            return {'name': 'PUSHOVER_USER_KEY', 'fields': [{'name': 'Apps', 'value': app}], 'login': {'password': 'test-only'}}
        with self.assertRaises(RuntimeError):
            get_secret([item('top-scores')], 'PUSHOVER_USER_KEY')
        self.assertEqual(get_secret([item('monitoring')], 'PUSHOVER_USER_KEY'), 'test-only')
        with self.assertRaises(RuntimeError):
            get_secret([item('monitoring'), item('monitoring')], 'PUSHOVER_USER_KEY')

    def test_reverse_roles_and_missing_watchdog(self):
        for monitor, target in [('mini', 'sky'), ('sky', 'mini')]:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                render(root, monitor, target, '100.64.0.2', '100.64.0.1', [{'name': 'app', 'public_url': 'https://example.com'}])
                config = json.loads((root / 'prometheus.json').read_text())
                self.assertEqual(config['global']['external_labels']['monitor'], monitor)
                self.assertEqual(config['global']['scrape_failure_log_file'], str(root / 'logs/scrape-failures.log'))
                self.assertEqual(config['scrape_configs'][0]['static_configs'][0]['labels']['host'], target)
                am = json.loads((root / 'alertmanager.json').read_text())
                self.assertEqual(am['route']['routes'][0]['receiver'], 'silent')
                render(root, monitor, target, '100.64.0.2', '100.64.0.1', [], watchdog=True)
                am = json.loads((root / 'alertmanager.json').read_text())
                receiver = next(x for x in am['receivers'] if x['name'] == 'watchdog')
                self.assertFalse(receiver['webhook_configs'][0]['send_resolved'])
                self.assertTrue(receiver['webhook_configs'][0]['url_file'].endswith(monitor.upper()))

    def test_grafana_validation_rejects_empty_dashboards(self):
        class EmptyGrafana(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'[]')
            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), EmptyGrafana)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaisesRegex(RuntimeError, 'Grafana dashboards missing'):
                check_grafana(f'http://127.0.0.1:{server.server_port}', 'fixture')
        finally:
            server.shutdown()
            server.server_close()

    def test_aiops_receiver_survives_regeneration_without_replacing_notifications(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = {'url': 'http://127.0.0.1:19444/webhooks/alertmanager',
                      'token_file': '/private/aiops/webhook-token'}
            (root/'aiops.json').write_text(json.dumps(marker))
            for _ in range(2):
                render(root, 'mini', 'sky', '100.64.0.2', '100.64.0.1', [], watchdog=True)
                am = json.loads((root/'alertmanager.json').read_text())
                self.assertEqual(am['route']['receiver'], 'pushover')
                route = next(r for r in am['route']['routes'] if r.get('continue'))
                self.assertEqual(route['receiver'], 'aiops')
                self.assertIn('alertname!~"MonitoringWatchdog|AIOpsPipelineCanary"', route['matchers'])
                self.assertEqual(am['route']['routes'][-1], {'receiver':'pushover','group_by':['host','severity'],'group_interval':'15m'})
                self.assertEqual(am['route']['routes'][0]['matchers'], ['alertname="AIOpsPipelineCanary"'])
                self.assertEqual(sum(r['name']=='aiops' for r in am['receivers']), 1)
                self.assertTrue(any(r['name']=='watchdog' for r in am['receivers']))
                receiver = next(r for r in am['receivers'] if r['name']=='aiops')
                self.assertEqual(receiver['webhook_configs'][0]['http_config']['authorization']['credentials_file'],
                                 marker['token_file'])

    def test_local_application_alerts_skip_duplicate_pushover_and_email_mirrors_pushover(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'secrets').mkdir()
            render(root, 'sky', 'mini', '100.64.0.2', '100.64.0.1', [], local_services=['top-scores', 'healthcheck'])
            am = json.loads((root / 'alertmanager.json').read_text())
            pushover = next(r for r in am['receivers'] if r['name'] == 'pushover')
            self.assertNotIn('email_configs', pushover)
            self.assertFalse(any('service=~' in m for r in am['route']['routes'] for m in r.get('matchers', [])))
            (root / 'aiops.json').write_text(json.dumps({'url': 'http://127.0.0.1:19444/webhooks/alertmanager', 'token_file': '/private/token'}))
            (root / 'secrets/SMTP_PASSWORD').write_text('x')
            render(root, 'sky', 'mini', '100.64.0.2', '100.64.0.1', [], local_services=['top-scores', 'healthcheck'])
            am = json.loads((root / 'alertmanager.json').read_text())
            routes = am['route']['routes']
            local = routes[1]
            self.assertEqual(local['receiver'], 'aiops')
            self.assertNotIn('continue', local)
            self.assertEqual(local['matchers'][:2], ['host="sky"', 'service=~"healthcheck|top-scores"'])
            self.assertEqual(routes[0]['matchers'], ['alertname="AIOpsPipelineCanary"'])
            self.assertTrue(routes[2].get('continue'))
            pushover = next(r for r in am['receivers'] if r['name'] == 'pushover')
            email = pushover['email_configs'][0]
            self.assertEqual(email['to'], 'mike.wagstaff@gmail.com')
            self.assertNotIn('alerts@skynolimit.dev', email['to'])
            self.assertTrue(email['send_resolved'])
            self.assertEqual(email['auth_password_file'], str(root / 'secrets/SMTP_PASSWORD'))
            ref = 'INC-{{ slice .Fingerprint 0 8 }}-{{ .StartsAt.UTC.Format "20060102T1504Z" }}'
            self.assertIn(ref, email['headers']['Subject'])
            self.assertTrue(email['headers']['Subject'].startswith(
                '[{{ .Status | toUpper }}] {{ if eq .Status "resolved" }}Resolved:{{ else }}Firing:{{ end }} '))
            self.assertIn(ref, email['text'])
            self.assertIn(ref, email['html'])
            self.assertIn('<li style="margin:0 0 12px;padding-left:4px;"><strong>Ref:</strong>', email['html'])
            self.assertIn(ref, pushover['pushover_configs'][0]['message'])

    def test_dashboard_hostname_and_host_metrics_scope(self):
        for target_os in ('linux', 'darwin'):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                render(root, 'observer', 'target', '100.64.0.2', '100.64.0.1', [],
                       hostname='observer.example.ts.net', target_os=target_os)
                self.assertIn('root_url = http://observer.example.ts.net:13000/', (root/'grafana.ini').read_text())
                am = json.loads((root/'alertmanager.json').read_text())
                self.assertEqual(am['receivers'][1]['pushover_configs'][0]['url'], 'http://observer.example.ts.net:13000/d/monitoring-fleet')
                dashboard = json.loads((root/'grafana/dashboards/host.json').read_text())
                titles = [panel['title'] for panel in dashboard['panels']]
                self.assertEqual('Available memory (Linux)' in titles, target_os == 'linux')
                self.assertEqual('Memory by type (macOS)' in titles, target_os == 'darwin')
                for panel in dashboard['panels']:
                    self.assertIn('kind="host"', panel['targets'][0]['expr'])

    def test_gateway_rejects_unlisted_clients_and_urls(self):
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.routes = {}
        server.allowed = set()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}'
            with self.assertRaises(urllib.error.HTTPError) as result:
                get(url + '/node')
            self.assertEqual(result.exception.code, 403)
            server.allowed.add('127.0.0.1')
            with self.assertRaises(urllib.error.HTTPError) as result:
                get(url + '/?target=http://169.254.169.254')
            self.assertEqual(result.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()

    def test_planned_starts_are_one_use_and_crashes_still_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / 'runtime.cjs'
            runtime.write_bytes(Path(__file__).with_name('runtime.cjs').read_bytes())
            entry = root / 'app.cjs'
            entry.write_text('setInterval(()=>{},1000)')
            port = free_port()
            state = root / 'runtime-state'
            state.mkdir()
            marker = state / f'{port}.planned.json'
            env = dict(os.environ, MONITORING_ENTRY=str(entry), MONITORING_PORT=str(port))
            def start():
                process = subprocess.Popen(['node', '--require', str(runtime), str(entry)], env=env,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    for _ in range(50):
                        try:
                            return get(f'http://127.0.0.1:{port}/metrics')
                        except OSError:
                            time.sleep(.05)
                    self.fail('Runtime did not start')
                finally:
                    process.terminate()
                    process.wait(timeout=5)
            self.assertIn('monitoring_unplanned_restarts_15m 0', start())
            for _ in range(3):
                marker.write_text(json.dumps(dict(startsAt=time.time()-1, endsAt=time.time()+180)))
                self.assertIn('monitoring_unplanned_restarts_15m 0', start())
                self.assertFalse(marker.exists())
            for count in range(1,4):
                self.assertIn(f'monitoring_unplanned_restarts_15m {count}', start())
            # Expired markers cannot excuse a crash; old crashes age out.
            marker.write_text(json.dumps(dict(startsAt=time.time()-300, endsAt=time.time()-1)))
            self.assertIn('monitoring_unplanned_restarts_15m 4', start())
            (state / f'{port}.json').write_text(json.dumps(dict(unexpectedStarts=[time.time()-901])))
            self.assertIn('monitoring_unplanned_restarts_15m 1', start())
            (state / f'{port}.json').write_text('invalid')
            self.assertNotIn('monitoring_unplanned_restarts_15m', start())

    def test_runtime_metrics_match_real_http_and_stable_start_time(self):
        with tempfile.TemporaryDirectory() as directory:
            entry = Path(directory) / 'server.cjs'
            app_port, metrics_port = free_port(), free_port()
            entry.write_text("""globalThis[Symbol.for('top-scores.fplUpdating')] = () => true;
              require('http').createServer((q,s)=>{
                if(q.url==='/update') s.setHeader('X-FPL-Maintenance','confirmed');
                s.statusCode=['/update','/error'].includes(q.url)?503:200;
                s.end('ok');
              }).listen(Number(process.env.PORT),'127.0.0.1');""")
            env = dict(os.environ, PORT=str(app_port), MONITORING_ENTRY=str(entry), MONITORING_PORT=str(metrics_port))
            runtime = Path(directory) / 'runtime.cjs'
            runtime.write_bytes(Path(__file__).with_name('runtime.cjs').read_bytes())
            process = subprocess.Popen(['node', '--require', str(runtime), str(entry)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                metrics_url = f'http://127.0.0.1:{metrics_port}/metrics'
                for _ in range(50):
                    try:
                        before = get(metrics_url)
                        break
                    except OSError:
                        time.sleep(.05)
                else:
                    self.fail('Node metrics failed to start')
                request = urllib.request.Request(f'http://127.0.0.1:{app_port}/ok?secret=not-for-logs', headers={'X-Request-ID':'12345678-1234-1234-1234-123456789abc'})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.headers['X-Request-ID'], '12345678-1234-1234-1234-123456789abc')
                    response.read()
                get(f'http://127.0.0.1:{app_port}/healthcheck')
                with self.assertRaises(urllib.error.HTTPError):
                    get(f'http://127.0.0.1:{app_port}/error')
                with self.assertRaises(urllib.error.HTTPError):
                    get(f'http://127.0.0.1:{app_port}/update')
                after = get(metrics_url)
                self.assertIn('monitoring_fpl_updating 1', after)
                self.assertIn('monitoring_fpl_maintenance_responses_total 1', after)
                self.assertIn('monitoring_http_unexpected_5xx_total 1', after)
                self.assertIn('monitoring_http_requests_total{status="200"} 1', after)
                self.assertIn('monitoring_http_requests_total{status="503"} 2', after)
                self.assertIn('monitoring_http_request_duration_seconds_count 3\n', after)
                start = lambda text: next(line for line in text.splitlines() if line.startswith('monitoring_process_start_time_seconds '))
                self.assertEqual(start(before), start(after))
                self.assertIn('monitoring_heap_limit_bytes ', after)
                self.assertNotIn('/ok', after)
            finally:
                process.terminate()
                process.wait(timeout=5)
                process.stderr.close()
                output = process.stdout.read().decode()
                process.stdout.close()
                records = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
                self.assertEqual(len(records), 3)
                self.assertEqual(records[2]["reason"], "fpl_updating")
                self.assertEqual(records[0]['request_id'], '12345678-1234-1234-1234-123456789abc')
                self.assertEqual(records[0]['path'], '/ok')
                self.assertEqual(records[1]['level'], 'error')
                self.assertNotIn('not-for-logs', output)


if __name__ == '__main__':
    unittest.main()


class MongoBackupMetricFilterTests(unittest.TestCase):
    def test_backup_alert_metrics_survive_auxiliary_filter(self):
        import re
        config = json.loads(Path(__file__).with_name('auxiliary-mini.json').read_text())
        # Locate the scrape job independently of the surrounding config layout.
        def objects(value):
            if isinstance(value, dict):
                yield value
                for child in value.values():
                    yield from objects(child)
            elif isinstance(value, list):
                for child in value:
                    yield from objects(child)
        job = next(x for x in objects(config) if x.get('job_name') == 'aux-node-2')
        keep = next(x['regex'] for x in job['metric_relabel_configs'] if x.get('action') == 'keep')
        for metric in ('mongo_backup_last_success_timestamp_seconds',
                       'mongo_backup_restore_test_last_success_timestamp_seconds', 'mac_sleep_events_24h'):
            self.assertIsNotNone(re.fullmatch(keep, metric), metric)
        self.assertIsNone(re.fullmatch(keep, 'node_cpu_seconds_total'))
