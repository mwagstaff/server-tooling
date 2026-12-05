"""Shared Prometheus, Alertmanager and Grafana configuration (JSON is valid YAML)."""
import json
from pathlib import Path
from application_rules import application_rules


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')


def alert(name, expr, duration, summary, severity='warning'):
    return dict(alert=name, expr=expr, **{'for': duration},
                labels={'severity': severity},
                annotations={'summary': summary,
                             'description': '{{ $labels.host }} / {{ $labels.service }}: {{ printf "%.3g" $value }}',
                             'runbook_url': 'https://github.com/mwagstaff/server-tooling/tree/main/monitoring/platform#alerts'})


def make_rules(services, target, aiops=False, monitor=None, logging=False):
    rules = [dict(alert='MonitoringWatchdog', expr='vector(1)', labels={'severity': 'none'})]
    rules += [
        alert('MetricsAccessUnavailable', 'up{kind="host"} == 0', '3m', 'Cannot collect host metrics from {{ $labels.host }}', 'critical'),
        alert('RuntimeUnavailable', 'up{kind="runtime"} == 0', '3m', '{{ $labels.service }} runtime metrics unavailable', 'critical'),
        alert('AppMetricsUnavailable', 'up{kind="app"} == 0', '5m', '{{ $labels.service }} application metrics unavailable'),
        alert('SharedPublicOutage', 'count by(host) (probe_success{kind="public"} == 0) >= 2', '45s', 'Multiple public services unavailable on {{ $labels.host }}', 'critical'),
        alert('PublicEndpointUnavailable', 'probe_success{kind="public"} == 0', '2m', '{{ $labels.service }} public endpoint failed', 'critical'),
        alert('PublicProbeUnavailable', 'up{kind="public"} == 0', '3m', 'Cannot run public check for {{ $labels.service }}'),
        alert('HostCpuPressure', '1 - avg by (host) (rate(node_cpu_seconds_total{mode="idle"}[5m])) > 0.90', '15m', 'Sustained CPU pressure on {{ $labels.host }}'),
        alert('HostMemoryPressure', 'node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes < 0.10', '10m', 'Less than 10% memory available on {{ $labels.host }}'),
        alert('MacMemoryPressure', '(node_memory_free_bytes + node_memory_inactive_bytes) / node_memory_total_bytes < 0.10 and rate(node_memory_swapped_out_bytes_total[5m]) > 1048576', '10m', 'Low reclaimable memory with sustained swap-out on {{ $labels.host }}'),
        alert('HostIoPressure', 'avg by (host) (rate(node_cpu_seconds_total{mode="iowait"}[5m])) > 0.20', '10m', 'Sustained I/O wait on {{ $labels.host }}'),
        alert('HostOomKill', 'increase(node_vmstat_oom_kill[10m]) > 0', '0m', 'Kernel killed a process for memory exhaustion on {{ $labels.host }}', 'critical'),
        alert('DiskSpaceLow', 'node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|devtmpfs"} / node_filesystem_size_bytes < 0.15 and node_filesystem_readonly == 0', '10m', 'Disk space below 15% on {{ $labels.host }}'),
        alert('DiskSpaceCritical', 'node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|devtmpfs"} / node_filesystem_size_bytes < 0.05 and node_filesystem_readonly == 0', '2m', 'Disk space below 5% on {{ $labels.host }}', 'critical'),
        alert('DiskWillFill', 'predict_linear(node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs|devtmpfs"}[6h], 86400) < 0 and node_filesystem_readonly == 0', '30m', 'Disk may fill within 24 hours on {{ $labels.host }}'),
        alert('HeapPressure', 'monitoring:heap_ratio > 0.85', '10m', '{{ $labels.service }} heap usage above 85% of limit'),
        alert('HeapCritical', 'monitoring:heap_ratio > 0.95', '3m', '{{ $labels.service }} heap usage above 95% of limit', 'critical'),
        alert('RestartLoop', '(monitoring_unplanned_restarts_15m >= 3) or ((changes(monitoring_process_start_time_seconds[15m]) >= 3) unless monitoring_unplanned_restarts_15m)', '0m', '{{ $labels.service }} restarted unexpectedly at least 3 times in 15 minutes', 'critical'),
        alert('HttpErrors', 'monitoring:http_actionable_5xx_ratio5m > 0.05 and on(host,service) monitoring:http_requests5m >= 100', '5m', '{{ $labels.service }} HTTP 5xx responses exceed 5% ({{ $value | humanizePercentage }})', 'critical'),
        alert('HttpAbortedRequests', 'monitoring:http_abort_ratio5m > 0.05 and on(host,service) monitoring:http_requests5m >= 100', '5m', '{{ $labels.service }} incomplete responses exceed 5% ({{ $value | humanizePercentage }}); inspect client/proxy cancellations'),
        alert('CertificateExpiring', 'probe_ssl_earliest_cert_expiry - time() < 14 * 86400', '30m', '{{ $labels.service }} certificate expires within 14 days'),
        alert('MonitoringRuleFailures', 'increase(prometheus_rule_evaluation_failures_total[2m]) > 0', '5m', 'Monitoring rule evaluations failing', 'critical'),
        alert('MonitoringNotificationFailures', 'increase(alertmanager_notifications_failed_total[2m]) > 0', '5m', 'Sustained notification failures via {{ $labels.integration }} ({{ $labels.reason }})', 'critical'),
        alert('MonitoringComponentUnavailable', 'up{kind="monitor"} == 0', '3m', 'Monitoring component {{ $labels.job }} unavailable', 'critical'),
    ]
    if logging:
        rules += [
            alert('LogCollectorUnavailable', 'up{kind="logging"} == 0', '3m', 'Log collection metrics unavailable on {{ $labels.host }}'),
            alert('LogPipelineStalled', 'time() - logging_canary_timestamp_seconds > 300', '3m', 'No recent end-to-end log canary from {{ $labels.host }}'),
            alert('LogEntriesDropped', 'sum by(host,service) (increase(loki_process_dropped_lines_total{kind="logging"}[5m])) > 0 or sum by(host,service) (increase(loki_write_dropped_entries_total{kind="logging"}[5m])) > 0', '1m', 'Log entries are being dropped on {{ $labels.host }}'),
            alert('LogStorageSpaceLow', 'logging_disk_free_bytes < 10737418240', '5m', 'Log storage host {{ $labels.host }} has less than 10 GiB free'),
        ]
        missing = alert('LogTelemetryMissing',
            'absent(up{kind="logging",job="alloy"}) or absent(up{kind="logging",job="logs-health"}) or '
            '(up{kind="logging",job="logs-health"} == 1 unless on(host,service) logging_canary_timestamp_seconds) or '
            '(up{kind="logging",job="logs-health"} == 1 unless on(host,service) logging_disk_free_bytes)',
            '3m', 'Required log collection targets or telemetry are missing')
        missing['labels'].update(host=target, service='logging')
        rules.append(missing)
    rules += application_rules(services, target, alert)
    if aiops:
        rules.append(dict(alert='AIOpsPipelineCanary', expr='vector(1)', labels={'severity':'none','host':monitor,'service':'aiops'}))
        for name, expr, duration, summary in [
            ('AIOpsUnavailable', 'up{kind="aiops"} == 0', '2m', 'AIOps responder unavailable'),
            ('AIOpsWebhookStalled', 'time() - aiops_webhook_canary_timestamp_seconds > 180', '3m', 'Alertmanager to AIOps delivery canary missing'),
            ('AIOpsEmailIntakeStalled', '(time() - aiops_queue_poll_timestamp_seconds > 120) and on(host,service) aiops_email_enabled == 1', '3m', 'AIOps cannot poll its email queue'),
            ('AIOpsEmailCanaryMissing', '(time() - aiops_email_canary_timestamp_seconds > 900) and on(host,service) aiops_email_enabled == 1', '5m', 'Cloudflare to AIOps queue canary missing'),
            ('AIOpsReconciliationStalled', 'time() - aiops_reconcile_timestamp_seconds > 180', '3m', 'AIOps cannot reconcile current alerts'),
            ('AIOpsProcessingStalled', 'aiops_incident_oldest_seconds > 1200', '5m', 'AIOps incidents have waited over twenty minutes'),
            ('AIOpsNotificationFailures', 'aiops_notifications_failed > 0', '5m', 'AIOps summary delivery is failing'),
            ('AIOpsNotificationBacklog', '(aiops_notifications_overdue or aiops_notifications_pending) > 0', '15m', 'AIOps summaries remain undelivered'),
            ('ServiceHealthFailing', 'aiops_service_healthy == 0', '3m', '{{ $labels.service }} dashboard health checks are failing'),
            ('ServiceHealthStale', 'time() - aiops_service_checked_timestamp_seconds > 90', '3m', '{{ $labels.service }} health checks are stale'),
        ]:
            rules.append(alert(name, expr, duration, summary, 'critical'))
        missing = alert('AIOpsTargetMissing', 'absent(up{kind="aiops"})', '3m', 'AIOps disappeared from monitoring', 'critical')
        missing['labels'].update(host=target, service='aiops')
        rules.append(missing)
        required=['aiops_webhook_canary_timestamp_seconds','aiops_reconcile_timestamp_seconds',
                  'aiops_queue_poll_timestamp_seconds','aiops_email_canary_timestamp_seconds',
                  'aiops_email_enabled','aiops_incident_oldest_seconds','aiops_notifications_pending','aiops_notifications_failed']
        missing = alert('AIOpsTelemetryMissing', ' or '.join(
            '(up{kind="aiops"} == 1 unless on(host) ' + metric + ')' for metric in required),
            '3m', 'AIOps responds to scrapes but required telemetry is missing', 'critical')
        missing['labels'].update(host=target,service='aiops')
        missing['annotations']['description']=target + ' / aiops: {{ printf "%.3g" $value }}'
        rules.append(missing)
    for service in services:
        labels = '{host="' + target + '",service="' + service['name'] + '",kind="runtime"}'
        missing = alert('RuntimeTargetMissing', 'absent(up' + labels + ')', '5m', service['name'] + ' disappeared from scrape inventory', 'critical')
        missing['labels'].update(host=target, service=service['name'])
        rules.append(missing)
        if service.get('latency_p95_seconds'):
            latency = alert('HttpLatencyHigh', 'monitoring:http_p95_seconds{host="' + target + '",service="' + service['name'] + '"} > ' + str(service['latency_p95_seconds']) + ' and on(host,service) monitoring:http_requests5m >= 100', '10m', service['name'] + ' p95 latency above established threshold')
            latency['labels'].update(host=target, service=service['name'])
            rules.append(latency)
    records = [
        ('monitoring:http_requests5m', 'sum by(host,service) (increase(monitoring_http_request_duration_seconds_count[5m]))'),
        ('monitoring:http_rps5m', 'sum by(host,service) (rate(monitoring_http_request_duration_seconds_count[5m]))'),
        ('monitoring:http_error_ratio5m', '(sum by(host,service) (rate(monitoring_http_requests_total{status=~"5..|aborted"}[5m])) or on(host,service) (0 * sum by(host,service) (rate(monitoring_http_request_duration_seconds_count[5m])))) / sum by(host,service) (rate(monitoring_http_request_duration_seconds_count[5m]))'),
        ('monitoring:heap_ratio', 'monitoring_heap_used_bytes / monitoring_heap_limit_bytes'),
    ]
    for label, status in [('5xx', '5..'), ('abort', 'aborted')]:
        records.append((f'monitoring:http_{label}_ratio5m', '(sum by(host,service) (rate(monitoring_http_requests_total{status=~"' + status + '"}[5m])) or on(host,service) (0 * sum by(host,service) (rate(monitoring_http_request_duration_seconds_count[5m])))) / sum by(host,service) (rate(monitoring_http_request_duration_seconds_count[5m]))'))
    # Keep raw ratios for dashboards. Exclude confirmed updates from both sides
    # so maintenance traffic cannot dilute concurrent failures. Older runtimes
    # continue to use their full 5xx ratio.
    records.append(('monitoring:http_actionable_5xx_ratio5m',
        '(sum by(host,service) (increase(monitoring_http_unexpected_5xx_total[5m])) / '
        'clamp_min(monitoring:http_requests5m - sum by(host,service) (increase(monitoring_fpl_maintenance_responses_total[5m])), 1)) '
        'or on(host,service) monitoring:http_5xx_ratio5m'))
    for quantile in [90, 95, 99]:
        records.append((f'monitoring:http_p{quantile}_seconds', f'histogram_quantile({quantile / 100}, sum by(host,service,le) (rate(monitoring_http_request_duration_seconds_bucket[5m])))'))
    result = {'groups': [{'name': 'monitoring-recordings', 'rules': [dict(record=k, expr=v) for k, v in records]},
                       {'name': 'monitoring-alerts', 'rules': rules}]}
    auxiliary = Path(__file__).with_name('auxiliary-' + str(monitor) + '.json')
    if auxiliary.exists():
        result['groups'] += json.loads(auxiliary.read_text())['groups']
    return result


# Shared with AIOps (lib/alerts.ts incidentRef): Alertmanager fingerprint prefix + UTC start.
INCIDENT_REF = 'INC-{{ slice .Fingerprint 0 8 }}-{{ .StartsAt.UTC.Format "20060102T1504Z" }}'
ALERT_EMAIL_TO = 'mike.wagstaff@gmail.com'
ALERT_EMAIL_TEXT = (
    '{{ .Status | toUpper }}: {{ .CommonLabels.host }} / {{ .CommonLabels.service }} / {{ .CommonLabels.alertname }}\n'
    '{{ range .Alerts }}\n'
    'Ref: ' + INCIDENT_REF + '\n'
    'Status: {{ .Status }}\n'
    'Started: {{ .StartsAt.UTC.Format "2006-01-02 15:04:05 MST" }}\n'
    '{{ if eq .Status "resolved" }}Ended: {{ .EndsAt.UTC.Format "2006-01-02 15:04:05 MST" }}\n{{ end }}'
    'Summary: {{ .Annotations.summary }}\n'
    '{{ with .Annotations.description }}Description: {{ . }}\n{{ end }}'
    '{{ with .Annotations.runbook_url }}Runbook: {{ . }}\n{{ end }}'
    'Labels:{{ range .Labels.SortedPairs }} {{ .Name }}={{ .Value }}{{ end }}\n'
    '{{ end }}\n'
    'Dashboards: DASHBOARD_URL\n'
    'AIOps incidents for this alert quote the same Ref.\n'
)
# Same spaced-bullet layout as AIOps summaryHtml (aiops/lib/notifications.ts).
# Alertmanager renders email HTML with html/template, so alert values are escaped.
_LI = '<li style="margin:0 0 12px;padding-left:4px;"><strong>{}:</strong> {}</li>'
_UL = '<ul style="margin:0;padding-left:24px;">{}</ul>'
ALERT_EMAIL_HTML = (
    '<html><body><div style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.6;max-width:720px;">'
    + _UL.format(
        _LI.format('Status', '{{ .Status | toUpper }}')
        + _LI.format('Alert', '{{ .CommonLabels.host }} · {{ .CommonLabels.service }} · {{ .CommonLabels.alertname }}')
        + _LI.format('Dashboards', '<a href="DASHBOARD_URL">Open monitoring dashboards</a>'))
    + '{{ range .Alerts }}<hr style="border:0;border-top:1px solid #ddd;margin:16px 0;">'
    + _UL.format(
        _LI.format('Ref', INCIDENT_REF)
        + _LI.format('Status', '{{ .Status }}')
        + _LI.format('Summary', '{{ .Annotations.summary }}')
        + '{{ with .Annotations.description }}' + _LI.format('Description', '{{ . }}') + '{{ end }}'
        + _LI.format('Started', '{{ .StartsAt.UTC.Format "2006-01-02 15:04:05 MST" }}')
        + '{{ if eq .Status "resolved" }}' + _LI.format('Ended', '{{ .EndsAt.UTC.Format "2006-01-02 15:04:05 MST" }}') + '{{ end }}'
        + '{{ with .Annotations.runbook_url }}' + _LI.format('Runbook', '<a href="{{ . }}">Open runbook</a>') + '{{ end }}'
        + _LI.format('Labels', '{{ range $i, $p := .Labels.SortedPairs }}{{ if $i }}, {{ end }}{{ $p.Name }}={{ $p.Value }}{{ end }}'))
    + '{{ end }}<hr style="border:0;border-top:1px solid #ddd;margin:16px 0;">'
    '<p style="margin:0;color:#666;">AIOps incidents for these alerts quote the same Ref.</p></div></body></html>'
)


def render(root, monitor, target, target_ip, monitor_ip, services, watchdog=False, hostname=None, target_os=None, local_services=()):
    root = Path(root)
    dashboard_host = hostname or monitor_ip
    endpoint = f'{target_ip}:19443'
    jobs = []
    def scrape(job, kind, service, address, path='/metrics'):
        jobs.append({'job_name': job, 'metrics_path': path, 'scrape_timeout': '10s',
                     'static_configs': [{'targets': [address], 'labels': {'host': target, 'service': service, 'kind': kind}}]})
    scrape('host', 'host', 'host', endpoint, '/node')
    scrape('events', 'events', 'host', endpoint, '/events')
    for service in services:
        name = service['name']
        scrape('runtime-' + name, 'runtime', name, endpoint, '/runtime/' + name)
        if service.get('metrics_path'):
            scrape('app-' + name, 'app', name, endpoint, '/app/' + name)
    public_services = list(services)
    if target == 'mini':
        public_services.append({'name': 'tab1-web', 'public_url': 'https://tab1.net/healthcheck'})
    for service in public_services:
        name = service['name']
        if service.get('public_url'):
            jobs.append({'job_name': 'public-' + name, 'metrics_path': '/probe', 'params': {'module': ['http_2xx']},
                         'static_configs': [{'targets': [service['public_url']], 'labels': {'host': target, 'service': name, 'kind': 'public'}}],
                         'relabel_configs': [{'source_labels': ['__address__'], 'target_label': '__param_target'},
                                             {'source_labels': ['__param_target'], 'target_label': 'instance'},
                                             {'target_label': '__address__', 'replacement': '127.0.0.1:19115'}]})
    if (root / 'logging.json').exists():
        scrape('logs-health', 'logging', 'logging', endpoint, '/logs-health')
        scrape('alloy', 'logging', 'logging', endpoint, '/alloy')
    if (root / 'aiops.json').exists():
        scrape('aiops', 'aiops', 'aiops', endpoint, '/aiops')
        del jobs[-1]['static_configs'][0]['labels']['service']
    for name, port in [('prometheus', 19090), ('alertmanager', 19093), ('blackbox', 19115)]:
        jobs.append({'job_name': name, 'static_configs': [{'targets': [f'127.0.0.1:{port}'], 'labels': {'host': monitor, 'kind': 'monitor', 'service': name}}]})
    auxiliary = Path(__file__).with_name('auxiliary-' + monitor + '.json')
    if auxiliary.exists():
        jobs += json.loads(auxiliary.read_text())['scrape_configs']
    write_json(root / 'prometheus.json', {'global': {'scrape_interval': '15s', 'evaluation_interval': '15s', 'external_labels': {'monitor': monitor},
                                                   'scrape_failure_log_file': str(root / 'logs/scrape-failures.log')},
                                        'rule_files': [str(root / 'rules.json')],
                                        'alerting': {'alertmanagers': [{'static_configs': [{'targets': ['127.0.0.1:19093']}]}]}, 'scrape_configs': jobs})
    write_json(root / 'rules.json', make_rules(services, target, (root / 'aiops.json').exists(), monitor, (root / 'logging.json').exists()))
    write_json(root / 'blackbox.json', {'modules': {'http_2xx': {'prober': 'http', 'timeout': '8s', 'http': {'preferred_ip_protocol': 'ip4', 'follow_redirects': True, 'headers': {'User-Agent': 'ServerToolingMonitoring/1.0'}}}}})
    dashboard_url = f'http://{dashboard_host}:13000/d/monitoring-fleet'
    receivers = [{'name': 'silent'}, {'name': 'pushover', 'pushover_configs': [{
        'user_key_file': str(root / 'secrets/PUSHOVER_USER_KEY'),
        'token_file': str(root / 'secrets/PUSHOVER_API_KEY_MONITORING'),
        'send_resolved': True,
        'priority': '{{ if eq .Status "resolved" }}0{{ else if eq .CommonLabels.severity "critical" }}1{{ else }}0{{ end }}',
        'title': '[{{ .Status | toUpper }}] {{ .CommonLabels.host }} {{ .CommonLabels.service }}',
        'message': '{{ range .Alerts }}{{ .Status }}: {{ .Annotations.summary }}\nRef ' + INCIDENT_REF + '\n{{ end }}',
        'url': dashboard_url, 'url_title': 'Monitoring dashboards',
    }]}]
    # Searchable mirror of every Pushover; sent to Gmail, not the AIOps intake address.
    if (root / 'secrets/SMTP_PASSWORD').exists():
        receivers[1]['email_configs'] = [{
            'to': ALERT_EMAIL_TO, 'from': 'Monitoring <alerts@skynolimit.dev>',
            'smarthost': 'next-smtp.useplunk.com:2587', 'auth_username': 'plunk',
            'auth_password_file': str(root / 'secrets/SMTP_PASSWORD'), 'require_tls': True, 'send_resolved': True,
            # Gmail can group messages whose subjects differ only in bracketed tags.
            # Keep the state in the ordinary subject text too, so recovery is visible.
            'headers': {'Subject': '[{{ .Status | toUpper }}] {{ if eq .Status "resolved" }}Resolved:{{ else }}Firing:{{ end }} {{ .CommonLabels.host }} {{ .CommonLabels.service }} '
                                   '{{ with .CommonLabels.alertname }}{{ . }}{{ else }}{{ .CommonLabels.severity }} alerts{{ end }} · {{ with index .Alerts 0 }}' + INCIDENT_REF + '{{ end }}'
                                   '{{ if gt (len .Alerts) 1 }} ({{ len .Alerts }} alerts){{ end }}',
                        'Auto-Submitted': 'auto-generated'},
            'html': ALERT_EMAIL_HTML.replace('DASHBOARD_URL', dashboard_url),
            'text': ALERT_EMAIL_TEXT.replace('DASHBOARD_URL', dashboard_url),
        }]
    routes = [{'matchers': ['alertname="MonitoringWatchdog"'], 'receiver': 'watchdog' if watchdog else 'silent', 'group_wait': '0s', 'group_interval': '1m', 'repeat_interval': '1m'}]
    routes.append({'matchers': ['alertname="SharedPublicOutage"'], 'receiver': 'pushover', 'group_by': ['host', 'alertname'], 'group_wait': '0s', 'group_interval': '15m'})
    if watchdog:
        receivers.append({'name': 'watchdog', 'webhook_configs': [{'url_file': str(root / 'secrets' / ('HEALTHCHECKS_PING_URL_' + monitor.upper())), 'send_resolved': False}]})
    # Optional private responder; original Pushover/watchdog delivery stays intact.
    if (root / 'aiops.json').exists():
        aiops = json.loads((root / 'aiops.json').read_text())
        receivers.append({'name': 'aiops', 'webhook_configs': [{
            'url': aiops['url'], 'send_resolved': True, 'timeout': '10s',
            'http_config': {'authorization': {'credentials_file': aiops['token_file']}}
        }]})
        routes.insert(0, {'receiver': 'aiops', 'matchers': ['alertname!~"MonitoringWatchdog|AIOpsPipelineCanary"'],
                          'continue': True, 'group_wait': '0s', 'group_interval': '1m',
                          'repeat_interval': '4h'})
        if local_services:
            # Alerts about this host's own applications are relayed by AIOps to the
            # owning peer, whose Alertmanager notifies; local Pushover would duplicate it.
            routes.insert(0, {'receiver': 'aiops', 'matchers': [f'host="{monitor}"', 'service=~"' + '|'.join(sorted(local_services)) + '"',
                                                               'alertname!~"MonitoringWatchdog|AIOpsPipelineCanary"'],
                              'group_wait': '0s', 'group_interval': '1m', 'repeat_interval': '4h'})
        routes.insert(0, {'receiver':'aiops', 'matchers':['alertname="AIOpsPipelineCanary"'],
                          'group_wait':'0s', 'group_interval':'1m', 'repeat_interval':'1m'})
    routes.append({'receiver': 'pushover', 'group_by': ['host', 'severity'], 'group_interval': '15m'})
    write_json(root / 'alertmanager.json', {'global': {'resolve_timeout': '5m'},
        'route': {'receiver': 'pushover', 'group_by': ['host', 'service', 'alertname'], 'group_wait': '30s', 'group_interval': '5m', 'repeat_interval': '4h', 'routes': routes},
        'receivers': receivers,
        'inhibit_rules': [
            {'source_matchers': ['alertname=~"RuntimeUnavailable|PublicEndpointUnavailable|ServiceHealthStale"'], 'target_matchers': ['alertname="ServiceHealthFailing"'], 'equal': ['host', 'service']},
            {'source_matchers': ['alertname="AppCheckFailingLong"'], 'target_matchers': ['alertname="AppCheckFailing"'], 'equal': ['host', 'service', 'check']},
            {'source_matchers': ['alertname="TubeTrackLiveCacheStaleCritical"'], 'target_matchers': ['alertname="TubeTrackLiveCacheStale"'], 'equal': ['host', 'service']},
            {'source_matchers': ['alertname="SharedPublicOutage"'], 'target_matchers': ['alertname="PublicEndpointUnavailable"'], 'equal': ['host']},
            {'source_matchers': ['alertname="MetricsAccessUnavailable"'], 'target_matchers': ['alertname=~"RuntimeUnavailable|AppMetricsUnavailable"'], 'equal': ['host']},
            {'source_matchers': ['alertname="HeapCritical"'], 'target_matchers': ['alertname="HeapPressure"'], 'equal': ['host', 'service']},
            {'source_matchers': ['alertname="DiskSpaceCritical"'], 'target_matchers': ['alertname="DiskSpaceLow"'], 'equal': ['host', 'device', 'mountpoint']}
        ]})
    write_json(root / 'grafana/provisioning/datasources/monitoring.yaml', {'apiVersion': 1, 'datasources': [
        {'name': 'Monitoring Prometheus', 'uid': 'monitoring-prometheus', 'type': 'prometheus', 'access': 'proxy', 'url': 'http://127.0.0.1:19090', 'isDefault': True, 'editable': False},
        {'name': 'Monitoring Alertmanager', 'uid': 'monitoring-alertmanager', 'type': 'alertmanager', 'access': 'proxy', 'url': 'http://127.0.0.1:19093', 'jsonData': {'implementation': 'prometheus'}, 'editable': False},
        {'name': 'Monitoring Alert History', 'uid': 'monitoring-history', 'type': 'yesoreyeram-infinity-datasource', 'access': 'proxy',
         'jsonData': {'allowedHosts': ['http://127.0.0.1:19116'], 'auth_method': 'none'}, 'editable': False}]})
    if (root / 'logging.json').exists():
        logging_config = json.loads((root / 'logging.json').read_text())
        write_json(root / 'grafana/provisioning/datasources/logging.yaml', {'apiVersion': 1, 'datasources': [
            {'name': 'Estate Logs', 'uid': 'monitoring-loki', 'type': 'loki', 'access': 'proxy',
             'url': logging_config['url'], 'basicAuth': True, 'basicAuthUser': 'logs',
             'secureJsonData': {'basicAuthPassword': (root / 'secrets/LOKI_TOKEN').read_text().strip()},
             'jsonData': {'maxLines': 1000}, 'editable': False}]})
    write_json(root / 'grafana/provisioning/dashboards/monitoring.yaml', {'apiVersion': 1, 'providers': [{'name': 'Monitoring', 'folder': 'Monitoring', 'type': 'file', 'updateIntervalSeconds': 30, 'options': {'path': str(root / 'grafana/dashboards')}}]})
    (root / 'grafana.ini').write_text(f'''[server]
http_addr = {monitor_ip}
http_port = 13000
domain = {dashboard_host}
root_url = http://{dashboard_host}:13000/
[paths]
data = {root}/data/grafana
logs = {root}/logs
plugins = {root}/data/grafana/plugins
provisioning = {root}/grafana/provisioning
[security]
admin_user = admin
admin_password = $__file{{{root}/secrets/GRAFANA_PASSWORD}}
[users]
allow_sign_up = false
[auth.anonymous]
enabled = false
''')
    dashboards(root, target_os)


def dashboards(root, target_os=None):
    selector = '{host=~"$host",service=~"$service"}'
    def panel(title, expression, unit='short', description='', legend='{{service}}'):
        return {'title': title, 'type': 'timeseries', 'datasource': {'type': 'prometheus', 'uid': 'monitoring-prometheus'},
                'targets': [{'expr': expression, 'legendFormat': legend, 'refId': 'A'}],
                'fieldConfig': {'defaults': {'unit': unit}, 'overrides': []}, 'description': description}
    def dashboard(slug, title, panels):
        for index, item in enumerate(panels):
            item['id'] = index + 1
            item.setdefault('gridPos', {'x': (index % 2) * 12, 'y': (index // 2) * 8, 'w': 12, 'h': 8})
        if slug == 'fleet':
            for item in panels:
                item['gridPos']['y'] += 17
            panels.insert(0, history_panel())
            panels.insert(1, events_panel())
        write_json(root / f'grafana/dashboards/{slug}.json', {
            'uid': 'monitoring-' + slug, 'title': title, 'schemaVersion': 39, 'version': 1, 'refresh': '30s',
            'time': {'from': 'now-6h', 'to': 'now'}, 'tags': ['monitoring'], 'panels': panels,
            'annotations': {'list': [{'name': 'Host events', 'enable': True, 'hide': False, 'iconColor': '#5794F2',
                                      'datasource': {'type': 'yesoreyeram-infinity-datasource', 'uid': 'monitoring-history'},
                                      'target': events_query(annotations=True)}]},
            'links': [{'title': 'Monitoring dashboards', 'type': 'dashboards', 'tags': ['monitoring']}],
            'templating': {'list': [
                {'name': 'host', 'type': 'query', 'datasource': {'type': 'prometheus', 'uid': 'monitoring-prometheus'}, 'query': 'label_values(up, host)', 'refresh': 1, 'includeAll': True, 'allValue': '.*', 'current': {'text': 'All', 'value': '$__all'}},
                {'name': 'service', 'type': 'query', 'datasource': {'type': 'prometheus', 'uid': 'monitoring-prometheus'}, 'query': 'label_values(up{host=~"$host"}, service)', 'refresh': 1, 'includeAll': True, 'allValue': '.*', 'current': {'text': 'All', 'value': '$__all'}}]}})
    dashboard('fleet', 'Fleet overview', [
        panel('Runtime availability', 'up{kind="runtime",host=~"$host",service=~"$service"}'),
        panel('Public HTTPS availability', 'probe_success' + selector),
        panel('Requests per second', 'monitoring:http_rps5m' + selector, 'reqps'),
        panel('Server errors / aborted requests', 'monitoring:http_error_ratio5m' + selector, 'percentunit'),
        panel('p95 response time', 'monitoring:http_p95_seconds' + selector, 's'),
        panel('Heap used / V8 limit', 'monitoring:heap_ratio' + selector, 'percentunit'),
        panel('Active alerts', 'ALERTS{alertstate="firing",alertname!="MonitoringWatchdog"}')])
    dashboard('service', 'Service health', [
        panel('HTTP responses by status', 'sum by(service,status) (rate(monitoring_http_requests_total' + selector + '[5m]))', 'reqps', legend='{{service}} · {{status}}'),
        panel('HTTP latency p90 / p95 / p99', '{__name__=~"monitoring:http_p(90|95|99)_seconds",host=~"$host",service=~"$service"}', 's', legend='{{service}} · {{__name__}}'),
        panel('CPU cores used', 'rate(monitoring_process_cpu_seconds_total' + selector + '[5m])'),
        panel('Resident memory', 'monitoring_process_resident_memory_bytes' + selector, 'bytes'),
        panel('Heap used', 'monitoring_heap_used_bytes' + selector, 'bytes'),
        panel('Heap limit', 'monitoring_heap_limit_bytes' + selector, 'bytes'),
        panel('External memory', 'monitoring_external_memory_bytes' + selector, 'bytes'),
        panel('Event-loop p99 delay', 'monitoring_event_loop_delay_p99_seconds' + selector, 's'),
        panel('Time spent in garbage collection', 'rate(monitoring_gc_duration_seconds_total' + selector + '[5m])', 'percentunit'),
        panel('Restarts in 1 hour', 'changes(monitoring_process_start_time_seconds' + selector + '[1h])')])
    if (root / 'logging.json').exists():
        logging_selector = '{kind="logging",host=~"$host"}'
        dashboard('logging', 'Log pipeline health', [
            panel('Collector scrape availability', 'up' + logging_selector, legend='{{job}}'),
            panel('Ingestion canary age (300s threshold)', 'time() - logging_canary_timestamp_seconds' + logging_selector, 's', legend='{{host}}'),
            panel('Collector drops in 5 minutes', 'sum by(reason) (increase(loki_process_dropped_lines_total' + logging_selector + '[5m]))', legend='{{reason}}'),
            panel('Delivery drops in 5 minutes', 'sum by(reason) (increase(loki_write_dropped_entries_total' + logging_selector + '[5m]))', legend='{{reason}}'),
            panel('Log host free space (10 GiB threshold)', 'logging_disk_free_bytes' + logging_selector, 'bytes', legend='{{host}}')])
        dashboard('logs', 'Service logs', [{
            'title': 'Service logs',
            'description': 'Collection timestamps are labelled; use embedded application or journal event times for causality. Expand a log row for its labels.',
            'gridPos': {'x': 0, 'y': 0, 'w': 24, 'h': 24},
            'type': 'logs', 'datasource': {'type': 'loki', 'uid': 'monitoring-loki'},
            'targets': [{'expr': '{host=~"$host",service=~"$service"}', 'refId': 'A'}],
            'options': {'showTime': True, 'showLabels': True, 'wrapLogMessage': True, 'sortOrder': 'Descending'}}])
    memory_panels = []
    if target_os != 'darwin':
        memory_panels.append(panel('Available memory (Linux)', 'node_memory_MemAvailable_bytes{kind="host",host=~"$host"}', 'bytes', legend='{{host}}'))
    if target_os != 'linux':
        memory_panels.append(panel('Memory by type (macOS)', '{__name__=~"node_memory_(free|active|inactive|wired|compressed)_bytes",kind="host",host=~"$host"}', 'bytes', legend='{{__name__}}'))
    dashboard('host', 'Host health', [
        panel('CPU busy', '1 - avg by(host) (rate(node_cpu_seconds_total{kind="host",mode="idle",host=~"$host"}[5m]))', 'percentunit', legend='{{host}}'),
        *memory_panels,
        panel('Filesystem free space', 'node_filesystem_avail_bytes{kind="host",host=~"$host",fstype!~"tmpfs|overlay|squashfs|devtmpfs|efivarfs"}', 'bytes', legend='{{host}} · {{mountpoint}}'),
        panel('Disk reads', 'rate(node_disk_read_bytes_total{kind="host",host=~"$host"}[5m])', 'Bps', legend='{{host}} · {{device}}'),
        panel('Disk writes', 'rate(node_disk_written_bytes_total{kind="host",host=~"$host"}[5m])', 'Bps', legend='{{host}} · {{device}}'),
        panel('Read latency', 'rate(node_disk_read_time_seconds_total{kind="host",host=~"$host"}[5m]) / rate(node_disk_reads_completed_total{kind="host",host=~"$host"}[5m])', 's', legend='{{host}} · {{device}}'),
        panel('Network received', 'rate(node_network_receive_bytes_total{kind="host",host=~"$host"}[5m])', 'Bps', legend='{{host}} · {{device}}')])
    dashboard('monitor', 'Monitoring health', [
        panel('Scrape success', 'up{host=~"$host",service=~"$service"}'),
        panel('Scrape duration', 'scrape_duration_seconds{host=~"$host"}', 's'),
        panel('Stored metric series', 'prometheus_tsdb_head_series'),
        panel('Rule failures in last 2 minutes', 'increase(prometheus_rule_evaluation_failures_total{host=~"$host"}[2m])', legend='{{rule_group}}'),
        panel('Notification failures in last 2 minutes', 'increase(alertmanager_notifications_failed_total{host=~"$host"}[2m])', legend='{{integration}} · {{reason}}'),
        panel('Notification attempts in last 2 minutes', 'increase(alertmanager_notifications_total{host=~"$host"}[2m])', legend='{{integration}}'),
        panel('AIOps undelivered summaries', '{__name__=~"aiops_notifications_(pending|failed)",host=~"$host"}', legend='{{__name__}}'),
        panel('AIOps oldest pending incident', 'aiops_incident_oldest_seconds{host=~"$host"}', 's', legend='{{host}}'),
        panel('AIOps pipeline age', 'time() - label_replace({__name__=~"aiops_(webhook_canary|email_canary|queue_poll|reconcile)_timestamp_seconds",host=~"$host"}, "stage", "$1", "__name__", "aiops_(.*)_timestamp_seconds")', 's', legend='{{stage}}'),
        panel('Watchdog firing', 'ALERTS{alertname="MonitoringWatchdog",alertstate="firing"}')])


def history_panel():
    fields = [('started_at', 'Started at', 'number'), ('fired_at', 'Fired at', 'number'), ('alert', 'Alert', 'string'),
              ('host', 'Host', 'string'), ('service', 'Service', 'string'),
              ('summary', 'Summary', 'string'), ('status', 'Current status', 'string'),
              ('last_seen', 'Last observed failure', 'number')]
    return {'id': 8, 'title': 'Alert history', 'type': 'table',
            'gridPos': {'x': 0, 'y': 0, 'w': 24, 'h': 10},
            'description': 'Observed alert episodes, including brief failures that recovered before the notification threshold. Pending and firing samples are joined into one episode. A blank Fired at means the alert never fired; firing does not guarantee notification delivery. Current status is checked now. Up to 30 days subject to retention, 15-second precision; gaps may split episodes. Summaries use current rules. Watchdog excluded.',
            'datasource': {'type': 'yesoreyeram-infinity-datasource', 'uid': 'monitoring-history'},
            'targets': [{'refId': 'A', 'type': 'json', 'source': 'url', 'parser': 'backend', 'format': 'table',
                         'url': 'http://127.0.0.1:19116/history?from=${__from}&to=${__to}&host=${host:percentencode}&service=${service:percentencode}',
                         'url_options': {'method': 'GET'}, 'root_selector': '',
                         'columns': [{'selector': key, 'text': title, 'type': kind} for key, title, kind in fields]}],
            'transformations': [{'id': 'organize', 'options': {'indexByName': {title: index for index, (_, title, _) in enumerate(fields)}}}],
            'options': {'showHeader': True, 'cellHeight': 'sm', 'sortBy': [{'displayName': 'Started at', 'desc': True}]},
            'fieldConfig': {'defaults': {'custom': {'filterable': True}}, 'overrides': [
                {'matcher': {'id': 'byName', 'options': name}, 'properties': [{'id': 'unit', 'value': 'dateTimeAsIso'}, {'id': 'custom.width', 'value': 185}]}
                for name in ('Started at', 'Fired at', 'Last observed failure')
            ] + [{'matcher': {'id': 'byName', 'options': name}, 'properties': [{'id': 'custom.width', 'value': width}]}
                 for name, width in [('Alert', 220), ('Host', 80), ('Service', 180), ('Current status', 120)]]
              + [{'matcher': {'id': 'byName', 'options': 'Current status'}, 'properties': [
                {'id': 'mappings', 'value': [{'type': 'value', 'options': {
                    'Firing': {'text': 'Firing', 'color': 'red'}, 'Resolved': {'text': 'Resolved', 'color': 'green'},
                    'Recovered (brief)': {'text': 'Recovered (brief)', 'color': 'green'},
                    'Pending': {'text': 'Pending', 'color': 'orange'}, 'Unknown': {'text': 'Unknown', 'color': 'orange'}}}]},
                {'id': 'custom.cellOptions', 'value': {'type': 'color-text'}}
            ]}]}}


def events_query(annotations=False):
    columns = [('time', 'time' if annotations else 'Time', 'timestamp'),
               ('text', 'text' if annotations else 'Event', 'string'),
               ('tags', 'tags' if annotations else 'Host / type', 'string')]
    return {'refId': 'A', 'type': 'json', 'source': 'url', 'parser': 'backend',
            'format': 'dataframe' if annotations else 'table',
            'url': 'http://127.0.0.1:19116/events?from=${__from}&to=${__to}&host=${host:percentencode}',
            'url_options': {'method': 'GET'}, 'root_selector': '',
            'columns': [{'selector': key, 'text': title, 'type': kind} for key, title, kind in columns]}


def events_panel():
    return {'id': 9, 'title': 'Host events', 'type': 'table',
            'gridPos': {'x': 0, 'y': 10, 'w': 24, 'h': 7},
            'description': 'Weekly upgrades and tunnel lifecycle events recorded on the host; reboots derived from boot timestamps. Also shown as graph annotations. Historical events appear only where retained evidence is available.',
            'datasource': {'type': 'yesoreyeram-infinity-datasource', 'uid': 'monitoring-history'},
            'targets': [events_query()],
            'transformations': [{'id': 'organize', 'options': {'indexByName': {'Time': 0, 'Event': 1, 'Host / type': 2}}}],
            'options': {'showHeader': True, 'sortBy': [{'displayName': 'Time', 'desc': True}]},
            'fieldConfig': {'defaults': {}, 'overrides': [{'matcher': {'id': 'byName', 'options': 'Time'},
                'properties': [{'id': 'unit', 'value': 'dateTimeAsIso'}, {'id': 'custom.width', 'value': 185}]}]}}
