"""Authorized remote LoxBerry browser; pages run outside the Central origin."""
import asyncio
import contextlib
import hashlib
import ipaddress
import json
import secrets
import time
from datetime import datetime, timezone

import websockets
from fastapi import APIRouter, Depends, HTTPException, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlmodel import Session

from . import loxberry_secrets
from .loxberry_provisioning import require_ready
from .loxberry_secrets import BrowserCredentials
from .config import get_settings
from .db import engine, get_session
from .models import AuditLog, BrowserTicket, Device, DeviceStatus, User, UserRole
from .security import SESSION_COOKIE_NAME, require_admin, verify_admin_session

router = APIRouter(tags=["LoxBerry browser"])
MAX_SECONDS = 1800
IDLE_SECONDS = 600
ACCESS_INTERVAL = 5


def browser_device(session, serial, actor):
    user = session.get(User, actor)
    if not user or not user.is_active or user.role not in (UserRole.admin, UserRole.superadmin):
        raise HTTPException(403, "Een actieve beheerder is vereist.")
    device = session.get(Device, serial)
    if not device:
        raise HTTPException(404, "Q-Box niet gevonden.")
    if not device.authorized or device.status == DeviceStatus.disabled:
        raise HTTPException(403, "Dit toestel is niet geautoriseerd.")
    require_ready(session,serial)
    seen = device.last_seen
    if not seen or time.time() - seen.replace(tzinfo=timezone.utc).timestamp() > 600:
        raise HTTPException(409, "Het toestel is offline of de heartbeat is verouderd.")
    try:
        address = ipaddress.ip_address(device.ip_address or "")
    except ValueError:
        raise HTTPException(409, "Het toestel heeft geen geldig IP-adres.")
    if address.is_loopback or address.is_unspecified or address.is_multicast or address.is_link_local:
        raise HTTPException(409, "Dit IP-adres is niet beschikbaar voor de browser.")
    host = "[" + str(address) + "]" if address.version == 6 else str(address)
    return str(address), "https://" + host + "/"


@router.get("/api/devices/{serial}/loxberry")
@router.get("/devices/{serial}/loxberry")
def info(serial: str, actor=Depends(require_admin), session: Session = Depends(get_session)):
    address, url = browser_device(session, serial, actor)
    return {"serial": serial, "ip_address": address, "url": url, "authentication":loxberry_secrets.status(session,serial)}


@router.put("/api/devices/{serial}/loxberry/credentials")
@router.put("/devices/{serial}/loxberry/credentials")
def save_credentials(serial:str, body:BrowserCredentials,
                     actor=Depends(require_admin), session:Session=Depends(get_session)):
    return loxberry_secrets.save(session,serial,actor,body)


@router.delete("/api/devices/{serial}/loxberry/credentials")
@router.delete("/devices/{serial}/loxberry/credentials")
def remove_credentials(serial:str, actor=Depends(require_admin), session:Session=Depends(get_session)):
    return loxberry_secrets.remove(session,serial,actor)


def issue_ticket(serial, actor, address):
    token = secrets.token_urlsafe(32)
    now = time.time()
    with Session(engine) as session:
        session.exec(delete(BrowserTicket).where(BrowserTicket.expires_at < now))
        session.add(BrowserTicket(digest=hashlib.sha256(token.encode()).hexdigest(),
                    serial=serial, actor=actor, address=address, expires_at=now + 45))
        session.commit()
    return token


class TicketRequest(BaseModel):
    token: str = Field(min_length=32, max_length=128)


@router.post("/internal/loxberry/resolve")
@router.post("/api/internal/loxberry/resolve")
def resolve(body: TicketRequest, response:Response, session: Session = Depends(get_session)):
    response.headers['Cache-Control'] = 'no-store'
    digest = hashlib.sha256(body.token.encode()).hexdigest()
    ticket = session.get(BrowserTicket, digest)
    if not ticket or ticket.claimed or ticket.expires_at < time.time():
        raise HTTPException(401, "Ongeldig of verlopen browserticket.")
    address, url = browser_device(session, ticket.serial, ticket.actor)
    if address != ticket.address:
        raise HTTPException(401, "Het toesteladres is gewijzigd.")
    credentials = loxberry_secrets.credentials(session,ticket.serial)
    result = session.exec(update(BrowserTicket).where(
        BrowserTicket.digest == digest, BrowserTicket.claimed == False,
        BrowserTicket.expires_at >= time.time()).values(claimed=True))
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(401, "Browserticket is al gebruikt.")
    session.commit()
    return {"url": url, "serial": ticket.serial, "credentials": credentials}


def audit(event, actor, serial):
    with Session(engine) as session:
        session.add(AuditLog(event=event, actor=actor, serial=serial))
        session.commit()


def websocket_access(websocket, serial):
    if websocket.headers.get("origin") != str(get_settings().external_url).rstrip("/"):
        raise HTTPException(403, "Ongeldige browser-origin.")
    actor = verify_admin_session(websocket.cookies.get(SESSION_COOKIE_NAME))
    with Session(engine) as session:
        address, _ = browser_device(session, serial, actor)
    return actor, address


def validate_input(raw):
    if len(raw) > 12_000_000:
        raise ValueError("Browserbericht te groot.")
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("type") not in {
        "pointer", "key", "text", "wheel", "viewport", "home", "back", "reload",
        "credentials", "dialog_result", "upload"
    }:
        raise ValueError("Ongeldig browserbericht.")
    return value


async def bridge(websocket, worker, check):
    activity = time.monotonic()

    async def incoming():
        nonlocal activity
        while True:
            raw = await websocket.receive_text()
            validate_input(raw)
            activity = time.monotonic()
            await worker.send(raw)

    async def outgoing():
        async for message in worker:
            if not isinstance(message, str) or len(message) > 12_000_000:
                raise ValueError("Ongeldig browserantwoord.")
            await websocket.send_text(message)

    async def guard():
        while True:
            await asyncio.sleep(ACCESS_INTERVAL)
            check()
            if time.monotonic() - activity > IDLE_SECONDS:
                raise TimeoutError("Browser inactief.")

    tasks = [asyncio.create_task(fn()) for fn in (incoming, outgoing, guard)]
    try:
        done, _ = await asyncio.wait(tasks, timeout=MAX_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/api/devices/{serial}/loxberry/ws")
@router.websocket("/devices/{serial}/loxberry/ws")
async def browser(websocket: WebSocket, serial: str):
    try:
        actor, address = websocket_access(websocket, serial)
    except HTTPException:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    opened = False
    try:
        token = issue_ticket(serial, actor, address)
        # Only the one-use ticket goes to the isolated browser, never Central cookies.
        async with websockets.connect(get_settings().browser_worker_url,
                additional_headers={"Authorization": "Bearer " + token},
                open_timeout=20, max_size=12_000_000, proxy=None) as worker:
            opened = True
            audit("loxberry_browser_opened", actor, serial)
            def check():
                if websocket_access(websocket, serial) != (actor, address):
                    raise HTTPException(403, "Browsertoegang is gewijzigd.")
            await bridge(websocket, worker, check)
    except WebSocketDisconnect:
        pass
    except (OSError, ValueError, TimeoutError, HTTPException, websockets.WebSocketException):
        audit("loxberry_browser_failed", actor, serial)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.send_json({"type": "error", "message":
                "De LoxBerry-browser is gesloten of niet bereikbaar. Controleer je sessie, de browserdienst en HTTPS naar het toestel."})
    finally:
        if opened:
            audit("loxberry_browser_closed", actor, serial)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close()
