"""Exercise terminal authorization, agent trust and real SSH key validation."""
import asyncio
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import asyncssh
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine
from starlette.websockets import WebSocketDisconnect


class TerminalTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault('Q_CENTRAL_SECRET_KEY', 'qcentral-terminal-test-signing-key-at-least-32-chars')
        os.environ.setdefault('Q_CENTRAL_DATABASE_URL', 'sqlite://')
        from qcentral import terminal
        from qcentral.models import Device, DeviceSSHHost, User, UserRole
        from qcentral.security import create_admin_session, hash_secret
        self.module = terminal
        self.Device, self.Host, self.User, self.Role = Device, DeviceSSHHost, User, UserRole
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = terminal.get_settings().model_copy(update={
            'ssh_key_dir': self.tmp.name, 'ssh_recording_dir':str(Path(self.tmp.name)/'recordings'), 'external_url': 'https://central.example.test'})
        self.setting_patch = patch.object(terminal, 'get_settings', return_value=self.settings)
        self.setting_patch.start()
        self.addCleanup(self.setting_patch.stop)
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread':False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.engine_patch = patch.object(terminal, 'engine', self.engine)
        self.engine_patch.start()
        self.addCleanup(self.engine_patch.stop)
        from qcentral import ssh_recordings
        for name,value in (('engine',self.engine),('get_settings',lambda:self.settings)):
            recording_patch=patch.object(ssh_recordings,name,value)
            recording_patch.start()
            self.addCleanup(recording_patch.stop)
        app = FastAPI()
        app.include_router(terminal.router)
        def db():
            with Session(self.engine) as session:
                yield session
        app.dependency_overrides[terminal.get_session] = db
        self.client = TestClient(app, base_url='https://central.example.test')
        self.addCleanup(self.client.close)
        from qcentral.security import get_settings
        provider = get_settings().auth_mode
        self.token = create_admin_session('admin', provider=provider)
        self.client.cookies.set('qcentral_session', self.token)
        self.host_key = asyncssh.generate_private_key('ssh-ed25519')
        self.public = self.host_key.export_public_key().decode().strip()
        with Session(self.engine) as session:
            session.add(User(username='admin', credential_hash='unused', role=UserRole.admin))
            for serial, token in [('QBX-one','agent-one'), ('QBX-two','agent-two')]:
                session.add(Device(serial=serial, claim_token_hash='unused',
                    agent_token_hash=hash_secret(token), authorized=True,
                    status='online', ip_address='10.147.17.44', last_seen=datetime.now(timezone.utc)))
            session.commit()

    def bootstrap(self, serial='QBX-one', token='agent-one', ready=True, key=None):
        return self.client.post('/api/agent/ssh/bootstrap', headers={'X-Agent-Token': token},
            json={'serial':serial, 'host_key':key or self.public, 'ready':ready})

    def test_agent_bootstrap_returns_only_device_specific_public_key(self):
        response = self.bootstrap()
        self.assertEqual(response.status_code, 200)
        key = response.json()['public_key']
        self.assertTrue(key.startswith('ssh-ed25519 '))
        self.assertNotIn('PRIVATE', response.text)
        self.assertNotEqual(key, self.bootstrap('QBX-two','agent-two').json()['public_key'])
        self.assertEqual(key, self.bootstrap().json()['public_key'])
        status = self.client.get('/api/devices/QBX-one/ssh')
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['ip_address'], '10.147.17.44')
        self.assertEqual(status.json()['port'], 2222)

    def test_agent_token_cannot_bootstrap_another_device(self):
        self.assertEqual(self.bootstrap('QBX-two', 'agent-one').status_code, 401)
        self.assertEqual(self.client.post('/api/agent/ssh/bootstrap', json={
            'serial':'QBX-one', 'host_key': self.public}).status_code, 401)

    def test_invalid_key_and_disabled_agent_are_rejected(self):
        self.assertEqual(self.bootstrap(key='not-a-valid-host-key-material').status_code, 422)
        with Session(self.engine) as session:
            device = session.get(self.Device, 'QBX-one')
            device.status = 'disabled'
            session.add(device)
            session.commit()
        self.assertEqual(self.bootstrap().status_code, 403)

    def test_status_checks_session_role_account_and_agent_readiness(self):
        self.assertEqual(self.client.get('/api/devices/QBX-one/ssh').status_code, 409)
        self.bootstrap()
        with Session(self.engine) as session:
            user = session.get(self.User, 'admin')
            user.role = self.Role.readonly
            session.add(user)
            session.commit()
        self.assertEqual(self.client.get('/api/devices/QBX-one/ssh').status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get('/api/devices/QBX-one/ssh').status_code, 401)

    def test_stale_disabled_unapproved_and_loopback_targets_are_rejected(self):
        self.bootstrap()
        for field, value, status in [('last_seen',datetime.now(timezone.utc)-timedelta(hours=1),409),
                                      ('authorized',False,403), ('status','disabled',403),
                                      ('ip_address','127.0.0.1',409), ('ip_address','http://example.test',409)]:
            with self.subTest(field=field,value=value):
                with Session(self.engine) as session:
                    device = session.get(self.Device, 'QBX-one')
                    old = getattr(device,field)
                    setattr(device, field, value)
                    session.add(device)
                    session.commit()
                self.assertEqual(self.client.get('/api/devices/QBX-one/ssh').status_code,status)
                with Session(self.engine) as session:
                    device = session.get(self.Device, 'QBX-one')
                    setattr(device,field,old)
                    session.add(device)
                    session.commit()

    def test_websocket_rejects_cross_origin_and_missing_session_before_ssh(self):
        self.bootstrap()
        for origin, cookies in [('https://evil.example',True), ('https://central.example.test',False)]:
            if not cookies:
                self.client.cookies.clear()
            with patch.object(self.module.asyncssh, 'connect') as connect:
                with self.assertRaises(WebSocketDisconnect):
                    with self.client.websocket_connect('/api/devices/QBX-one/ssh/ws',headers={'origin':origin}):
                        pass
                connect.assert_not_called()

    def test_inactive_admin_and_missing_device_cannot_open_terminal(self):
        self.bootstrap()
        self.assertEqual(self.client.get('/api/devices/missing/ssh').status_code,404)
        with Session(self.engine) as session:
            user = session.get(self.User,'admin')
            user.is_active = False
            session.add(user)
            session.commit()
        self.assertEqual(self.client.get('/api/devices/QBX-one/ssh').status_code,403)

    def test_root_key_is_persistent_and_serial_cannot_escape_directory(self):
        key = self.module.client_key('../../outside')
        self.assertEqual(key.export_public_key(), self.module.client_key('../../outside').export_public_key())
        self.assertTrue(all(path.parent == Path(self.tmp.name) for path in Path(self.tmp.name).glob('*.key')))

    def test_resize_validation(self):
        self.assertEqual(self.module.terminal_size({'cols':120,'rows':40}), (120,40))
        for data in [{'cols':True,'rows':40},{'cols':0,'rows':40},{'cols':10000,'rows':40},{}]:
            with self.assertRaises(ValueError):
                self.module.terminal_size(data)

    def test_browser_websocket_relays_real_ssh_and_closes_after_role_revocation(self):
        self.bootstrap()
        expected_key = self.module.client_key('QBX-one').convert_to_public()
        host_key = self.host_key
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=loop.run_forever, daemon=True)
        thread.start()
        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                return True
            def public_key_auth_supported(self):
                return True
            def validate_public_key(self, username, key):
                return username == 'root' and key == expected_key
        async def shell(process):
            process.stdout.write('root-ready\n')
            while True:
                try:
                    line = await process.stdin.readline()
                except asyncssh.TerminalSizeChanged:
                    continue
                if not line:
                    return
                process.stdout.write('echo:' + line)
        async def start():
            return await asyncssh.listen('127.0.0.1', 0, server_factory=Server,
                server_host_keys=[host_key], process_factory=shell, line_editor=False)
        server = asyncio.run_coroutine_threadsafe(start(),loop).result(timeout=5)
        try:
            with patch.object(self.module,'SSH_PORT',server.get_port()), \
                 patch.object(self.module,'target_ip',return_value='127.0.0.1'), \
                 patch.object(self.module,'ACCESS_CHECK_SECONDS',0.05):
                with self.client.websocket_connect('/api/devices/QBX-one/ssh/ws',
                        headers={'origin':'https://central.example.test'}) as ws:
                    connected = ws.receive_json()
                    self.assertEqual(connected['type'],'connected')
                    self.assertTrue(connected['recording'])
                    recording_id = connected['recording_id']
                    self.assertIn(b'root-ready',ws.receive_bytes())
                    ws.send_json({'type':'resize','cols':120,'rows':40})
                    ws.send_json({'type':'input','data':'hello\n'})
                    self.assertIn(b'echo:hello',ws.receive_bytes())
                    with Session(self.engine) as session:
                        user = session.get(self.User,'admin')
                        user.role = self.Role.readonly
                        session.add(user)
                        session.commit()
                    self.assertEqual(ws.receive_json()['type'],'error')
                    with self.assertRaises(WebSocketDisconnect):
                        ws.receive_bytes()
        finally:
            async def close():
                server.close()
                await server.wait_closed()
            asyncio.run_coroutine_threadsafe(close(),loop).result(timeout=5)
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            loop.close()

        from qcentral import ssh_recordings
        from qcentral.models import SSHRecording
        import base64
        with Session(self.engine) as session:
            recording = session.get(SSHRecording,recording_id)
            self.assertEqual(recording.actor,"admin")
            self.assertNotEqual(recording.status,"recording")
            events = list(ssh_recordings.verified_events(recording))
        self.assertIn(b"hello\n",b"".join(base64.b64decode(event["data"]) for event in events if event["kind"]=="i"))
        self.assertIn(b"echo:hello",b"".join(base64.b64decode(event["data"]) for event in events if event["kind"]=="o"))
        self.assertIn({"cols":120,"rows":40},[event["data"] for event in events if event["kind"]=="r"])


class SSHTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_ssh_root_auth_output_resize_and_host_key_rejection(self):
        host_key = asyncssh.generate_private_key('ssh-ed25519')
        client_key = asyncssh.generate_private_key('ssh-ed25519')
        seen = []
        class Server(asyncssh.SSHServer):
            def begin_auth(self, username):
                seen.append(username)
                return True
            def public_key_auth_supported(self):
                return True
            def validate_public_key(self, username, key):
                return username == 'root' and key == client_key.convert_to_public()
        async def shell(process):
            process.stdout.write('root-ready\r\n')
            while True:
                try:
                    line = await process.stdin.readline()
                except asyncssh.TerminalSizeChanged:
                    continue
                if not line:
                    break
                process.stdout.write('echo:' + line)
        async with asyncssh.listen('127.0.0.1', 0, server_factory=Server,
                server_host_keys=[host_key], process_factory=shell, line_editor=False) as server:
            port = server.get_port()
            known = asyncssh.import_known_hosts(f'[127.0.0.1]:{port} ' + host_key.export_public_key().decode())
            async with asyncssh.connect('127.0.0.1',port=port,username='root',client_keys=[client_key],
                    known_hosts=known,config=None,agent_path=None,password_auth=False,kbdint_auth=False) as connection:
                async with connection.create_process(term_type='xterm-256color',term_size=(100,30)) as process:
                    self.assertIn('root-ready', await asyncio.wait_for(process.stdout.readline(),2))
                    process.change_terminal_size(120,40)
                    process.stdin.write('hello\n')
                    self.assertIn('echo:hello', await asyncio.wait_for(process.stdout.readline(),2))
            wrong = asyncssh.generate_private_key('ssh-ed25519')
            known = asyncssh.import_known_hosts(f'[127.0.0.1]:{port} ' + wrong.export_public_key().decode())
            with self.assertRaises(asyncssh.HostKeyNotVerifiable):
                async with asyncssh.connect('127.0.0.1',port=port,username='root',client_keys=[client_key],
                        known_hosts=known,config=None,agent_path=None,password_auth=False,kbdint_auth=False):
                    pass
        self.assertEqual(seen, ['root'])
