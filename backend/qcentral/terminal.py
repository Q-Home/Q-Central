"""Authenticated browser terminal -> pinned SSH connection to one enrolled device."""
import asyncio
import contextlib
import ipaddress
import json
import os
import secrets
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import asyncssh
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlmodel import Session

from .config import get_settings
from .audit_shell import CommandMarkers, shell_command
from .ssh_recordings import Recorder, RecordingError, RecordingLimit
from .db import get_session, engine
from .models import AuditLog, Device, DeviceSSHHost, DeviceStatus, User, UserRole
from .security import SESSION_COOKIE_NAME, require_admin, require_agent_token, verify_admin_session, verify_secret

router = APIRouter(tags=['SSH terminal'])
SSH_PORT = 2222
MAX_SESSION_SECONDS = 1800
IDLE_SECONDS = 300
ACCESS_CHECK_SECONDS = 5


def admin_user(session, actor):
    user = session.get(User, actor)
    if not user or not user.is_active or user.role not in (UserRole.admin, UserRole.superadmin):
        raise HTTPException(403, 'An active administrator account is required for SSH')
    return user


def ssh_device(session, serial):
    device = session.get(Device, serial)
    if not device:
        raise HTTPException(404, 'Device not found')
    if not device.authorized or device.status == DeviceStatus.disabled:
        raise HTTPException(403, 'Device is not authorized for SSH')
    return device


def target_ip(device):
    try:
        address = ipaddress.ip_address(device.ip_address or '')
    except ValueError:
        raise HTTPException(409, 'Device has no valid IP address')
    if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_link_local:
        raise HTTPException(409, 'Device IP address cannot be used for SSH')
    return str(address)


def client_key(serial):
    directory = Path(get_settings().ssh_key_dir)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / (sha256(serial.encode()).hexdigest() + '.key')
    if not path.exists():
        # Publish a complete key atomically; concurrent workers reuse the winner.
        temporary = directory / ('.' + secrets.token_hex(16))
        try:
            with open(temporary, 'xb') as stream:
                os.chmod(temporary, 0o600)
                stream.write(asyncssh.generate_private_key('ssh-ed25519').export_private_key())
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
        finally:
            temporary.unlink(missing_ok=True)
    return asyncssh.read_private_key(path)


class BootstrapRequest(BaseModel):
    serial: str = Field(min_length=1, max_length=128)
    host_key: str = Field(min_length=20, max_length=1024)
    ready: bool = False


@router.post('/api/agent/ssh/bootstrap')
@router.post('/agent/ssh/bootstrap')
def bootstrap(body: BootstrapRequest, session: Session = Depends(get_session), token=Depends(require_agent_token)):
    device = session.get(Device, body.serial)
    if not device or not verify_secret(token, device.agent_token_hash):
        raise HTTPException(401, 'Invalid agent token')
    ssh_device(session, body.serial)
    try:
        key = asyncssh.import_public_key(body.host_key)
        if key.get_algorithm() != 'ssh-ed25519':
            raise ValueError('Ed25519 host key required')
    except (ValueError, asyncssh.KeyImportError):
        raise HTTPException(422, 'Invalid SSH host key')
    public = key.export_public_key().decode().strip()
    host = session.get(DeviceSSHHost, body.serial)
    if host and host.public_key != public:
        # The authenticated agent can rotate a host key; record the change.
        session.add(AuditLog(event='ssh_host_key_rotated', actor='agent', serial=body.serial))
    host = host or DeviceSSHHost(serial=body.serial, public_key=public)
    host.public_key, host.ready, host.updated_at = public, body.ready, datetime.now(timezone.utc)
    session.add(host)
    public_client = client_key(body.serial).export_public_key().decode().strip()
    session.commit()
    return {'public_key': public_client, 'username': 'root'}


def connection_details(session, serial, actor):
    admin_user(session, actor)
    device = ssh_device(session, serial)
    host = session.get(DeviceSSHHost, serial)
    if not host or not host.ready:
        raise HTTPException(409, 'SSH is not ready. Update the Q-Box agent and wait for its next heartbeat.')
    last_seen = device.last_seen
    if not last_seen or time.time() - last_seen.replace(tzinfo=timezone.utc).timestamp() > 600:
        raise HTTPException(409, 'Device is offline or its heartbeat is stale')
    return target_ip(device), host.public_key


@router.get('/api/devices/{serial}/ssh')
@router.get('/devices/{serial}/ssh')
def status(serial: str, actor=Depends(require_admin), session: Session = Depends(get_session)):
    target, _ = connection_details(session, serial, actor)
    return {'serial': serial, 'ip_address': target, 'username': 'root', 'port': SSH_PORT, 'ready': True}


def audit(event, actor, serial, detail=None):
    with Session(engine) as session:
        session.add(AuditLog(event=event, actor=actor, serial=serial, detail=detail))
        session.commit()


def websocket_access(websocket, serial):
    expected = str(get_settings().external_url).rstrip('/')
    if websocket.headers.get('origin') != expected:
        raise HTTPException(403, 'Invalid terminal origin')
    actor = verify_admin_session(websocket.cookies.get(SESSION_COOKIE_NAME))
    with Session(engine) as session:
        target, host_key = connection_details(session, serial, actor)
    return actor, target, host_key


def terminal_size(message):
    cols, rows = message.get('cols'), message.get('rows')
    if type(cols) is not int or type(rows) is not int or not 2 <= cols <= 500 or not 1 <= rows <= 200:
        raise ValueError('Invalid terminal dimensions')
    return cols, rows


async def relay(websocket, process, check_access, recorder, markers):
    activity = time.monotonic()

    async def output():
        async def deliver(events):
            for kind,data in events:
                await recorder.append(kind,data)
                if kind == "o":
                    await websocket.send_bytes(data)
        while chunk := await process.stdout.read(16384):
            await deliver(markers.feed(chunk))
        await deliver(markers.feed(b"",final=True))

    async def incoming():
        nonlocal activity
        while True:
            raw = await websocket.receive_text()
            if len(raw) > 65536:
                raise ValueError('Terminal frame too large')
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError('Invalid terminal message')
            if message.get('type') == 'input':
                data = message.get('data')
                if not isinstance(data, str) or len(data) > 32768:
                    raise ValueError('Invalid terminal input')
                activity = time.monotonic()
                await recorder.append('i',data.encode())
                process.stdin.write(data.encode())
                await process.stdin.drain()
            elif message.get('type') == 'resize':
                cols,rows = terminal_size(message)
                await recorder.append('r',{'cols':cols,'rows':rows})
                process.change_terminal_size(cols,rows)
            else:
                raise ValueError('Invalid terminal message')

    async def guard():
        while True:
            await asyncio.sleep(ACCESS_CHECK_SECONDS)
            check_access()
            if time.monotonic() - activity > IDLE_SECONDS:
                raise TimeoutError('Terminal idle timeout')

    tasks = [asyncio.create_task(fn()) for fn in (output, incoming, guard)]
    try:
        done, _ = await asyncio.wait(tasks, timeout=MAX_SESSION_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket('/api/devices/{serial}/ssh/ws')
@router.websocket('/devices/{serial}/ssh/ws')
async def terminal(websocket: WebSocket, serial: str):
    try:
        actor, target, host_key = websocket_access(websocket, serial)
    except HTTPException:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    opened = False
    recorder, recording_status, recording_reason = None, "closed", None
    nonce = secrets.token_urlsafe(24)
    try:
        try:
            recorder = await asyncio.to_thread(Recorder,serial,actor,target)
        except Exception as exc:
            raise RecordingError("SSH recording could not start") from exc
        pinned = asyncssh.import_known_hosts(f'[{target}]:{SSH_PORT} {host_key}\n')
        async with asyncssh.connect(target, port=SSH_PORT, username='root',
                client_keys=[client_key(serial)], known_hosts=pinned, config=None,
                agent_path=None, password_auth=False, kbdint_auth=False,
                connect_timeout=15, login_timeout=15) as connection:
            async with connection.create_process(command=shell_command(nonce), term_type='xterm-256color', term_size=(100, 30),
                                                  encoding=None, stderr=asyncssh.STDOUT) as process:
                audit('ssh_session_opened', actor, serial, json.dumps({'target':target,'recording_id':recorder.id}))
                opened = True
                await websocket.send_json({'type': 'connected', 'ip_address': target, 'username': 'root', 'recording_id': recorder.id, 'recording': True})
                def check_access():
                    current_actor, current_target, current_key = websocket_access(websocket, serial)
                    if (current_actor, current_target, current_key) != (actor, target, host_key):
                        raise HTTPException(403, 'SSH access changed')
                await relay(websocket, process, check_access, recorder, CommandMarkers(nonce))
                if process.exit_status not in (None,0):
                    recording_status, recording_reason = 'failed', 'ssh_exit_'+str(process.exit_status)
    except WebSocketDisconnect:
        recording_reason = "browser_disconnected"
    except RecordingError as exc:
        recording_status = "limit_reached" if isinstance(exc,RecordingLimit) else "failed"
        recording_reason = "recording_limit" if isinstance(exc,RecordingLimit) else "recording_write_failed"
        audit("ssh_recording_failed",actor,serial,recording_reason)
        with contextlib.suppress(RuntimeError,WebSocketDisconnect):
            await websocket.send_json({"type":"error","message":
                "De SSH-opname kon niet worden voortgezet. De sessie is gestopt om ongeregistreerde invoer te voorkomen."})
    except (OSError, asyncssh.Error, HTTPException, ValueError, TimeoutError) as exc:
        recording_status, recording_reason = "failed", type(exc).__name__
        # Audit failure type only; do not leak credentials or key material.
        audit('ssh_session_failed', actor, serial, type(exc).__name__)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.send_json({'type': 'error', 'message':
                'SSH-verbinding gesloten of mislukt. Controleer agent, netwerk, SSH-service en je beheerderssessie.'})
    finally:
        if recorder:
            try:
                await recorder.finish(recording_status,recording_reason)
            except Exception:
                audit("ssh_recording_finalize_failed",actor,serial,recorder.id)
        if opened:
            audit('ssh_session_closed', actor, serial, recorder.id if recorder else None)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close()
