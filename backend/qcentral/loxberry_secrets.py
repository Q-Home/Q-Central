"""Per-device encrypted HTTP credentials, never returned by the browser UI API."""
import base64
import hashlib
import json
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr

from .config import get_settings
from .models import AuditLog, Device, DeviceBrowserSecret, DeviceLoxBerryProvisioning, User, UserRole
from sqlmodel import select


class BrowserCredentials(BaseModel):
    username: str = Field(min_length=1,max_length=256)
    password: SecretStr = Field(min_length=1,max_length=2048)


def cipher():
    key = hashlib.sha256(("qcentral-loxberry-credentials-v1:" + get_settings().secret_key).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def manage_device(session, serial, actor):
    user = session.get(User,actor)
    if not user or not user.is_active or user.role not in (UserRole.admin,UserRole.superadmin):
        raise HTTPException(403,"Een actieve beheerder is vereist.")
    device = session.exec(select(Device).where(Device.serial==serial).with_for_update()).first()
    if not device:
        raise HTTPException(404,"Q-Box niet gevonden.")
    plan=session.get(DeviceLoxBerryProvisioning,serial)
    if plan and plan.status=="pending":
        raise HTTPException(409,"Het LoxBerry-wachtwoord wordt nog ingesteld. Wacht tot provisioning is afgerond.")
    return device


def status(session, serial):
    row = session.get(DeviceBrowserSecret,serial)
    return {"configured":row is not None,"source":"secret" if row else "default"}


def credentials(session, serial):
    row = session.get(DeviceBrowserSecret,serial)
    if not row:
        return {"username":"loxberry","password":"loxberry"}
    try:
        value = json.loads(cipher().decrypt(row.ciphertext.encode()))
        if value.pop("serial",None) != serial:
            raise ValueError("Secret belongs to another device")
        validated = BrowserCredentials(**value)
        return {"username":validated.username,"password":validated.password.get_secret_value()}
    except (InvalidToken,ValueError,TypeError):
        raise HTTPException(409,"Het opgeslagen LoxBerry-secret kan niet worden geopend. Bewaar de aanmeldgegevens opnieuw of controleer de centrale sleutel.")


def save(session, serial, actor, body):
    manage_device(session,serial,actor)
    value = {"serial":serial,"username":body.username,"password":body.password.get_secret_value()}
    row = session.get(DeviceBrowserSecret,serial) or DeviceBrowserSecret(serial=serial,ciphertext="")
    row.ciphertext = cipher().encrypt(json.dumps(value,ensure_ascii=False).encode()).decode()
    row.updated_at, row.updated_by = datetime.now(timezone.utc), actor
    session.add(row)
    session.add(AuditLog(event="loxberry_secret_saved",actor=actor,serial=serial))
    session.commit()
    return status(session,serial)


def remove(session, serial, actor):
    manage_device(session,serial,actor)
    row = session.get(DeviceBrowserSecret,serial)
    if row:
        session.delete(row)
    session.add(AuditLog(event="loxberry_secret_removed",actor=actor,serial=serial))
    session.commit()
    return status(session,serial)
