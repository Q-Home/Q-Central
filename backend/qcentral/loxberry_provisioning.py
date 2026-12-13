"""New-install password hand-off: persist first, apply on device, then activate."""
import json
import secrets
import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .db import get_session
from .loxberry_secrets import cipher
from .models import AuditLog, Device, DeviceBrowserSecret, DeviceLoxBerryProvisioning, DeviceStatus
from .security import require_agent_token, verify_secret

router = APIRouter(tags=["LoxBerry provisioning"])


class PrepareRequest(BaseModel):
    serial: str = Field(min_length=1,max_length=128)
    claim_token: SecretStr


class AgentRequest(BaseModel):
    serial: str = Field(min_length=1,max_length=128)


class CompleteRequest(AgentRequest):
    revision: str = Field(min_length=20,max_length=128)


def public_state(plan):
    return {"status":plan.status,"revision":plan.revision} if plan else {"status":"skipped"}


def plan_credentials(plan):
    try:
        value=json.loads(cipher().decrypt(plan.ciphertext.encode()))
        if (value.pop("serial",None)!=plan.serial or value.get("username")!="loxberry"
                or not isinstance(value.get("password"),str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}",value["password"])):
            raise ValueError("Invalid provisioning secret")
        return value
    except Exception:
        raise HTTPException(409,"Provisioning secret cannot be opened")


def agent_device(session, serial, token):
    device = session.exec(select(Device).where(Device.serial==serial).with_for_update()).first()
    if not device or not verify_secret(token,device.agent_token_hash):
        raise HTTPException(401,"Invalid agent token")
    if device.status == DeviceStatus.disabled:
        raise HTTPException(403,"Device disabled")
    return device


def require_ready(session, serial):
    plan = session.get(DeviceLoxBerryProvisioning,serial)
    if plan and plan.status == "pending":
        raise HTTPException(409,"Het unieke LoxBerry-wachtwoord wordt nog ingesteld. Probeer straks opnieuw.")


@router.post("/api/provision/loxberry/prepare")
@router.post("/provision/loxberry/prepare")
def prepare(body:PrepareRequest, response:Response, session:Session=Depends(get_session)):
    response.headers["Cache-Control"]="no-store"
    # Serialize prepare against other installers enrolling the same serial.
    device = session.exec(select(Device).where(Device.serial==body.serial).with_for_update()).first()
    if not device or not verify_secret(body.claim_token.get_secret_value(),device.claim_token_hash):
        raise HTTPException(401,"Invalid serial or claim token")
    if device.status == DeviceStatus.disabled:
        raise HTTPException(403,"Device disabled")
    plan = session.get(DeviceLoxBerryProvisioning,body.serial)
    if plan:
        return public_state(plan)
    # Existing enrollments and manually configured credentials are never rotated.
    if device.agent_token_hash or session.get(DeviceBrowserSecret,body.serial):
        return {"status":"skipped"}
    value={"serial":body.serial,"username":"loxberry","password":secrets.token_urlsafe(32)}
    plan=DeviceLoxBerryProvisioning(serial=body.serial,revision=secrets.token_urlsafe(24),
        ciphertext=cipher().encrypt(json.dumps(value).encode()).decode())
    session.add(plan)
    session.add(AuditLog(event="loxberry_password_prepared",actor="installer",serial=body.serial))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        plan=session.get(DeviceLoxBerryProvisioning,body.serial)
        if not plan:
            raise
    return public_state(plan)


@router.post("/api/agent/loxberry/provision")
@router.post("/agent/loxberry/provision")
def desired(body:AgentRequest, response:Response, token=Depends(require_agent_token),
            session:Session=Depends(get_session)):
    response.headers["Cache-Control"]="no-store"
    agent_device(session,body.serial,token)
    plan=session.get(DeviceLoxBerryProvisioning,body.serial)
    state=public_state(plan)
    if plan and plan.status=="pending":
        state["credentials"]=plan_credentials(plan)
    return state


@router.post("/api/agent/loxberry/provision/complete")
@router.post("/agent/loxberry/provision/complete")
def complete(body:CompleteRequest, response:Response, token=Depends(require_agent_token),
             session:Session=Depends(get_session)):
    response.headers["Cache-Control"]="no-store"
    agent_device(session,body.serial,token)
    plan=session.exec(select(DeviceLoxBerryProvisioning).where(
        DeviceLoxBerryProvisioning.serial==body.serial).with_for_update()).first()
    if not plan or not secrets.compare_digest(plan.revision,body.revision):
        raise HTTPException(409,"Provisioning revision mismatch")
    if plan.status=="applied":
        return public_state(plan)
    if session.get(DeviceBrowserSecret,body.serial):
        raise HTTPException(409,"Device already has a browser secret")
    plan_credentials(plan)
    # Same encrypted payload and serial binding as manually saved browser secrets.
    session.add(DeviceBrowserSecret(serial=body.serial,ciphertext=plan.ciphertext,
        updated_by="provisioning"))
    plan.ciphertext=None
    plan.status,plan.applied_at="applied",datetime.now(timezone.utc)
    session.add(plan)
    session.add(AuditLog(event="loxberry_password_provisioned",actor="agent",serial=body.serial))
    session.commit()
    return public_state(plan)
