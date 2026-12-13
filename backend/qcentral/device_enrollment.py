from pathlib import Path
import shlex

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from sqlmodel import Session, select

from .config import get_settings
from .db import get_session
from .models import AuditLog, Device, DeviceSSHHost, DeviceBrowserSecret, DeviceLoxBerryProvisioning, Job
from .schemas import RegisterSerialRequest, RegisterSerialResponse
from .security import hash_secret, new_token, require_admin
from .software import _agent_releases
from .locations import validate_assignment, editor

router = APIRouter(prefix='/api/devices', tags=['Devices'])
stripped_router = APIRouter(prefix='/devices', tags=['Devices'])
compat_router = APIRouter(tags=['Devices'])

ZEROTIER_NETWORK_ID = '9445e68adada0b99'


def _delete_device(serial: str, session: Session, actor: str):
    device = session.get(Device, serial)
    if not device:
        raise HTTPException(status_code=404, detail='device not found')
    jobs = session.exec(select(Job).where(Job.serial == serial)).all()
    old_logs = session.exec(select(AuditLog).where(AuditLog.serial == serial)).all()
    for job in jobs:
        session.delete(job)
    for log in old_logs:
        session.delete(log)
    ssh_host = session.get(DeviceSSHHost, serial)
    if ssh_host:
        session.delete(ssh_host)
    browser_secret = session.get(DeviceBrowserSecret,serial)
    if browser_secret:
        session.delete(browser_secret)
    password_plan = session.get(DeviceLoxBerryProvisioning,serial)
    if password_plan:
        session.delete(password_plan)
    session.delete(device)
    session.commit()
    return {'ok': True, 'serial': serial, 'deleted_jobs': len(jobs), 'deleted_logs': len(old_logs)}


@router.post('/add', response_model=RegisterSerialResponse)
@stripped_router.post('/add', response_model=RegisterSerialResponse)
def add_device(body: RegisterSerialRequest, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    editor(session, actor, registry=True)
    body.customer, body.site = validate_assignment(session, body.customer, body.site)
    if session.get(Device, body.serial):
        raise HTTPException(status_code=409, detail='serial already exists')
    claim_token = new_token('claim')
    device = Device(serial=body.serial, claim_token_hash=hash_secret(claim_token), name=body.name, customer=body.customer, site=body.site, model=body.model)
    session.add(device)
    session.commit()
    return RegisterSerialResponse(serial=body.serial, claim_token=claim_token)


@router.delete('/{serial}')
@stripped_router.delete('/{serial}')
def delete_device(serial: str, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    return _delete_device(serial, session, actor)


@compat_router.delete('/api/device/{serial}')
def delete_device_singular(serial: str, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    return _delete_device(serial, session, actor)


@compat_router.delete('/api/serials/{serial}')
def delete_device_serials(serial: str, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    return _delete_device(serial, session, actor)


@compat_router.post('/api/devices/{serial}/delete')
def delete_device_post(serial: str, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    return _delete_device(serial, session, actor)


@compat_router.post('/api/device/{serial}/delete')
def delete_device_post_singular(serial: str, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    return _delete_device(serial, session, actor)


@router.post('/add-command')
@stripped_router.post('/add-command')
def add_device_command(body: RegisterSerialRequest, session: Session = Depends(get_session), actor: str = Depends(require_admin)):
    result = add_device(body, session, actor)
    central = str(get_settings().external_url).rstrip('/')
    command = f"curl -fsSL {shlex.quote(central + '/api/devices/install.sh')} | sudo bash -s -- --central-url {shlex.quote(central)} --serial {shlex.quote(result.serial)} --claim-token {shlex.quote(result.claim_token)} --zerotier-network {ZEROTIER_NETWORK_ID}"
    return {'ok': True, 'serial': result.serial, 'claim_token': result.claim_token, 'install_command': command}


@router.get('/install.sh', response_class=PlainTextResponse)
@stripped_router.get('/install.sh', response_class=PlainTextResponse)
def install_script():
    releases = _agent_releases()
    latest = releases.get('latest') or {}
    if not latest.get('ready'):
        raise HTTPException(status_code=502, detail='no ready qbox-agent release found')
    url = latest['url']
    sha256 = latest['sha256']
    version = latest.get('version') or 'unknown'
    setup_script = Path(__file__).with_name('device_setup.py').read_text()
    credential_setup = Path(__file__).with_name('loxberry_device_setup.py').read_text()
    script = f'''#!/usr/bin/env bash
set -euo pipefail
CENTRAL_URL=""
SERIAL=""
CLAIM_TOKEN=""
ZEROTIER_NETWORK="{ZEROTIER_NETWORK_ID}"
while [ $# -gt 0 ]; do
  case "$1" in
    --central-url) CENTRAL_URL="$2"; shift 2 ;;
    --serial) SERIAL="$2"; shift 2 ;;
    --claim-token) CLAIM_TOKEN="$2"; shift 2 ;;
    --zerotier-network) ZEROTIER_NETWORK="$2"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = "0" ] || {{ echo "Run as root" >&2; exit 1; }}
[ -n "$CENTRAL_URL" ] && [ -n "$SERIAL" ] && [ -n "$CLAIM_TOKEN" ] || {{ echo "Missing central url, serial or claim token" >&2; exit 2; }}
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-venv python3-pip curl tar rsync ca-certificates openssh-server
python3 - <<'QBX_DEVICE_SETUP'
{setup_script}
QBX_DEVICE_SETUP
if ! command -v zerotier-cli >/dev/null 2>&1; then
  curl -fsSL https://install.zerotier.com | bash || true
fi
if command -v zerotier-cli >/dev/null 2>&1 && [ -n "$ZEROTIER_NETWORK" ]; then
  zerotier-cli join "$ZEROTIER_NETWORK" || true
fi
install -d -m 0755 /etc/qbox-agent /opt/qbox-agent
cat > /etc/qbox-agent/config.json <<JSON
{{"serial":"$SERIAL","claim_token":"$CLAIM_TOKEN","central_url":"${{CENTRAL_URL%/}}","firmware":"{version}"}}
JSON
chmod 0600 /etc/qbox-agent/config.json
workdir=$(mktemp -d /tmp/qbox-agent-install.XXXXXX)
trap 'rm -rf "$workdir"' EXIT
curl -fsSL {url!r} -o "$workdir/agent.tar.gz"
echo {sha256!r}'  '$workdir/agent.tar.gz | sha256sum -c -
tar -xzf "$workdir/agent.tar.gz" -C "$workdir"
if [ -d "$workdir/agent/qbox_agent" ]; then src="$workdir/agent"; else src=$(find "$workdir" -maxdepth 3 -type d -name qbox_agent -print -quit | xargs -r dirname); fi
[ -n "$src" ] && [ -d "$src/qbox_agent" ] || {{ echo "Agent package invalid" >&2; exit 3; }}
rsync -a --delete "$src/" /opt/qbox-agent/
python3 -m venv /opt/qbox-agent/venv
/opt/qbox-agent/venv/bin/pip install --upgrade pip
/opt/qbox-agent/venv/bin/pip install -r /opt/qbox-agent/requirements.txt
printf '%s\n' {version!r} > /etc/qbox-agent/version
install -d -m 0700 /opt/qbox-provision
cat > /opt/qbox-provision/loxberry.py <<'QBX_LOXBERRY_PASSWORD_SETUP'
{credential_setup}
QBX_LOXBERRY_PASSWORD_SETUP
chmod 0600 /opt/qbox-provision/loxberry.py
/opt/qbox-agent/venv/bin/python /opt/qbox-provision/loxberry.py --prepare
cat > /etc/systemd/system/qbox-loxberry-provision.service <<'PASSWORD_UNIT'
[Unit]
Description=Provision unique Q-Box LoxBerry credentials
After=network-online.target qbox-agent.service
Wants=network-online.target
StartLimitIntervalSec=0
[Service]
Type=oneshot
User=root
ExecStart=/opt/qbox-agent/venv/bin/python /opt/qbox-provision/loxberry.py
RemainAfterExit=yes
Restart=on-failure
RestartSec=60
TimeoutStartSec=180
UMask=0077
[Install]
WantedBy=multi-user.target
PASSWORD_UNIT
cat > /etc/systemd/system/qbox-agent.service <<'UNIT'
[Unit]
Description=Q-Box Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/qbox-agent
ExecStart=/opt/qbox-agent/venv/bin/python -m qbox_agent
Restart=always
RestartSec=10
User=root

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable qbox-agent.service qbox-loxberry-provision.service
rm -f /etc/qbox-agent/agent-token
cd /opt/qbox-agent
/opt/qbox-agent/venv/bin/python -m qbox_agent --once --provision
systemctl enable --now qbox-agent.service
systemctl restart qbox-agent.service
if ! systemctl restart qbox-loxberry-provision.service; then
  echo "LoxBerry password provisioning is pending and will retry automatically."
fi
sleep 2
systemctl --no-pager --full status qbox-agent.service | head -n 25 || true
echo "Q-Box agent installed and provisioned. Serial: $SERIAL"
'''
    return script
