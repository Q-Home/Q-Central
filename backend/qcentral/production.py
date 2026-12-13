"""Factory enrollment, non-secret box labels and authenticated assignment."""
import base64
import hashlib
import json
import re
import secrets
import shlex
import time
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import quote

import qrcode
from qrcode.image.svg import SvgPathFillImage
from cryptography.fernet import Fernet
from fastapi import APIRouter,Depends,HTTPException,Response,Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel,ConfigDict,Field,SecretStr
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session,select

from .config import get_settings
from .db import get_session
from .device_metadata import DeviceMetadataUpdate,DeviceMetadataResponse,apply_metadata,administrator
from .models import ProductionRun,Device,DeviceStatus,DeviceLoxBerryProvisioning,AuditLog
from .security import require_admin,hash_secret,new_token,verify_secret
from .locations import editor

router=APIRouter(tags=["Production"])
TTL=2*60*60


class EnrollRequest(BaseModel):
    model_config=ConfigDict(extra="forbid")
    ticket: SecretStr
    serial: str


class FinishRequest(EnrollRequest):
    run_id: str


class AssignmentRequest(DeviceMetadataUpdate):
    customer: str=Field(min_length=1,max_length=255,strict=True)
    site: str=Field(min_length=1,max_length=255,strict=True)
    expected_customer: str | None=Field(max_length=255,strict=True)
    expected_site: str | None=Field(max_length=255,strict=True)


def canonical_serial(value):
    if not re.fullmatch(r"QBX-[0-9A-F]{12}",value):
        raise HTTPException(422,"Een serienummer uit het vaste Ethernet-MAC-adres is vereist.")
    mac=value[4:]
    if not int(mac,16) or int(mac[:2],16)&1:
        raise HTTPException(422,"Ongeldig Ethernet-MAC-adres.")
    return value


def cipher():
    digest=hashlib.sha256(("qcentral-production-v1:"+get_settings().secret_key).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def link(serial):
    return str(get_settings().external_url).rstrip("/")+"/assign?device="+quote(serial,safe="")


def run_payload(session,row):
    status=row.status
    device=session.get(Device,row.serial) if row.serial else None
    if row.status!="installed" and not row.agent_seen and row.expires_at<time.time():
        status="expired"
    if device and row.status!="waiting" and status!="expired":
        plan=session.get(DeviceLoxBerryProvisioning,row.serial)
        if row.status=="installed" or row.agent_seen:
            status="password_pending" if plan and plan.status=="pending" else "ready"
        elif device.agent_token_hash:
            status="installing"
    return {"id":row.id,"serial":row.serial,"status":status,"created_at":row.created_at,
        "assignment_url":link(row.serial) if device else None,
        "label_url":"/labels?device="+quote(row.serial,safe="") if device else None}


def observe_heartbeat(session,serial):
    # Called only by the authenticated heartbeat handler, in its transaction.
    rows=session.exec(select(ProductionRun).where(ProductionRun.serial==serial,
        ProductionRun.status=="enrolled",ProductionRun.agent_seen==False)).all()
    for row in rows:
        row.agent_seen=True
        session.add(row)


@router.post("/api/production/runs")
@router.post("/production/runs")
def create_run(response:Response,actor=Depends(require_admin),session:Session=Depends(get_session)):
    administrator(session,actor)
    response.headers["Cache-Control"]="no-store"
    identifier=secrets.token_hex(16)
    ticket=secrets.token_urlsafe(32)
    row=ProductionRun(id=identifier,ticket_digest=hashlib.sha256(ticket.encode()).hexdigest(),
        expires_at=time.time()+TTL,actor=actor)
    session.add(row)
    session.add(AuditLog(event="production_started",actor=actor,detail=identifier))
    session.commit()
    base=str(get_settings().external_url).rstrip("/")
    command=("curl -fsSL "+shlex.quote(base+"/api/production/install.sh")+
        " | sudo bash -s -- --central-url "+shlex.quote(base)+" --production-token "+shlex.quote(ticket))
    return {**run_payload(session,row),"command":command,"expires_in":TTL}


@router.get("/api/production/runs")
@router.get("/production/runs")
def list_runs(limit:int=Query(20,ge=1,le=100),actor=Depends(require_admin),session:Session=Depends(get_session)):
    administrator(session,actor)
    rows=session.exec(select(ProductionRun).order_by(ProductionRun.created_at.desc()).limit(limit)).all()
    return {"runs":[run_payload(session,row) for row in rows]}


@router.get("/api/production/runs/{identifier}")
@router.get("/production/runs/{identifier}")
def get_run(identifier:str,actor=Depends(require_admin),session:Session=Depends(get_session)):
    administrator(session,actor)
    row=session.get(ProductionRun,identifier)
    if not row:
        raise HTTPException(404,"Productie niet gevonden.")
    return run_payload(session,row)


def ticket_run(session,ticket):
    digest=hashlib.sha256(ticket.get_secret_value().encode()).hexdigest()
    row=session.exec(select(ProductionRun).where(ProductionRun.ticket_digest==digest).with_for_update()).first()
    if not row or row.expires_at<time.time():
        raise HTTPException(401,"Productietoken ongeldig of verlopen.")
    administrator(session,row.actor)
    return row


@router.post("/api/production/enroll")
@router.post("/production/enroll")
def enroll(body:EnrollRequest,response:Response,session:Session=Depends(get_session)):
    response.headers["Cache-Control"]="no-store"
    serial=canonical_serial(body.serial)
    row=ticket_run(session,body.ticket)
    if row.serial and row.serial!=serial:
        raise HTTPException(409,"Dit productietoken hoort al bij een andere Q-Box.")
    device=session.get(Device,serial)
    if row.serial:
        if not device or device.status==DeviceStatus.disabled or not row.claim_ciphertext:
            raise HTTPException(409,"De productie-inschrijving is niet meer beschikbaar.")
        try:
            stored=json.loads(cipher().decrypt(row.claim_ciphertext.encode()))
            if stored["serial"]!=serial or stored["run"]!=row.id:
                raise ValueError()
            claim=stored["claim"]
            if not verify_secret(claim,device.claim_token_hash):
                raise ValueError("Enrollment was replaced")
        except Exception:
            raise HTTPException(409,"De installatiegegevens kunnen niet worden geopend.")
    else:
        if device:
            raise HTTPException(409,"Dit serienummer bestaat al. Bestaande Q-Boxen worden niet opnieuw ingeschreven.")
        claim=new_token("claim")
        session.add(Device(serial=serial,claim_token_hash=hash_secret(claim),name=serial,customer="NEW",site=None))
        row.serial,row.status=serial,"enrolled"
        row.claim_ciphertext=cipher().encrypt(json.dumps({"serial":serial,"run":row.id,"claim":claim}).encode()).decode()
        session.add(row)
        session.add(AuditLog(event="production_device_registered",actor=row.actor,serial=serial,detail=row.id))
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            raise HTTPException(409,"Dit serienummer is intussen ingeschreven.")
    return {"run_id":row.id,"serial":serial,"claim_token":claim}


@router.post("/api/production/complete")
@router.post("/production/complete")
def finish(body:FinishRequest,response:Response,session:Session=Depends(get_session)):
    response.headers["Cache-Control"]="no-store"
    row=ticket_run(session,body.ticket)
    if row.id!=body.run_id or row.serial!=canonical_serial(body.serial):
        raise HTTPException(409,"Productie en serienummer komen niet overeen.")
    device=session.get(Device,row.serial)
    if not device or not device.agent_token_hash or device.status==DeviceStatus.disabled:
        raise HTTPException(409,"De agent is nog niet ingeschreven.")
    if row.status!="installed":
        row.status,row.finished_at="installed",datetime.now(timezone.utc)
        session.add(row)
        session.add(AuditLog(event="production_completed",actor=row.actor,serial=row.serial,detail=row.id))
        session.commit()
    return run_payload(session,row)


def require_production_ready(session,serial):
    row=session.exec(select(ProductionRun).where(ProductionRun.serial==serial)
        .order_by(ProductionRun.created_at.desc()).limit(1)).first()
    if row and run_payload(session,row)["status"]!="ready":
        raise HTTPException(409,"De productie van deze Q-Box is nog niet afgerond. Rond eerst de volledige installatie en agentaanmelding af.")


@router.get("/api/production/devices/{serial}/label")
@router.get("/production/devices/{serial}/label")
def label(serial:str,actor=Depends(require_admin),session:Session=Depends(get_session)):
    administrator(session,actor)
    if not session.get(Device,serial):
        raise HTTPException(404,"Toestel niet gevonden.")
    require_production_ready(session,serial)
    return {"serial":serial,"assignment_url":link(serial),"qr_url":"/api/production/devices/"+quote(serial,safe="")+"/qr.svg"}


@router.get("/api/production/devices/{serial}/qr.svg")
@router.get("/production/devices/{serial}/qr.svg")
def qr(serial:str,actor=Depends(require_admin),session:Session=Depends(get_session)):
    metadata=label(serial,actor,session)
    image=qrcode.make(metadata["assignment_url"],image_factory=SvgPathFillImage,border=4)
    return Response(image.to_string(),media_type="image/svg+xml",headers={"Cache-Control":"no-store"})


@router.post("/api/production/devices/{serial}/assign",response_model=DeviceMetadataResponse)
@router.post("/production/devices/{serial}/assign",response_model=DeviceMetadataResponse)
def assign(serial:str,body:AssignmentRequest,actor=Depends(require_admin),session:Session=Depends(get_session)):
    editor(session,actor)
    if not body.customer or not body.site or body.customer.upper()=="NEW" or body.site.upper()=="NEW":
        raise HTTPException(422,"Vul een klant en site in om de Q-Box toe te wijzen.")
    device=session.exec(select(Device).where(Device.serial==serial).with_for_update()).first()
    if not device:
        raise HTTPException(404,"Toestel niet gevonden.")
    require_production_ready(session,serial)
    if (device.customer,device.site)!=(body.expected_customer,body.expected_site):
        raise HTTPException(409,"De koppeling is intussen gewijzigd. Vernieuw de pagina en controleer de huidige toewijzing.")
    changes=DeviceMetadataUpdate(customer=body.customer,site=body.site)
    return apply_metadata(session,actor,serial,changes,"device_assigned")


@router.get("/api/production/install.sh",response_class=PlainTextResponse)
@router.get("/production/install.sh",response_class=PlainTextResponse)
def production_script():
    hardware=Path(__file__).with_name("device_setup.py").read_text()
    helper=Path(__file__).with_name("production_device_setup.py").read_text()
    return """#!/usr/bin/env bash
set -euo pipefail
CENTRAL_URL=""
PRODUCTION_TOKEN=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --central-url) CENTRAL_URL="$2"; shift 2 ;;
    --production-token) PRODUCTION_TOKEN="$2"; shift 2 ;;
    *) echo "Onbekende productie-optie" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" = "0" ] || { echo "Voer dit uit als root" >&2; exit 1; }
[ -n "$CENTRAL_URL" ] && [ -n "$PRODUCTION_TOKEN" ] || { echo "Productiegegevens ontbreken" >&2; exit 2; }
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 ca-certificates curl
workdir=$(mktemp -d /tmp/qbox-production.XXXXXX)
trap 'rm -rf "$workdir"' EXIT
cat > "$workdir/hardware.py" <<'QBOX_PRODUCTION_HARDWARE'
""" + hardware + """
QBOX_PRODUCTION_HARDWARE
cat > "$workdir/production.py" <<'QBOX_PRODUCTION_HELPER'
""" + helper + """
QBOX_PRODUCTION_HELPER
export QBOX_PRODUCTION_URL="$CENTRAL_URL" QBOX_PRODUCTION_TOKEN="$PRODUCTION_TOKEN"
python3 "$workdir/production.py" "$workdir/hardware.py"
"""
