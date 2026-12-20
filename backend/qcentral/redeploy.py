"""An admin authorises one reinstall. The box proves its current identity."""
import hashlib
import re
import secrets
import shlex
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlmodel import Session, SQLModel, Field as Column

from .config import get_settings
from .db import get_session
from .locations import editor
from .models import AuditLog, Device, DeviceStatus
from .security import hash_secret, new_token, require_admin, require_agent_token, verify_secret
from .software import _agent_releases

router = APIRouter(tags=["Redeploy"])
ROOT = Path(__file__).parent
TTL = 900


class RedeployTicket(SQLModel, table=True):
    serial: str = Column(primary_key=True)
    digest: str
    valid_until: int
    original_hash: str
    pending_hash: str | None = None
    state: str = "issued"


class RequestBody(BaseModel):
    serial: str = Field(min_length=1, max_length=255)


class Exchange(RequestBody):
    ticket: str = Field(min_length=32, max_length=72)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def eligible(session, serial):
    device = session.get(Device, serial)
    if not device:
        raise HTTPException(404, "Onbekende Q-Box.")
    if device.status == DeviceStatus.disabled or not device.authorized or not device.agent_token_hash:
        raise HTTPException(409, "Alleen geregistreerde, geautoriseerde Q-Boxen kunnen opnieuw worden geïnstalleerd.")
    return device


@router.post("/devices/redeploy")
def issue(body: RequestBody, response: Response, session: Session = Depends(get_session),
          actor: str = Depends(require_admin)):
    editor(session, actor, registry=True)
    device = eligible(session, body.serial)
    central = str(get_settings().external_url).rstrip("/")
    if not central.startswith("https://"):
        raise HTTPException(503, "Configureer eerst een HTTPS-adres voor Q-Central.")
    now = int(time.time())
    ticket = new_token("redeploy")
    current = session.get(RedeployTicket, body.serial, with_for_update=True)
    if current and current.state == "installing" and current.valid_until > now:
        raise HTTPException(409, "De installatie loopt al. Controleer de console van de Q-Box.")
    row = RedeployTicket(serial=body.serial, digest=digest(ticket),
                         original_hash=device.agent_token_hash, valid_until=now + TTL)
    session.merge(row)
    session.add(AuditLog(event="redeploy_issued", actor=actor, serial=body.serial))
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    # Ticket is passed on stdin, never in the request URL or Python arguments.
    command = (
        "(set -eu; f=$(mktemp); trap 'rm -f \"$f\"' EXIT; "
        f"curl -fsS {shlex.quote(central + '/api/agent/redeploy.py')} -o \"$f\"; "
        f"python3 \"$f\" {shlex.quote(central)} <<<'{ticket}')"
    )
    return {"command": command, "expires": now + TTL}


@router.get("/agent/redeploy.py", response_class=PlainTextResponse)
def script():
    return PlainTextResponse((ROOT / "redeploy_box.py").read_text(),
                             headers={"Cache-Control": "no-store"})


def transition(session, row, state, **values):
    result = session.execute(update(RedeployTicket).where(
        RedeployTicket.serial == row.serial, RedeployTicket.digest == row.digest,
        RedeployTicket.state == row.state,
    ).values(state=state, **values).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise HTTPException(409, "De opdracht is al gebruikt of vervangen.")


@router.post("/agent/redeploy")
def exchange(body: Exchange, response: Response, session: Session = Depends(get_session),
             token: str = Depends(require_agent_token)):
    row = session.get(RedeployTicket, body.serial)
    if not row or row.state != "issued" or row.valid_until <= time.time() or not secrets.compare_digest(
            row.digest, digest(body.ticket)):
        raise HTTPException(403, "Verkeerde Q-Box, verlopen of gebruikte opdracht.")
    device = eligible(session, body.serial)
    if row.original_hash != device.agent_token_hash or not verify_secret(token, row.original_hash):
        raise HTTPException(401, "Ongeldig agent-token.")
    latest = _agent_releases().get("latest") or {}
    if (not latest.get("ready") or not str(latest.get("url")).startswith("https://")
            or not re.fullmatch("[0-9a-fA-F]{64}", latest.get("sha256") or "")
            or not latest.get("version")):
        raise HTTPException(503, "Geen gecontroleerde agentrelease beschikbaar.")
    replacement = new_token("agent")
    transition(session, row, "installing", pending_hash=hash_secret(replacement),
               valid_until=int(time.time()) + 3600)
    session.add(AuditLog(event="redeploy_started", actor="agent", serial=body.serial))
    session.commit()
    response.headers["Cache-Control"] = "no-store"
    return {**{k: latest[k] for k in ("url", "version", "sha256")},
            "unit": (ROOT / "qbox-agent.service").read_text(),
            "token": replacement, "setup": (ROOT / "device_setup.py").read_text()}


def promote(session, device, token):
    """Called only for a non-current token, within the heartbeat transaction."""
    row = session.get(RedeployTicket, device.serial)
    if (not row or row.state != "installing" or row.valid_until <= time.time()
            or row.original_hash != device.agent_token_hash or not device.authorized
            or device.status == DeviceStatus.disabled or not verify_secret(token, row.pending_hash)):
        return False
    transition(session, row, "confirmed", pending_hash=None, original_hash="")
    device.agent_token_hash = row.pending_hash
    device.claim_token_hash = hash_secret(new_token("retired"))
    session.add(AuditLog(event="redeploy_confirmed", actor="agent", serial=device.serial))
    return True


@router.post("/agent/redeploy/check")
def check(body: Exchange, session: Session = Depends(get_session),
          token: str = Depends(require_agent_token)):
    row = session.get(RedeployTicket, body.serial)
    device = eligible(session, body.serial)
    if not row or not secrets.compare_digest(row.digest, digest(body.ticket)):
        raise HTTPException(409, "Opdracht vervangen.")
    if row.state == "confirmed" and verify_secret(token, device.agent_token_hash):
        return {"confirmed": True}
    if row.state == "installing" and verify_secret(token, row.pending_hash):
        return {"confirmed": False}
    raise HTTPException(401, "Ongeldige installatie.")


@router.post("/agent/redeploy/abort")
def abort(body: Exchange, session: Session = Depends(get_session),
          token: str = Depends(require_agent_token)):
    row = session.get(RedeployTicket, body.serial)
    if (not row or row.state != "installing" or not secrets.compare_digest(row.digest, digest(body.ticket))
            or not verify_secret(token, row.original_hash)):
        raise HTTPException(409, "Terugdraaien niet bevestigd.")
    transition(session, row, "cancelled", pending_hash=None, original_hash="")
    session.add(AuditLog(event="redeploy_cancelled", actor="agent", serial=body.serial))
    session.commit()
    return {"cancelled": True}
