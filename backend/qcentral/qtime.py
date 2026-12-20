"""Broker only the Q-Time service of an authorized, freshly reporting device."""
import hmac
import ipaddress
import json
import re
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlmodel import Session, select, func

from .config import get_settings
from .db import get_session
from .models import AuditLog, Device, DeviceStatus
from .security import require_portal_token

router = APIRouter(tags=["Q-Time"], dependencies=[Depends(require_portal_token)])
SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}")
MAX_BODY = 8 * 1024 * 1024


def record_overlay(device, body, preferred):
    """Use the authenticated heartbeat, including older agents' metrics. Never rebind a pinned node."""
    body.metrics.pop("_qtime_overlay", None)
    device.ip_address = body.ip_address or device.ip_address
    zt = body.metrics.get("zerotier")
    if not isinstance(zt, dict) or not isinstance(zt.get("networks"), list):
        return
    node = str(zt.get("node_id") or "").lower()
    if not re.fullmatch("[0-9a-f]{10}", node):
        return
    if any(v and v.lower() != node for v in (device.zerotier_node_id, body.zerotier_node_id)):
        return
    candidates = set()
    for entry in zt["networks"]:
        if not isinstance(entry, dict) or entry.get("status") != "OK":
            continue
        network = str(entry.get("id") or "").lower()
        if not re.fullmatch("[0-9a-f]{16}", network):
            continue
        if any(v and v.lower() != network for v in (preferred, device.zerotier_network_id, body.zerotier_network_id)):
            continue
        addresses = entry.get("assigned_addresses")
        if not isinstance(addresses, list):
            continue
        for cidr in addresses:
            try:
                address = ipaddress.IPv4Interface(str(cidr)).ip
            except ValueError:
                continue
            if not (address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast):
                candidates.add((network, str(address)))
    if len(candidates) != 1:
        return
    network, ip = candidates.pop()
    if body.zerotier_network_id and ip != body.ip_address:
        return
    device.zerotier_node_id, device.zerotier_network_id, device.ip_address = node, network, ip
    body.metrics["_qtime_overlay"] = [node, network, ip]


def fail(code, status=409):
    raise HTTPException(status, code)


def lookup(session, serial):
    matches = session.exec(select(Device).where(func.lower(Device.serial) == serial.lower()).limit(2)).all()
    if len(matches) != 1:
        fail("unknown_device", 404)
    return matches[0]


def resolve(session, serial, building, settings):
    if not SERIAL.fullmatch(serial):
        fail("serial", 400)
    device = lookup(session, serial)
    if not device.authorized or device.status != DeviceStatus.online:
        fail("offline")
    last = session.exec(select(AuditLog).where(
        AuditLog.serial == device.serial, AuditLog.event == "heartbeat"
    ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1)).first()
    if not last or last.created_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc) - timedelta(minutes=10):
        fail("stale")
    try:
        reported = json.loads(last.detail or "{}")["metrics"]["_qtime_overlay"]
    except (ValueError, KeyError, TypeError):
        fail("missing_overlay")
    node, network, ip = device.zerotier_node_id, device.zerotier_network_id, device.ip_address
    if not node or not network or not ip or reported != [node, network, ip]:
        fail("missing_overlay")
    if not settings.zerotier_network_id or network != settings.zerotier_network_id.lower():
        fail("network")
    try:
        subnet = ipaddress.IPv4Network(settings.qtime_cidr or "")
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        fail("subnet")
    if (subnet.prefixlen < 8 or not subnet.is_private or addr not in subnet or addr.is_loopback
            or addr.is_link_local or addr.is_multicast or addr.is_unspecified
            or addr in (subnet.network_address, subnet.broadcast_address) and subnet.prefixlen < 31):
        fail("subnet")
    directory = Path(settings.qtime_directory) / serial.lower().replace(":", "-")
    try:
        cfg = json.loads((directory / "access.json").read_text())
    except (OSError, ValueError):
        fail("registration")
    if (not isinstance(cfg, dict) or cfg.get("serial") != device.serial or cfg.get("building") != building
            or cfg.get("node") != node):
        fail("binding", 403)
    port = cfg.get("port", 8443)
    if type(port) is not int or not 1 <= port <= 65535:
        fail("port")
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(directory / "ca.crt"))
    except OSError:
        fail("certificate")
    return device, port, context, cfg


def web_request(headers):
    method = headers.get("x-qtime-method", "")
    path = headers.get("x-qtime-path", "")
    if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"}:
        fail("method", 405)
    resource = path.partition("?")[0]
    if (len(path) > 8192 or not re.fullmatch(r"/[A-Za-z0-9_./~-]*", resource)
            or "//" in resource or any(x in (".", "..") for x in resource.split("/"))
            or resource.lower().startswith("/api/v1/portal") or "#" in path
            or not re.fullmatch(r"[!-~]+", path)):
        fail("path", 400)
    forwarded = {k: headers[k] for k in ("accept", "content-type") if k in headers}
    if headers.get("x-qtime-bearer"):
        forwarded["authorization"] = "Bearer " + headers["x-qtime-bearer"]
    return method, path, forwarded


async def upstream(url, context, method, headers, body):
    try:
        async with httpx.AsyncClient(verify=context, trust_env=False, follow_redirects=False,
                                     timeout=httpx.Timeout(18, connect=4)) as client:
            async with client.stream(method, url, headers=headers, content=body) as result:
                if result.is_redirect:
                    fail("redirect", 502)
                data = bytearray()
                async for chunk in result.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > 32 * 1024 * 1024:
                        fail("response_size", 502)
                allowed = {k: result.headers[k] for k in ("content-type", "content-disposition") if k in result.headers}
                return Response(bytes(data), result.status_code, headers={**allowed, "Cache-Control": "no-store"})
    except httpx.TimeoutException:
        fail("timeout", 504)
    except httpx.HTTPError:
        fail("transport", 502)


@router.post("/portal/qtime/{serial}/{operation}")
async def relay(serial: str, operation: str, request: Request, session: Session = Depends(get_session)):
    settings = get_settings()
    building = request.headers.get("x-qtime-building", "")
    if not re.fullmatch("[1-9][0-9]{0,17}", building):
        fail("building", 400)
    device, port, context, cfg = resolve(session, serial, int(building), settings)
    base = f"https://{device.ip_address}:{port}"
    if operation == "check":
        result = await upstream(base + "/api/v1/health", context, "GET", {}, b"")
        try:
            ok = result.status_code == 200 and json.loads(result.body).get("status") == "healthy"
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            fail("health", 502)
        return {"serial": device.serial, "ip": device.ip_address, "port": port,
                "node": device.zerotier_node_id, "sso": bool(cfg.get("sso") and settings.qtime_sso_secret)}
    if operation == "usage":
        if not isinstance(cfg.get("usage"), str) or len(cfg["usage"]) < 32:
            fail("usage", 503)
        return await upstream(base + "/api/v1/portal/usage", context, "GET", {"X-QTime-Token": cfg["usage"]}, b"")
    if operation == "admin":
        secret = settings.qtime_sso_secret or ""
        if (len(secret) < 32 or not hmac.compare_digest(secret.encode(), request.headers.get("x-qtime-sso", "").encode())
                or not isinstance(cfg.get("sso"), str) or len(cfg["sso"]) < 32 or cfg["sso"] == cfg.get("usage")):
            fail("sso", 403)
        try:
            data = await request.json()
        except ValueError:
            fail("subject", 400)
        if not isinstance(data, dict) or not re.fullmatch("[1-9][0-9]{0,18}", str(data.get("subject", ""))):
            fail("subject", 400)
        payload = json.dumps({"subject": str(data["subject"]), "renew": data.get("renew") is True}).encode()
        return await upstream(base + "/api/v1/portal/admin", context, "POST",
                              {"X-QTime-SSO": cfg["sso"], "Content-Type": "application/json"}, payload)
    if operation != "web":
        fail("operation", 404)
    if request.headers.get("x-qtime-node") != device.zerotier_node_id:
        fail("node", 403)
    method, path, headers = web_request(request.headers)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY:
            fail("body_size", 413)
    return await upstream(base + path, context, method, headers, bytes(body))
