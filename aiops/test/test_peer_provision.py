import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('provision', Path(__file__).parents[1] / 'provision.py')
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


class PeerProvisionTests(unittest.TestCase):
    def provision(self, pin=''):
        self.authorisations = []
        self.pins = []

        def ssh(host, command, data=None):
            if 'ssh-keygen' in command:
                self.assertIn('-t rsa -b 4096', command)
                self.assertIn('/ssh/id_rsa', command)
            elif 'id_rsa.pub' in command:
                return 'ssh-rsa client-' + host
            elif 'ssh_host_rsa_key.pub' in command:
                return 'ssh-rsa server-' + host + ' comment'
            elif 'known_hosts_rsa' in command:
                return pin
            else:
                self.authorisations.append((host, data))
            return ''

        with patch.object(provision, 'ssh', ssh), patch.object(
                provision, 'write', lambda *args: self.pins.append(args)):
            provision.provision_ssh()

    def test_only_restricted_opposite_peer_and_dedicated_pin(self):
        self.provision()
        self.assertEqual(len(self.authorisations), 2)
        self.assertEqual(len(self.pins), 2)
        for host, other in [('mini', 'sky'), ('sky', 'mini')]:
            root = provision.HOSTS[host]['home'] + '/.local/share/aiops'
            ip = provision.HOSTS[other]['ip']
            self.assertIn((host, root + '/ssh/known_hosts_rsa',
                           f'{ip} ssh-rsa server-{other}\n'), self.pins)
            self.assertIn((host, f'restrict,command="/usr/bin/python3 {root}/runner.py" ssh-rsa client-{other}'),
                          self.authorisations)

    def test_changed_pin_requires_review(self):
        with self.assertRaisesRegex(ValueError, 'host key changed'):
            self.provision('unexpected pin')
        self.assertEqual(self.pins, [])
        self.assertEqual(self.authorisations, [])
