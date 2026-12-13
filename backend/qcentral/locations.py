"""Customer/site registry. Device labels remain compatible with existing portal clients."""
import json
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .db import get_session
from .models import AuditLog, Customer, Device, Site, User, UserRole
from .security import require_admin

router = APIRouter(tags=["Customers and sites"])


def editor(session, actor, registry=False):
    user = session.get(User, actor)
    allowed = (UserRole.admin, UserRole.superadmin) if registry else (
        UserRole.admin, UserRole.superadmin, UserRole.installer)
    if not user or not user.is_active or user.role not in allowed:
        raise HTTPException(403, "Geen rechten om deze gegevens te wijzigen.")


def key(value):
    return value.strip().casefold()


def site_key(customer, name):
    return json.dumps([key(customer), key(name)], ensure_ascii=False)


def seed_customers(session):
    # Q-Home is an initial real customer, not an immutable system identity.
    # Do not recreate it after a manager has renamed it.
    with session.no_autoflush:
        if not session.exec(select(Customer)).first():
            session.add(Customer(name="Q-Home", name_key=key("Q-Home")))
        if not session.get(Customer, "NEW"):
            session.add(Customer(name="NEW", name_key=key("NEW")))
    try:
        session.commit()
    except IntegrityError:
        # Another worker may have initialized the same defaults.
        session.rollback()
        if not session.get(Customer, "NEW"):
            raise


def validate_assignment(session, customer, site):
    """Accept only registered pairs. NEW intentionally has no physical site."""
    if not customer or not session.get(Customer, customer):
        raise HTTPException(422, "Maak de klant eerst aan bij Klanten/Sites en kies hem uit de lijst.")
    if customer == "NEW":
        if site not in (None, "", "NEW"):
            raise HTTPException(422, "NEW heeft nog geen fysieke site.")
        return customer, None
    if not site or not session.exec(select(Site).where(
            Site.customer == customer, Site.name == site)).first():
        raise HTTPException(422, "Kies een bestaande site die bij deze klant hoort.")
    return customer, site


class CustomerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255, strict=True)

    @field_validator("name", mode="before")
    @classmethod
    def clean(cls, value):
        if isinstance(value, str):
            value = value.strip()
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError("Gebruik één regel tekst.")
        return value


class SiteInput(CustomerInput):
    customer: str = Field(min_length=1, max_length=255, strict=True)
    address: str = Field(min_length=1, max_length=500, strict=True)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)

    @field_validator("customer", "address", mode="before")
    @classmethod
    def clean_text(cls, value):
        return cls.clean(value)


def site_payload(row):
    return {"id": row.id, "customer": row.customer, "name": row.name, "address": row.address,
            "latitude": row.latitude, "longitude": row.longitude, "updated_at": row.updated_at}


def commit(session):
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(409, "Deze naam bestaat al.")


def log(session, event, actor, detail):
    session.add(AuditLog(event=event, actor=actor, detail=json.dumps(detail, ensure_ascii=False)))


@router.get("/api/locations")
@router.get("/locations")
def registry(actor=Depends(require_admin), session: Session=Depends(get_session)):
    user = session.get(User, actor)
    if not user or not user.is_active:
        raise HTTPException(403, "Geen toegang.")
    return {
        "customers": [{"name": row.name, "staging": row.name == "NEW"}
                      for row in session.exec(select(Customer).order_by(Customer.name)).all()],
        "sites": [site_payload(row) for row in session.exec(
            select(Site).order_by(Site.customer, Site.name)).all()]}


@router.post("/api/customers")
@router.post("/customers")
def create_customer(body: CustomerInput, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor, registry=True)
    row = Customer(name=body.name, name_key=key(body.name))
    session.add(row)
    log(session, "customer_created", actor, {"name": row.name})
    commit(session)
    return {"name": row.name}


@router.patch("/api/customers/{name:path}")
@router.patch("/customers/{name:path}")
def update_customer(name: str, body: CustomerInput, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor, registry=True)
    row = session.get(Customer, name)
    if not row:
        raise HTTPException(404, "Klant niet gevonden.")
    if name == "NEW":
        raise HTTPException(422, "NEW is de systeemklant voor nog niet toegewezen Q-Boxen.")
    if name == body.name:
        return {"name": name}
    if session.exec(select(Customer).where(Customer.name_key == key(body.name), Customer.name != name)).first():
        raise HTTPException(409, "Deze naam bestaat al.")
    # Names are the existing portal API contract; update all references atomically.
    row.name, row.name_key = body.name, key(body.name)
    session.add(row)
    for site in session.exec(select(Site).where(Site.customer == name)).all():
        site.customer, site.registry_key = body.name, site_key(body.name, site.name)
        session.add(site)
    for device in session.exec(select(Device).where(Device.customer == name)).all():
        device.customer, device.updated_at = body.name, datetime.now(timezone.utc)
        session.add(device)
    log(session, "customer_updated", actor, {"before": name, "after": body.name})
    commit(session)
    return {"name": body.name}


@router.delete("/api/customers/{name:path}")
@router.delete("/customers/{name:path}")
def delete_customer(name: str, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor, registry=True)
    row = session.get(Customer, name)
    if not row:
        raise HTTPException(404, "Klant niet gevonden.")
    if name in ("NEW", "Q-Home") or session.exec(select(Site).where(Site.customer == name)).first() or session.exec(
            select(Device).where(Device.customer == name)).first():
        raise HTTPException(409, "Deze klant is een standaardklant of heeft nog sites/devices.")
    session.delete(row)
    log(session, "customer_deleted", actor, {"name": name})
    commit(session)
    return {"ok": True}


@router.post("/api/sites")
@router.post("/sites")
def create_site(body: SiteInput, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor)
    if key(body.name) == "new" or body.customer == "NEW" or not session.get(Customer, body.customer):
        raise HTTPException(422, "Kies een bestaande klant. NEW heeft geen fysieke sites.")
    row = Site(id=str(uuid4()), **body.model_dump(), registry_key=site_key(body.customer, body.name))
    session.add(row)
    log(session, "site_created", actor, {"site": row.id, **body.model_dump()})
    commit(session)
    session.refresh(row)
    return site_payload(row)


@router.patch("/api/sites/{identifier}")
@router.patch("/sites/{identifier}")
def update_site(identifier: str, body: SiteInput, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor)
    row = session.get(Site, identifier)
    if not row:
        raise HTTPException(404, "Site niet gevonden.")
    if key(body.name) == "new":
        raise HTTPException(422, "NEW is gereserveerd voor nog niet toegewezen devices.")
    if body.customer != row.customer:
        raise HTTPException(422, "Een site blijft bij dezelfde klant. Maak een nieuwe site voor een andere klant.")
    before = site_payload(row)
    for device in session.exec(select(Device).where(
            Device.customer == row.customer, Device.site == row.name)).all():
        device.site, device.updated_at = body.name, datetime.now(timezone.utc)
        session.add(device)
    for field, value in body.model_dump().items():
        setattr(row, field, value)
    row.registry_key, row.updated_at = site_key(row.customer, row.name), datetime.now(timezone.utc)
    session.add(row)
    log(session, "site_updated", actor, {"site": identifier, "before": {
        field: before[field] for field in ("name", "address", "latitude", "longitude")},
        "after": body.model_dump()})
    commit(session)
    session.refresh(row)
    return site_payload(row)


@router.delete("/api/sites/{identifier}")
@router.delete("/sites/{identifier}")
def delete_site(identifier: str, actor=Depends(require_admin), session: Session=Depends(get_session)):
    editor(session, actor)
    row = session.get(Site, identifier)
    if not row:
        raise HTTPException(404, "Site niet gevonden.")
    if session.exec(select(Device).where(Device.customer == row.customer, Device.site == row.name)).first():
        raise HTTPException(409, "Verplaats eerst de devices van deze site.")
    session.delete(row)
    log(session, "site_deleted", actor, {"site": identifier})
    commit(session)
    return {"ok": True}
