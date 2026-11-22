import importlib.util
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sys

spec = importlib.util.spec_from_file_location('alert_maintenance', Path(__file__).with_name('maintenance.py'))
maintenance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(maintenance)


class MaintenanceMappingTests(unittest.TestCase):
    def test_multi_service_deployment_maps_units_not_project_aliases(self):
        inventory = json.loads(Path(__file__).with_name('platform').joinpath('inventory.json').read_text())
        units = [s['unit'] for s in inventory['hosts']['sky']['services'] if s['name'].startswith('top-scores') and s['name'] != 'top-scores-web']
        names = maintenance.service_names(inventory, 'sky', units)
        self.assertEqual(len(names), len(units))
        self.assertIn('top-scores-scraper', names)
        self.assertNotIn('top-scores-web', names)
        self.assertEqual(maintenance.service_names(inventory, 'mini', ['com.train-track-planner.api']), ['train-track-planner'])
        self.assertEqual(maintenance.service_names(inventory, 'sky', ['com.aiops.api']), ['aiops'])

    def test_deployment_marks_only_selected_runtime_after_maintenance_succeeds(self):
        with patch.object(sys, 'argv', ['maintenance.py','--host','sky','--unit','com.top-scores.website','--planned-restart']), patch.object(maintenance.subprocess, 'run') as run:
            run.return_value = SimpleNamespace(stdout='{}')
            maintenance.main()
            self.assertEqual(run.call_count,2)
            command = run.call_args_list[0].args[0]
            self.assertEqual(command[-2], 'sky')
            remote = shlex.split(command[-1])
            self.assertEqual(remote[:3], ['python3', '-', '--peer-request'])
            self.assertEqual(json.loads(remote[3])['services'], ['top-scores-web'])
            self.assertIn('sky',run.call_args_list[1].args[0])
            code=run.call_args_list[1].kwargs['input']
            self.assertIn('for port in [19209]:',code)
            self.assertIn('endsAt=now+180',code)
            run.reset_mock()
            run.side_effect=RuntimeError('maintenance failed')
            with self.assertRaises(RuntimeError): maintenance.main()
            self.assertEqual(run.call_count,1)

    def test_target_uses_its_configured_peer_and_private_token(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(maintenance, 'request') as post:
            state = Path(tmp)
            (state / 'secrets.env').write_text('AIOPS_PEER_TOKEN="test peer token"\n')
            for target, owner in [('sky', 'mini'), ('mini', 'sky')]:
                with self.subTest(target=target):
                    peer = 'http://' + owner + '.test:19444'
                    (state / 'config.json').write_text(json.dumps({'host': target, 'peers': {owner: peer}}))
                    payload = {'host': target, 'services': ['example'], 'seconds': 180, 'reason': 'deploy'}
                    self.assertEqual(maintenance.request_from_peer(state, payload), post.return_value)
                    post.assert_called_once_with(peer, 'test peer token', payload)
                    post.reset_mock()
                    with self.assertRaisesRegex(ValueError, 'host does not match'):
                        maintenance.request_from_peer(state, dict(payload, host=owner))
                    post.assert_not_called()

    def test_unknown_units_cannot_broaden_to_host_wide_silence(self):
        with self.assertRaises(ValueError):
            maintenance.service_names({'hosts': {}}, 'sky', ['missing'])
        with self.assertRaises(ValueError):
            maintenance.service_names({'hosts': {}}, 'sky', [])


if __name__ == '__main__':
    unittest.main()
