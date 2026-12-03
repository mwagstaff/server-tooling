#!/usr/bin/env python3
"""Restricted SSH entry point. Accept one JSON request; never evaluate a shell."""
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import platform
import re
import signal
import shutil
import sqlite3
import socket
import ssl
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

ROOT = Path(os.environ.get('AIOPS_STATE_DIR', str(Path.home() / '.local/share/aiops')))


def command(args, timeout=15):
    result = subprocess.run(args, capture_output=True, timeout=timeout, text=True,
                            env={**os.environ, 'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'})
    return {'code': result.returncode, 'stdout': result.stdout[-12000:], 'stderr': result.stderr[-2000:]}


def clean(text):
    text = re.sub(r'(?i)(mongodb(?:\+srv)?://|https?://)[^\s/"@]+:[^\s/"@]+@', r'\1[redacted]@', text)
    text = re.sub(r'(?i)((?:authorization|api[_-]?key|password|secret|access[_-]?token|cookie)\s*["\']?\s*[:=]\s*["\']?)(?:Bearer\s+|Token\s+)?[^"\'\s,;}]+', r'\1[redacted]', text)
    text = re.sub(r'\bsk-[\w-]{12,}\b', '[token redacted]', text)
    text = re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '[email redacted]', text)
    return text


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def probe(url, user_agent=None):
    started = time.monotonic()
    timings = {}
    trace = {'startedAt': datetime.now(timezone.utc).isoformat(), 'ipFamily': None, 'timingsMs': timings}
    phase = 'setup'
    since = started

    def advance(next_phase):
        nonlocal phase, since
        now = time.monotonic()
        timings[phase] = round(timings.get(phase, 0) + (now - since) * 1000, 2)
        phase, since = next_phase, now

    # urllib keeps its proxy, TLS validation, redirect and HTTP semantics. Only
    # this request's connection is instrumented, including unsuccessful connects.
    def connect(address, timeout, source_address=None):
        advance('dns')
        addresses = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        advance('tcp')
        last_error = OSError('No addresses returned')
        for family, kind, proto, _, target in addresses:
            attempt_start = time.monotonic()
            trace['ipFamily'] = {socket.AF_INET: 'IPv4', socket.AF_INET6: 'IPv6'}.get(family)
            sock = None
            try:
                sock = socket.socket(family, kind, proto)
                sock.settimeout(timeout)
                if source_address:
                    sock.bind(source_address)
                sock.connect(target)
                return sock
            except OSError as exc:
                trace.setdefault('connectFailures', []).append({
                    'ipFamily': trace['ipFamily'], 'error': type(exc).__name__, 'errno': exc.errno,
                    'elapsedMs': round((time.monotonic() - attempt_start) * 1000, 2)})
                last_error = exc
                if sock is not None:
                    sock.close()
        raise last_error

    class ConnectionTiming:
        def connect(self):
            def open_socket(*args):
                sock = connect(*args)
                if isinstance(self, http.client.HTTPSConnection):
                    advance('tls')
                return sock
            self._create_connection = open_socket
            super().connect()
            advance('request')

        def getresponse(self):
            advance('headers')
            response = super().getresponse()
            advance('body')
            return response

    class HTTP(ConnectionTiming, http.client.HTTPConnection):
        pass

    class HTTPS(ConnectionTiming, http.client.HTTPSConnection):
        pass

    class HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(HTTP, req)

    class HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(HTTPS, req, context=self._context)

    result = {'ok': False}
    try:
        if user_agent:
            url = urllib.request.Request(url, headers={'User-Agent': user_agent})
        with urllib.request.build_opener(NoRedirect, HTTPHandler, HTTPSHandler).open(url, timeout=8) as response:
            result['status'] = response.status
            size = 0
            while True:
                chunk = response.read1(65536)
                if not chunk:
                    expected = response.headers.get('Content-Length')
                    if expected is not None and size != int(expected):
                        result.update(error='IncompleteResponse', expectedBytes=int(expected), receivedBytes=size)
                    else:
                        result['ok'] = 200 <= response.status < 300
                    break
                size += len(chunk)
                if size > 8 * 1024 * 1024 or time.monotonic() > started + 8:
                    result.update(error='ResponseLimitExceeded', receivedBytes=size,
                                  reason='size limit' if size > 8 * 1024 * 1024 else 'time limit')
                    break
    except urllib.error.HTTPError as exc:
        exc.close()
        result.update(status=exc.code, error='HTTPError')
        phase = 'headers'
    except Exception as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        result['error'] = type(cause).__name__
        if isinstance(cause, OSError):
            result['errno'] = cause.errno
            if isinstance(cause, ssl.SSLError):
                result['reason'] = getattr(cause, 'reason', None) or type(cause).__name__
            elif cause.strerror:
                result['reason'] = clean(cause.strerror)[:160]
            elif isinstance(cause, TimeoutError):
                result['reason'] = 'timed out'
    if not result['ok']:
        result['failedPhase'] = phase
    advance('done')
    timings['total'] = round((time.monotonic() - started) * 1000, 2)
    return {**result, **trace}


def launchd_service(item):
    # Headless Macs can load LaunchAgents in user/<uid> without a GUI session.
    domains = ['system'] if item.get('scope') == 'system' else [f'gui/{os.getuid()}', f'user/{os.getuid()}']
    for domain in domains:
        target = domain + '/' + item['unit']
        result = command(['launchctl', 'print', target])
        if result['code'] == 0:
            return target, result
    return None, result


def status(item):
    if platform.system() == 'Linux':
        r = command(['systemctl', '--user', 'is-active', item['unit'] + '.service'])
        return {'active': r['code'] == 0, 'state': r['stdout'].strip()}
    _, r = launchd_service(item)
    return {'active': r['code'] == 0 and 'state = running' in r['stdout'],
            'state': 'running' if 'state = running' in r['stdout'] else 'not running'}


def event_logs(text, source):
    """Trust only explicit UTC event times, never a file's mtime or collection time."""
    result = []
    for line in text.splitlines():
        match = re.match(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z) ', line)
        at = match[1] if match else None
        if at is None and line.startswith('{'):
            try:
                record = json.loads(line)
                at = record.get('ts') or record.get('time')
            except (ValueError, AttributeError):
                pass
        if not isinstance(at, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z', at):
            continue
        try:
            datetime.fromisoformat(at.replace('Z', '+00:00'))
        except ValueError:
            continue
        result.append({'at': at, 'source': source, 'timestampSource': 'application', 'line': clean(line)[:500]})
    return result[-30:]


def planner_ingestion_evidence():
    path = Path.home() / '.local/share/train-track-planner/planner/ingestion-state.json'
    try:
        with path.open('rb') as handle:
            data = json.loads(handle.read(2 * 1024 * 1024))
        keys = ('schemaVersion', 'enabled', 'inProgress', 'lastCheckAt', 'lastFinishedAt',
                'lastSuccessfulCheckAt', 'lastSuccessAt', 'lastActivatedAt', 'lastResult',
                'lastErrorCode', 'lastErrorMessage', 'phase', 'lastDurationMs', 'pendingGap')
        result = {key: data.get(key) for key in keys}
        active = data.get('active') or {}
        result['active'] = {key: active.get(key) for key in ('version', 'activatedAt', 'baselineSequence', 'currentSequence')}
        result['observedAt'] = datetime.now(timezone.utc).isoformat()
        # Bound and redact even operator-edited state; omit timetable contents/paths.
        return json.loads(clean(json.dumps(result)))
    except (OSError, ValueError, TypeError):
        return {'error': 'Ingestion state unavailable or invalid'}


def loading_health_evidence(url):
    """Read the fixed readiness endpoint, including its diagnostic HTTP 503 body."""
    try:
        try:
            response = urllib.request.build_opener(NoRedirect).open(url, timeout=8)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = json.loads(response.read(65537))
            if not isinstance(data, dict):
                raise ValueError('Invalid readiness')
            result = {'status': response.status, 'observedAt': datetime.now(timezone.utc).isoformat(),
                      'checkedAt': data.get('checkedAt'), 'ready': data.get('ready')}
            fields = {'mongo': ('healthy', 'checkedAt', 'error'),
                      'feed': ('healthy', 'state', 'connectedAt', 'lastDataAt', 'lastMessageAt',
                               'transportAgeSeconds', 'messageAgeSeconds', 'reconnectAttempts', 'sequenceGaps', 'lastError')}
            for name, keys in fields.items():
                source = data.get(name) or {}
                result[name] = {key: source.get(key) for key in keys}
            return json.loads(clean(json.dumps(result)))
    except (OSError, ValueError, TypeError, AttributeError):
        return {'error': 'Readiness details unavailable or invalid'}


MAINTENANCE_UNITS = ('caddy', 'cloudflared', 'unattended-upgrades',
                     'server-tooling-full-upgrade.timer', 'server-tooling-weekly-reboot.timer')


def package_evidence():
    """Read cached APT metadata and simulate resolution; never refresh or install."""
    try:
        import apt
        import apt_pkg
        cache = apt.Cache()
        remaining, security, held = [], [], []
        for package in cache:
            if not package.is_upgradable:
                continue
            remaining.append(package.name)
            if package._pkg.selected_state == apt_pkg.SELSTATE_HOLD:
                held.append(package.name)
            if any(apt_pkg.version_compare(version.version, package.installed.version) > 0
                   and any('security' in origin.archive.lower() for origin in version.origins)
                   for version in package.versions):
                security.append(package.name)
        simulations = []
        for options in ([], ['-o', 'APT::Get::Always-Include-Phased-Updates=true']):
            result = command(['apt-get', '-s', *options, 'upgrade'], timeout=60)
            if result['code'] or len(result['stdout']) >= 12000:
                return {'error': 'APT simulation failed or exceeded evidence limit'}
            simulations.append(set(re.findall(r'^Inst (\S+)', result['stdout'], re.MULTILINE)))
        # Only a change in APT's own resolver decision proves phasing deferral.
        phased = sorted(set(remaining) & (simulations[1] - simulations[0]))
        return {'remaining': sorted(remaining), 'security': sorted(security),
                'held': sorted(held), 'phased': phased,
                'actionable': sorted(set(remaining) - set(held) - set(phased)),
                'scope': 'Configured APT repositories using current local metadata; no refresh or installation'}
    except (ImportError, OSError, ValueError, SystemError, subprocess.SubprocessError):
        return {'error': 'APT package evidence unavailable'}


def maintenance_evidence(root=Path('/')):
    """Current reboot, kernel and unit state for weekly upgrade reviews. Unprivileged reads only."""
    try:
        boot = next(int(line.split()[1]) for line in (root / 'proc/stat').read_text().splitlines() if line.startswith('btime '))
        kernels = sorted((path.name.removeprefix('vmlinuz-') for path in (root / 'boot').glob('vmlinuz-*')),
                         key=lambda name: [int(part) for part in re.findall(r'\d+', name)])
        packages = root / 'run/reboot-required.pkgs'
        failed = command(['systemctl', '--failed', '--no-legend', '--plain'])
        units = command(['systemctl', 'is-active', *MAINTENANCE_UNITS])
        timer = command(['systemctl', 'show', 'server-tooling-update-reboot.timer', '-p', 'NextElapseUSecRealtime', '--value'])
        return {'observedAt': datetime.now(timezone.utc).isoformat(),
                'packages': package_evidence(),
                'bootedAt': datetime.fromtimestamp(boot, timezone.utc).isoformat(),
                'runningKernel': platform.release(), 'newestKernel': kernels[-1] if kernels else None,
                'rebootRequired': (root / 'run/reboot-required').exists(),
                'rebootPackages': packages.read_text().split()[:20] if packages.exists() else [],
                'failedUnits': [line.split()[0] for line in failed['stdout'].splitlines() if line.strip()] if failed['code'] == 0 else None,
                'units': dict(zip(MAINTENANCE_UNITS, units['stdout'].split())),
                'nextRebootCheck': timer['stdout'].strip() or None if timer['code'] == 0 else None}
    except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
        return {'error': 'Maintenance state unavailable'}


def inspect(item):
    if item is None:
        return {'host': platform.node(), 'disk': shutil.disk_usage(Path.home())._asdict(),
                'load': os.getloadavg(), 'healthy': None,
                **({'maintenance': maintenance_evidence()} if platform.system() == 'Linux' else {})}
    state = status(item)
    health = probe(item['healthUrl'])
    logs = {}
    log_metadata = {}
    events = []
    for name in item.get('logs', []):
        path = Path(name).expanduser()
        try:
            with path.open('rb') as handle:
                stat = path.stat()
                log_metadata[path.name] = {'modifiedAt': datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(), 'timestamped': False}
                handle.seek(max(0, stat.st_size - 14000))
                logs[path.name] = clean(handle.read(14000).decode(errors='replace'))
                events.extend(event_logs(logs[path.name], path.name))
        except OSError:
            logs[path.name] = 'Unavailable'
    worker = worker_health_evidence(item['healthUrl']) if item['name'] == 'kidsplorers-events-worker' else None
    loading = loading_health_evidence(item['healthUrl']) if item['name'] == 'train-loading-service' else None
    dependencies = {name: probe(url) for name, url in item.get('dependencyProbes', {}).items()}
    release = ROOT / 'releases' / item['group'] / 'manifest.json'
    return {'service': item['name'], 'status': state, 'health': health,
            'healthy': state['active'] and health['ok'] and (worker is None or all(worker['checks'].values())),
            **({'workerHealth': worker} if worker is not None else {}), 'logs': logs, 'logMetadata': log_metadata,
            'eventLogs': sorted(events, key=lambda row: row['at'])[-30:],
            **({'loadingHealth': loading, 'liveness': probe(item['healthUrl'].replace('/health/ready', '/health/live'))} if loading is not None else {}),
            **({'plannerIngestion': planner_ingestion_evidence()} if item['name'] == 'train-track-planner' else {}),
            'dependencies': dependencies, 'disk': shutil.disk_usage(item['directory'])._asdict(),
            'load': os.getloadavg(), 'releaseAvailable': release.is_file(),
            'retryAvailable': bool(item.get('retryCommand'))}


def service_health(item):
    """Read-only dashboard checks, without collecting logs or invoking recovery."""
    checked = datetime.now(timezone.utc).isoformat()
    probes = {}
    try:
        update = None
        checks = {'process': status(item)['active']}
        probes['endpoint'] = probe(item['healthUrl'])
        if item.get('publicUrl'):
            probes['public'] = probe(item['publicUrl'], 'ServerToolingMonitoring/1.0')
        checks.update({name: result['ok'] for name, result in probes.items()})
        if item['name'] == 'kidsplorers-events-worker':
            with urllib.request.build_opener(NoRedirect).open(item['healthUrl'], timeout=8) as response:
                data = json.loads(response.read(65536))
            checks.update(worker_health(data))
            update = ollama_update_evidence()
        return {'name': item['name'], 'status': 'healthy' if all(checks.values()) else 'unhealthy',
                'checkedAt': checked, 'checks': checks, 'probes': probes, **({'ollamaUpdate': update} if update is not None else {})}
    except Exception:
        return {'name': item['name'], 'status': 'unknown', 'checkedAt': checked, 'checks': {}, 'probes': probes}


def retain_probe_failures(reports):
    path = ROOT / 'probe-failures.sqlite'
    rows = [(report['name'], result.get('startedAt', report['checkedAt']), name, json.dumps(result))
            for report in reports for name, result in report.get('probes', {}).items()
            if not result['ok']]
    if not rows and not path.exists():
        return
    cutoff = datetime.fromtimestamp(time.time() - 7 * 86400, timezone.utc).isoformat()
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS failures '
                   '(service TEXT, checked TEXT, probe TEXT, result TEXT, PRIMARY KEY(service, checked, probe))')
        db.execute('CREATE INDEX IF NOT EXISTS failures_checked ON failures(checked)')
        db.execute('DELETE FROM failures WHERE checked < ?', (cutoff,))
        db.executemany('INSERT OR IGNORE INTO failures VALUES (?, ?, ?, ?)', rows)


def incident_probe_failures(service, alert_start):
    # Three minutes pending plus scrape and scheduling margin, through firing.
    start = datetime.fromisoformat(alert_start.replace('Z', '+00:00')).timestamp()
    bounds = [datetime.fromtimestamp(start + offset, timezone.utc).isoformat() for offset in (-300, 60)]
    path = ROOT / 'probe-failures.sqlite'
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        rows = db.execute('SELECT checked, probe, result FROM failures WHERE service=? '
                          'AND checked BETWEEN ? AND ? ORDER BY checked, probe LIMIT 48', (service, *bounds))
        return [dict(checkedAt=at, probe=name, **json.loads(result)) for at, name, result in rows]


def ollama_update_evidence(now=None):
    """Read-only updater journal; missing/stale state is never reported healthy."""
    now = time.time() if now is None else now
    path = Path.home() / '.local/share/ollama-updater/state.json'
    keys = ('installedVersion', 'latestVersion', 'lastCheckAt', 'lastUpgradeAt', 'lastOutcome',
            'healthError', 'phase', 'transactionStartedAt', 'pendingSince', 'deferredSince',
            'reviewRequired', 'blockedVersions', 'aiopsRequest')
    try:
        with path.open('rb') as handle: data = json.loads(handle.read(1024 * 1024))
        result = {key: data.get(key) for key in keys}
        valid = all(re.fullmatch(r'\d+\.\d+\.\d+', data.get(k, '')) for k in ('installedVersion', 'latestVersion'))
        checked = data.get('lastCheckAt') or 0
        pending = data.get('pendingSince') or now
        started = data.get('transactionStartedAt') or 0
        checks = {'ollamaUpdateStateReadable': bool(valid),
                  'ollamaUpdateCheckFresh': 0 <= now - checked < 72 * 3600,
                  'ollamaUpdateHealthy': not bool(data.get('healthError')),
                  'ollamaUpdateTimely': 0 <= now - pending < 14 * 86400,
                  'ollamaUpdateNotStuck': data.get('phase') == 'idle' or 0 <= now - started < 45 * 60}
        return {**json.loads(clean(json.dumps(result))), 'checks': checks}
    except (OSError, ValueError, TypeError, AttributeError):
        return {'error': 'Ollama updater state unavailable or invalid', 'checks': {'ollamaUpdateStateReadable': False}}


def worker_health_evidence(url):
    """Use the same job checks as the dashboard, plus bounded source failure evidence."""
    checked = datetime.now(timezone.utc).isoformat()
    try:
        with urllib.request.build_opener(NoRedirect).open(url.replace('/healthcheck', '/status'), timeout=8) as response:
            data = json.loads(response.read(65536))
        failures = [{'source': key, 'at': value.get('lastRunAt'), 'error': clean(str(value['lastError']))[:500]}
                    for key, value in data.get('sources', {}).items() if value.get('lastError')]
        last = data.get('lastRun') or {}
        update = ollama_update_evidence()
        return {'checkedAt': checked, 'running': data.get('running'), 'ollamaUpdate': update,
                'lastRun': {key: last.get(key) for key in ('startedAt', 'finishedAt', 'ok', 'failed')},
                'checks': worker_health(data, persist=False), 'failedSources': failures[:50]}
    except (OSError, ValueError, TypeError, AttributeError):
        return {'checkedAt': checked, 'checks': {'jobEvidenceAvailable': False},
                'error': 'Worker job details unavailable or invalid'}


def worker_health(data, persist=True):
    # The worker's lastRun is in memory. Preserve observed results across restarts.
    path = ROOT / 'worker-last-run.json'
    if isinstance(data.get('lastRun'), dict) and persist:
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data['lastRun']))
        temporary.replace(path)
    elif not isinstance(data.get('lastRun'), dict) and path.exists():
        data = {**data, 'lastRun': json.loads(path.read_text())}
    return worker_checks(data)


def worker_checks(data, now=None):
    """A live HTTP server does not prove that the daily ingestion job succeeded."""
    now = now or datetime.now(timezone.utc)
    last = data.get('lastRun') or {}
    try:
        age = (now - datetime.fromisoformat(last['startedAt'].replace('Z', '+00:00'))).total_seconds()
    except (KeyError, TypeError, ValueError):
        age = float('inf')
    running = data.get('running') is True
    return {'dailyJobRecent': 0 <= age < 28 * 3600,
            'dailyJobCompleted': age < 4 * 3600 if running else bool(last.get('finishedAt')),
            'dailyJobSucceeded': running or (last.get('failed') == 0 and last.get('ok', 0) > 0)}


def restart(item):
    if platform.system() == 'Linux':
        return command(['systemctl', '--user', 'restart', item['unit'] + '.service'], 90)
    if item.get('scope') == 'system':
        return command(['sudo', '-n', item['adminHelper'], 'restart', item['unit']], 90)
    target, _ = launchd_service(item)
    if target is None:
        raise ValueError('Service is not loaded in a registered launchd domain')
    return command(['launchctl', 'kickstart', '-k', target], 90)


def safe_relative(name):
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or not path.parts:
        raise ValueError('Invalid release path')
    if any(p.startswith('.') or p in ('node_modules', 'certs', 'data', 'logs', 'var', 'resources') for p in path.parts):
        raise ValueError('Persistent or private file cannot be restored')
    if path.suffix not in ('.js', '.mjs', '.cjs', '.json', '.html', '.css', '.svg'):
        raise ValueError('Unsupported release file')
    return path


def restore(item):
    base = ROOT / 'releases' / item['group']
    manifest = json.loads((base / 'manifest.json').read_text())
    directory = Path(item['directory']).resolve()
    if manifest['directory'] != str(directory):
        raise ValueError('Release directory mismatch')
    for name, digest in manifest.get('dependencies', {}).items():
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Dependency manifest changed; prepare a new reviewed release')
    # Verify the whole release and all destinations before writing anything.
    for name, digest in manifest['files'].items():
        rel = safe_relative(name)
        source, destination = base / 'files' / rel, directory / rel
        if source.is_symlink() or directory not in destination.resolve().parents:
            raise ValueError('Unsafe release path')
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise ValueError('Release checksum mismatch')
    for name in manifest['files']:
        rel = safe_relative(name)
        destination = directory / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + '.aiops-new')
        if temporary.exists() or temporary.is_symlink():
            raise ValueError('Release staging file exists')
        shutil.copyfile(base / 'files' / rel, temporary)
        temporary.replace(destination)
    return restart(item)


def request_ollama_update(item, action_id):
    """Queue one bounded request; only the transactional updater may install anything."""
    if item['name'] != 'kidsplorers-events-worker' or platform.system() != 'Darwin':
        raise ValueError('Ollama update target is not registered')
    root = Path.home() / '.local/share/ollama-updater'
    with (root / 'update.lock').open('a') as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: return {'code': 1, 'reason': 'Updater is busy; retry after inspection'}
        evidence = ollama_update_evidence()
        checks = evidence['checks']
        if (checks.get('ollamaUpdateTimely') is not False or
                any(checks.get(k) is not True for k in ('ollamaUpdateStateReadable', 'ollamaUpdateCheckFresh', 'ollamaUpdateHealthy', 'ollamaUpdateNotStuck')) or
                evidence.get('phase') != 'idle' or evidence.get('reviewRequired') is not False):
            return {'code': 1, 'reason': 'No safe overdue patch update is eligible'}
        state_path = root / 'state.json'
        state = json.loads(state_path.read_text())
        if (state.get('aiopsRequest') or {}).get('status') in ('queued', 'running'):
            return {'code': 1, 'reason': 'An updater request is already pending'}
        now = time.time()
        state['aiopsRequest'] = {'id': action_id, 'status': 'queued', 'requestedAt': now, 'expiresAt': now + 600}
        temporary = state_path.with_suffix('.aiops.tmp')
        temporary.write_text(json.dumps(state))
        temporary.replace(state_path)
        return {'code': 0, 'queued': True, 'actionId': action_id}


# Fixed local origins, public routes and supervised connectors. Alert data never
# supplies a command, PID, URL or log path.
TUNNELS = {
    'sky-tunnel': ('Linux', 20241, 'api.skynolimit.dev', 4080, 'cloudflared', None),
    'tab1-tunnel': ('Darwin', 20246, 'tab1.net', 3060, 'com.tab1.net.tunnel', 'tab1-mini-tunnel'),
    'otter-tunnel': ('Darwin', 20247, 'otterandmosey.com', 3070, 'com.otter-and-mosey.tunnel', 'otter-mosey-mini-tunnel'),
}


def tunnel_evidence(name):
    _, port, host, origin, unit, log = TUNNELS[name]
    local = probe(urllib.request.Request(f'http://127.0.0.1:{origin}/healthcheck', headers={'Host': host}))
    public = probe(f'https://{host}/healthcheck', 'ServerToolingMonitoring/1.0')
    # /ready returns JSON on both HTTP 200 and HTTP 503.
    ready = command(['curl', '-sS', '--max-time', '3', f'http://127.0.0.1:{port}/ready'])
    try:
        data = json.loads(ready['stdout'])
        connections = data['readyConnections'] if data['status'] in (200, 503) else None
    except (ValueError, KeyError, TypeError):
        connections = None
    if log:
        logs = command(['tail', '-n', '300', str(Path.home() / 'Library/Logs' / log / 'stderr.log')])
    else:
        logs = command(['sudo', '-n', 'journalctl', '-u', unit, '--since=-10min', '-n', '300', '-o', 'cat', '--no-pager'])
    lost = set()
    registered = []
    for line in logs['stdout'].splitlines():
        match = re.match(r'^(\d{4}-\d\d-\d\dT[0-9:.]+Z) .*?(Lost connection with the edge|Connection terminated|Registered tunnel connection).*?connIndex=(\d+)', line)
        if match and 0 <= time.time() - datetime.fromisoformat(match[1][:-1] + '+00:00').timestamp() < 600:
            if match[2] == 'Registered tunnel connection':
                registered.append(match[3])
            else:
                lost.add(match[3])
    churn = len(set(registered)) < len(registered) or (connections == 0 and len(lost) >= 2)
    return {'connections': connections, 'lostSlots': len(lost), 'registrations': len(registered),
            'originStatus': local.get('status'), 'publicStatus': public.get('status'),
            'eligible': type(connections) is int and logs['code'] == 0 and churn and local['ok']
                        and public.get('status') in (502, 503, 504, 530)}


def restart_tunnel(name):
    if name == 'sky-tunnel':
        return command(['sudo', '-n', 'systemctl', 'restart', 'cloudflared.service'], 90)
    # The system LaunchDaemons run as the runner user with KeepAlive=true.
    # Signal only the exact supervised cloudflared process, without root access.
    unit = TUNNELS[name][4]
    job = command(['launchctl', 'print', 'system/' + unit])
    pid = re.search(r'^\s*pid = (\d+)$', job['stdout'], re.M)
    if job['code'] or not pid or command(['ps', '-p', pid[1], '-o', 'comm='])['stdout'].strip() != '/opt/homebrew/bin/cloudflared':
        return {'code': 1, 'reason': 'Expected supervised tunnel process unavailable'}
    os.kill(int(pid[1]), signal.SIGTERM)
    return {'code': 0, 'signalled': unit}


def handle(request, config):
    operation = request.get('operation')
    name = request.get('service')
    if name == '__host__' and operation == 'health_all':
        with ThreadPoolExecutor(max_workers=16) as pool:
            reports = list(pool.map(service_health, config['services']))
        try:
            retain_probe_failures(reports)
        except (OSError, sqlite3.Error) as exc:
            print('Probe history write failed: ' + type(exc).__name__, file=sys.stderr)
        return {'services': reports}
    item = next((s for s in config['services'] if s['name'] == name), None)
    tunnel = name in TUNNELS and TUNNELS[name][0] == platform.system()
    if tunnel and operation == 'inspect_tunnel':
        return tunnel_evidence(name)
    if tunnel and operation == 'restart_cloudflared':
        item = {'name': name, 'group': name, 'autoActions': ['restart_cloudflared']}
    if not item and not (name == '__host__' and operation == 'inspect'):
        raise ValueError('Unregistered service')
    if operation == 'inspect':
        evidence = inspect(item)
        if item and request.get('probeAlertStart'):
            try:
                evidence['originalProbeFailures'] = incident_probe_failures(name, request['probeAlertStart'])
            except (sqlite3.Error, OSError) as exc:
                evidence['probeHistoryError'] = type(exc).__name__
        return evidence
    if operation not in ('restart', 'retry', 'redeploy', 'update_ollama', 'restart_cloudflared'):
        raise ValueError('Unregistered operation')
    if platform.system() == 'Linux':
        # The existing weekly upgrade owns package/service maintenance. Observe its
        # systemd state without requiring access to its root-only report files.
        for unit in config.get('maintenanceUnits', ['server-tooling-full-upgrade.service','server-tooling-weekly-reboot.service']):
            if command(['systemctl', 'is-active', '--quiet', unit])['code'] == 0:
                return {'ok': False, 'reason': 'Scheduled host maintenance is active'}
    permitted = item.get('autoActions', [])
    if request.get('approved') is True:
        permitted = permitted + item.get('approvalActions', [])
    if operation not in permitted:
        raise ValueError('Action is not permitted')
    action_id = request.get('actionId', '')
    if not re.fullmatch(r'[a-zA-Z0-9_-]{10,100}', action_id):
        raise ValueError('Invalid action ID')
    if operation == 'retry' and not item.get('retryCommand'):
        raise ValueError('No reviewed retry procedure')
    ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (ROOT / (item['group'] + '.lock')).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'ok': False, 'reason': 'Another action is running for this project'}
        with contextlib.closing(sqlite3.connect(ROOT / 'actions.sqlite')) as db:
            db.execute('CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, service TEXT, at REAL, result TEXT)')
            previous = db.execute('SELECT result FROM actions WHERE id=?', (action_id,)).fetchone()
            if previous:
                return json.loads(previous[0]) if previous[0] else {'ok': False, 'reason': 'Prior execution outcome unknown; manual review required'}
            if (ROOT / 'PAUSED').exists() or (ROOT / ('PAUSED-' + name)).exists():
                return {'ok': False, 'reason': 'Target recovery is paused'}
            recent = db.execute('SELECT COUNT(*) FROM actions WHERE service=? AND at>?',
                                (name, time.time() - config.get('cooldownSeconds', 900))).fetchone()[0]
            if recent:
                return {'ok': False, 'reason': 'Service recovery cooldown'}
            if any(not probe(url)['ok'] for url in item.get('dependencyProbes', {}).values()):
                return {'ok': False, 'reason': 'Dependency unhealthy'}
            if operation == 'restart_cloudflared':
                if not tunnel or not tunnel_evidence(name)['eligible']:
                    return {'ok': False, 'reason': 'Tunnel flap no longer confirmed'}
            elif operation != 'update_ollama' and inspect(item)['healthy'] and request.get('allowHealthy') is not True:
                return {'ok': False, 'reason': 'Service is already healthy'}
            db.execute('INSERT INTO actions VALUES(?,?,?,NULL)', (action_id, name, time.time()))
            db.commit()  # Crash after this point must never replay an uncertain mutation.
            if operation == 'restart_cloudflared':
                result = restart_tunnel(name)
            elif operation == 'update_ollama':
                result = request_ollama_update(item, action_id)
            elif operation == 'restart':
                result = restart(item)
            elif operation == 'redeploy':
                result = restore(item)
            else:
                # Operator-owned configuration only; no arguments from an alert or model.
                result = command(item['retryCommand'], 90)
            response = {'ok': result['code'] == 0, 'operation': operation, 'result': clean(json.dumps(result))}
            db.execute('UPDATE actions SET result=? WHERE id=?', (json.dumps(response), action_id))
            db.commit()
            return response


if __name__ == '__main__':
    os.umask(0o077)
    try:
        data = sys.stdin.buffer.read(16385)
        if len(data) > 16384:
            raise ValueError('Request too large')
        config = json.loads((ROOT / 'runner.json').read_text())
        print(json.dumps(handle(json.loads(data), config)))
    except Exception as error:
        print(json.dumps({'ok': False, 'error': clean(str(error))[:500]}))
