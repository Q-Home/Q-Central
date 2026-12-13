"""Verify the actual installer response and the embedded setup program."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient


class EnrollmentInstallerTests(unittest.TestCase):
    def setUp(self):
        # Import after test discovery so other suites can initialize their
        # own settings before qcentral's cached configuration is loaded.
        os.environ.setdefault('Q_CENTRAL_SECRET_KEY', 'qcentral-provisioning-test-key-at-least-32-chars')
        os.environ.setdefault('Q_CENTRAL_DATABASE_URL', 'sqlite://')
        from qcentral.device_enrollment import router,stripped_router
        app = FastAPI()
        app.include_router(router)
        app.include_router(stripped_router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.releases = patch('qcentral.device_enrollment._agent_releases', return_value={
            'latest': {'ready': True, 'url': 'https://example.test/agent.tar.gz',
                       'sha256': 'a' * 64, 'version': '1.2.3'}})
        self.releases.start()
        self.addCleanup(self.releases.stop)

    def test_installer_embeds_valid_setup_before_provisioning(self):
        response = self.client.get('/api/devices/install.sh')
        self.assertEqual(response.status_code, 200)
        script = response.text
        embedded = script.split("python3 - <<'QBX_DEVICE_SETUP'\n", 1)[1].split('\nQBX_DEVICE_SETUP\n', 1)[0]
        compile(embedded, '<installer-device-setup>', 'exec')
        self.assertIn('WAIT_FOR_POWER_BUTTON', embedded)
        self.assertLess(script.index('QBX_DEVICE_SETUP'), script.index('zerotier-cli join'))
        self.assertLess(script.index('QBX_DEVICE_SETUP'), script.index('--once --provision'))

    def test_password_helper_and_retry_unit_are_installed_before_agent_enrollment(self):
        script=self.client.get('/api/devices/install.sh').text
        embedded=script.split("<<'QBX_LOXBERRY_PASSWORD_SETUP'\n",1)[1].split('\nQBX_LOXBERRY_PASSWORD_SETUP\n',1)[0]
        compile(embedded,'<loxberry-password-setup>','exec')
        self.assertIn('Restart=on-failure',script)
        self.assertIn('RestartSec=60',script)
        self.assertLess(script.index('loxberry.py --prepare'),script.index('--once --provision'))
        self.assertGreater(script.index('systemctl restart qbox-loxberry-provision.service'),script.index('--once --provision'))
        self.assertLess(script.index('systemctl enable qbox-agent.service qbox-loxberry-provision.service'),script.index('--once --provision'))

    def test_proxy_stripped_install_route_returns_the_complete_installer(self):
        full=self.client.get('/api/devices/install.sh')
        stripped=self.client.get('/devices/install.sh')
        self.assertEqual(stripped.status_code,200)
        self.assertEqual(stripped.text,full.text)
        self.assertIn('--once --provision',stripped.text)
        self.assertIn('QBX_LOXBERRY_PASSWORD_SETUP',stripped.text)

    def test_installer_has_valid_bash_syntax(self):
        bash = shutil.which('bash')
        if not bash and Path('C:/Program Files/Git/bin/bash.exe').exists():
            bash = 'C:/Program Files/Git/bin/bash.exe'
        if not bash:
            self.skipTest('bash unavailable')
        subprocess.run([bash, '-n'], input=self.client.get('/api/devices/install.sh').text,
                       text=True, check=True, capture_output=True)

    def test_no_ready_release_stops_installer(self):
        with patch('qcentral.device_enrollment._agent_releases', return_value={'latest': {}}):
            self.assertEqual(self.client.get('/api/devices/install.sh').status_code, 502)
