"""Publish the last successful Ubuntu unattended-upgrades run for Healthcheck."""
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


LOG = Path('/var/log/unattended-upgrades/unattended-upgrades.log')
OUTPUT = Path('/var/lib/server-tooling/metrics/security_updates.prom')


def completed_run(lines):
    packages = None
    complete = None
    for line in lines:
        if ' INFO Starting unattended upgrades script' in line:
            packages = complete = None
        elif ' INFO Packages that will be upgraded: ' in line:
            packages = line.split('upgraded: ', 1)[1].split()
        elif ' INFO No packages found that can be upgraded unattended' in line:
            complete = (line, [])
        elif ' INFO All upgrades installed' in line and packages:
            complete = (line, packages)
    if not complete:
        raise ValueError('No completed unattended upgrade in latest log session')
    line, packages = complete
    return int(datetime.fromisoformat(line[:19]).timestamp()), packages


def security_count(cache, packages):
    count = 0
    for name in packages:
        installed = cache[name].installed if name in cache else None
        archives = {o.archive for o in installed.origins if o.archive != 'now'} if installed else set()
        if not archives:
            return -1  # No repository evidence for this installed version.
        if any(a.endswith('-security') for a in archives):
            count += 1
    return count


def publish(path, timestamp, patches, pending, reboot):
    values = {
        'last_run_timestamp_seconds': timestamp,
        'vulnerability_patches_applied': patches,
        'vulnerability_patch_count_supported': int(patches >= 0),
        'reboot_required': int(reboot),
        'pending_package_updates_after': pending,
        'last_run_dry_run': 0,
    }
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    with NamedTemporaryFile('w', dir=path.parent, delete=False) as f:
        for key, value in values.items():
            f.write(f'# TYPE security_updates_{key} gauge\nsecurity_updates_{key} {value}\n')
    tmp = Path(f.name)
    tmp.chmod(0o644)
    tmp.replace(path)


if __name__ == '__main__':
    import apt

    with LOG.open() as log:
        timestamp, packages = completed_run(log)
    cache = apt.Cache()
    publish(OUTPUT, timestamp, security_count(cache, packages),
            sum(p.is_upgradable for p in cache), Path('/run/reboot-required').exists())
