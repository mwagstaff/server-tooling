import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from security_metrics import completed_run, publish, security_count


START = '2026-12-16 06:35:23,622 INFO Starting unattended upgrades script'
RUN = [START, '2026-12-16 06:35:26,988 INFO Packages that will be upgraded: binutils sudo',
       '2026-12-16 06:35:37,709 INFO All upgrades installed']


class SecurityMetricsTests(unittest.TestCase):
    def test_real_completion_time_and_packages(self):
        self.assertEqual(completed_run(RUN), (
            int(datetime(2026, 12, 16, 6, 35, 37).timestamp()), ['binutils', 'sudo']))

    def test_incomplete_run_does_not_republish_previous_success(self):
        with self.assertRaises(ValueError):
            completed_run(RUN + [START])

    def test_no_updates_clears_previous_package_list(self):
        self.assertEqual(completed_run(RUN + [START,
            '2026-12-17 06:00:00,000 INFO No packages found that can be upgraded unattended'])[1], [])

    def test_security_origins_only(self):
        def package(*archives):
            origins = [SimpleNamespace(archive=a) for a in archives]
            return SimpleNamespace(installed=SimpleNamespace(origins=origins))

        cache = {'a': package('noble-security', 'noble-updates'), 'b': package('noble-updates')}
        self.assertEqual(security_count(cache, ['a', 'b']), 1)
        self.assertEqual(security_count({'c': package('now')}, ['c']), -1)

    def test_healthcheck_output_replaced_and_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'metrics/security_updates.prom'
            publish(path, 20, 4, 1, True)
            publish(path, 40, -1, 0, False)
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            self.assertEqual([s for s in path.read_text().splitlines() if not s.startswith('#')], [
                'security_updates_last_run_timestamp_seconds 40',
                'security_updates_vulnerability_patches_applied -1',
                'security_updates_vulnerability_patch_count_supported 0',
                'security_updates_reboot_required 0',
                'security_updates_pending_package_updates_after 0',
                'security_updates_last_run_dry_run 0'])
