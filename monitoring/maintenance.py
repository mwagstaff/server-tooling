#!/usr/bin/env python3
"""Open bounded AIOps/Alertmanager maintenance; no persistent pause or cleanup trap."""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import urllib.request


def request(url, token, payload):
    req = urllib.request.Request(url + '/api/maintenance', data=json.dumps(payload).encode(),
                                 headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=45) as response:
        return json.load(response)


def request_from_peer(state_dir, payload):
    config = json.loads((state_dir / 'config.json').read_text())
    if config['host'] != payload['host']:
        raise ValueError('AIOps host does not match maintenance target')
    owner = {'sky': 'mini', 'mini': 'sky'}[config['host']]
    values = dict(token.split('=', 1) for token in shlex.split(
        (state_dir / 'secrets.env').read_text(), comments=True) if '=' in token)
    return request(config['peers'][owner], values['AIOPS_PEER_TOKEN'], payload)


def service_names(inventory, host, units):
    rows = inventory['hosts'].get(host, {}).get('services', [])
    names = [row['name'] for row in rows if row['unit'] in units]
    if 'com.aiops.api' in units:
        names.append('aiops')
    missing = set(units) - {row['unit'] for row in rows} - {'com.aiops.api'}
    if missing:
        raise ValueError('Unregistered deployment units: ' + ', '.join(sorted(missing)))
    if not names:
        raise ValueError('No registered services selected')
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', choices=['mini', 'sky'])
    parser.add_argument('--unit', action='append', default=[])
    parser.add_argument('--planned-restart', action='store_true', help='Mark one upcoming start per selected runtime as planned')
    parser.add_argument('--host-wide', action='store_true')
    parser.add_argument('--seconds', type=int, default=180)
    parser.add_argument('--reason', default='Planned deployment')
    parser.add_argument('--state-dir', type=Path, help='Local AIOps state for a host-side reboot hook')
    args = parser.parse_args()
    if not 30 <= args.seconds <= 1800:
        parser.error('Window must be 30–1800 seconds')
    config = json.loads((args.state_dir / 'config.json').read_text()) if args.state_dir else None
    host = config['host'] if config else args.host
    if host not in ('mini', 'sky'):
        parser.error('Specify an enrolled Mini/Sky host')
    if args.host_wide and args.unit:
        parser.error('Choose host-wide maintenance or service units, not both')
    services = [] if args.host_wide else service_names(
        json.loads(Path(__file__).with_name('platform').joinpath('inventory.json').read_text()), host, args.unit)
    if args.planned_restart and (args.host_wide or args.state_dir):
        parser.error('Planned restart markers require explicit deployment units')
    payload = dict(host=host, services=services, seconds=args.seconds, reason=args.reason)
    if config:
        result = request_from_peer(args.state_dir, payload)
    else:
        # Sky deploys can reach Sky while the controller has no route to Mini.
        # Run this helper on the target and use its provisioned private peer route.
        command = 'python3 - --peer-request ' + shlex.quote(json.dumps(payload))
        response = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, command],
                                  input=Path(__file__).read_text(), capture_output=True, text=True, timeout=60, check=True)
        result = json.loads(response.stdout)
    if args.planned_restart:
        inventory = json.loads(Path(__file__).with_name('platform').joinpath('inventory.json').read_text())
        ports = [row['runtime_port'] for row in inventory['hosts'][host]['services'] if row['unit'] in args.unit]
        # Target clock determines marker lifetime; no credentials are transferred.
        code = """import json,pathlib,time,os
root=pathlib.Path.home()/'.local/share/server-tooling-monitoring/runtime-state'
root.mkdir(parents=True,exist_ok=True,mode=0o700)
now=time.time()
for port in PORTS:
 p=root/(str(port)+'.planned.json')
 tmp=p.with_suffix('.tmp')
 tmp.write_text(json.dumps(dict(startsAt=now,endsAt=now+SECONDS)))
 tmp.chmod(0o600)
 os.replace(tmp,p)
""".replace('PORTS', repr(ports)).replace('SECONDS', str(args.seconds))
        subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', host, 'python3 -'],
                       input=code, text=True, timeout=30, check=True)
    print('Maintenance active for ' + host + '/' + (', '.join(services) or 'all services') +
          ': ' + str(args.seconds) + ' seconds; automatically expires.')
    return result


if __name__ == '__main__':
    try:
        if sys.argv[1:2] == ['--peer-request']:
            result = request_from_peer(Path.home() / '.local/share/aiops', json.loads(sys.argv[2]))
            print(json.dumps(result))
        else:
            main()
    except Exception:
        # Avoid response bodies, credentials and remote command dumps in deploy logs.
        print('Could not establish maintenance. Monitoring remains enabled; planned downtime may alert.', file=sys.stderr)
        sys.exit(1)
