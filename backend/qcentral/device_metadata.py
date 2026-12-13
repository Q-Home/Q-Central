"""Administrator-managed device labels, separate from agent-reported fields."""
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import Session, select

from .db import get_session
from .models import AuditLog, Device, User, UserRole
from .security import require_admin
from .locations import editor, validate_assignment
from .location_data import clean_suggestion

router=APIRouter(tags=["Devices"])


class DeviceMetadataUpdate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str | None=Field(default=None,max_length=255,strict=True)
    customer: str | None=Field(default=None,max_length=255,strict=True)
    site: str | None=Field(default=None,max_length=255,strict=True)

    @field_validator("name","customer","site",mode="before")
    @classmethod
    def clean_label(cls,value):
        if isinstance(value,str):
            value=value.strip()
            if any(ord(char)<32 or ord(char)==127 for char in value):
                raise ValueError("Gebruik één regel tekst zonder besturingstekens.")
            return value or None
        return value


class DeviceMetadataResponse(BaseModel):
    serial: str
    name: str | None
    customer: str | None
    site: str | None
    updated_at: datetime


@router.patch("/api/devices/{serial}",response_model=DeviceMetadataResponse)
@router.patch("/devices/{serial}",response_model=DeviceMetadataResponse)
def update_metadata(serial:str, body:DeviceMetadataUpdate, actor=Depends(require_admin),
                    session:Session=Depends(get_session)):
    return apply_metadata(session,actor,serial,body)


def administrator(session,actor):
    user=session.get(User,actor)
    if not user or not user.is_active or user.role not in (UserRole.admin,UserRole.superadmin):
        raise HTTPException(403,"Alleen actieve beheerders mogen toestellen bewerken.")


def apply_metadata(session,actor,serial,body,event="device_metadata_updated"):
    editor(session,actor)
    device=session.exec(select(Device).where(Device.serial==serial).with_for_update()).first()
    if not device:
        raise HTTPException(404,"Toestel niet gevonden.")
    if {"customer","site"} & body.model_fields_set:
        customer = body.customer if "customer" in body.model_fields_set else device.customer
        site = body.site if "site" in body.model_fields_set else device.site
        customer, site = validate_assignment(session, customer, site)
        # Store the pair together, including clearing a legacy NEW site.
        body = DeviceMetadataUpdate(**{**body.model_dump(exclude_unset=True), "customer":customer, "site":site})
    changes={}
    for field in sorted(body.model_fields_set):
        value=getattr(body,field)
        before=getattr(device,field)
        if before!=value:
            changes[field]={"before":before,"after":value}
            setattr(device,field,value)
    if changes:
        device.updated_at=datetime.now(timezone.utc)
        session.add(device)
        session.add(AuditLog(event=event,actor=actor,serial=serial,
            detail=json.dumps({"changes":changes},ensure_ascii=False)))
        session.commit()
        session.refresh(device)
    updated=device.updated_at
    if updated.tzinfo is None:
        updated=updated.replace(tzinfo=timezone.utc)
    return DeviceMetadataResponse(serial=device.serial,name=device.name,customer=device.customer,
        site=device.site,updated_at=updated)


@router.get("/api/devices/{serial}/metadata",response_model=DeviceMetadataResponse)
@router.get("/devices/{serial}/metadata",response_model=DeviceMetadataResponse)
def read_metadata(serial:str,actor=Depends(require_admin),session:Session=Depends(get_session)):
    editor(session,actor)
    device=session.get(Device,serial)
    if not device:
        raise HTTPException(404,"Toestel niet gevonden.")
    updated=device.updated_at
    if updated.tzinfo is None:
        updated=updated.replace(tzinfo=timezone.utc)
    return DeviceMetadataResponse(serial=device.serial,name=device.name,customer=device.customer,
        site=device.site,updated_at=updated)


@router.get("/api/devices/{serial}/location-suggestion")
@router.get("/devices/{serial}/location-suggestion")
def location_suggestion(serial: str, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor)
    if not session.get(Device, serial):
        raise HTTPException(404, "Toestel niet gevonden.")
    heartbeat = session.exec(select(AuditLog).where(
        AuditLog.serial == serial, AuditLog.event == "heartbeat").order_by(
        AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1)).first()
    try:
        detail = json.loads(heartbeat.detail) if heartbeat else {}
        metrics = detail.get("metrics") or {}
        suggestion = clean_suggestion(metrics.get("location_suggestion"))
    except (ValueError, TypeError, AttributeError):
        suggestion = None
    return {"suggestion": suggestion}
