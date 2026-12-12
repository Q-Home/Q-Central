import json
import tempfile
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from qbox_agent import ssh_access

KEY = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJ4Sx4Yq98ZbSLa1eGEB7HYpFRWbVPGNx+yrE+Oq5jyy'


class AgentSSHTests(unittest.TestCase):
    def test_configuration_is_accepted_by_openssh_when_available(self):
        sshd = shutil.which('sshd') or '/usr/sbin/sshd'
        if not Path(sshd).exists():
            self.skipTest('OpenSSH server unavailable on this host')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(root/'host_ed25519')],check=True)
            config = root/'sshd_config'
            config.write_text(ssh_access.server_config(root))
            subprocess.run([sshd,'-t','-f',str(config)],check=True)
            result = subprocess.run([sshd,'-T','-f',str(config),'-C','user=root,host=qcentral,addr=127.0.0.1'],
                                    capture_output=True,text=True,check=True)
            self.assertIn('passwordauthentication no',result.stdout)
            self.assertIn('authenticationmethods publickey',result.stdout)

    def test_only_plain_ed25519_public_key_is_accepted(self):
        self.assertEqual(ssh_access.public_key(KEY), KEY)
        for value in [KEY + '\ncommand="evil"', 'command="evil" ' + KEY, 'ssh-rsa AAAA', 'ssh-ed25519 AAAA']:
            with self.assertRaises(ValueError):
                ssh_access.public_key(value)

    def test_server_is_root_key_only_on_dedicated_port_without_forwarding(self):
        config = ssh_access.server_config('/etc/qbox-agent/ssh')
        for expected in ['Port 2222', 'AllowUsers root', 'PasswordAuthentication no',
                         'KbdInteractiveAuthentication no', 'AuthenticationMethods publickey',
                         'AllowTcpForwarding no', 'AllowAgentForwarding no', 'X11Forwarding no']:
            self.assertIn(expected + '\n', config)
        self.assertNotIn('/etc/ssh/sshd_config', config)

    def test_bootstrap_uses_agent_token_and_acknowledges_after_configure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'host_ed25519').touch()
            (root / 'host_ed25519.pub').write_text(KEY + ' host')
            state = root / 'state.json'
            real_path = Path
            def path(value):
                return state if value == '/etc/qbox-agent/ssh-access.json' else real_path(value)
            first = Mock(status_code=200)
            first.json.return_value = {'public_key':KEY}
            second = Mock(status_code=200)
            with patch.object(ssh_access, 'SSH_DIR', root), patch.object(ssh_access, 'Path', side_effect=path), \
                 patch.object(ssh_access, 'LAST_SYNC', 0), patch.object(ssh_access.time, 'monotonic',return_value=1000), \
                 patch.object(ssh_access.requests, 'post',side_effect=[first,second]) as post, \
                 patch.object(ssh_access.subprocess, 'run') as run:
                ssh_access.sync_access({'serial':'QBX-one','central_url':'https://central.example'}, 'agent-token')
                self.assertEqual(post.call_count,2)
                self.assertEqual(post.call_args.kwargs['headers']['X-Agent-Token'], 'agent-token')
                self.assertTrue(post.call_args.kwargs['json']['ready'])
                self.assertIn('systemd-run',run.call_args.args[0])
                self.assertIn('--configure',run.call_args.args[0])
                self.assertEqual(json.loads(state.read_text())['public_key'],KEY)

    def test_ssh_failure_does_not_break_heartbeat_or_acknowledge_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'host_ed25519').touch()
            (root / 'host_ed25519.pub').write_text(KEY)
            with patch.object(ssh_access,'SSH_DIR',root), patch.object(ssh_access,'LAST_SYNC',0), \
                 patch.object(ssh_access.time,'monotonic',return_value=1000), \
                 patch.object(ssh_access.requests,'post',side_effect=RuntimeError('offline')):
                ssh_access.sync_access({'serial':'QBX-one','central_url':'https://central.example'},'token')

    def test_http_does_not_install_root_access(self):
        with patch.object(ssh_access,'LAST_SYNC',0),patch.object(ssh_access.time,'monotonic',return_value=1000), \
             patch.object(ssh_access.requests,'post') as post,patch.object(ssh_access.subprocess,'run') as run:
            ssh_access.sync_access({'serial':'QBX-one','central_url':'http://central.example'},'token')
            post.assert_not_called()
            run.assert_not_called()
