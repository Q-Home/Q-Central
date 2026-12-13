from datetime import datetime, timezone
from enum import Enum
from sqlmodel import Field, SQLModel


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class DeviceStatus(str, Enum):
    pending = "pending"
    online = "online"
    offline = "offline"
    disabled = "disabled"


class UserRole(str, Enum):
    superadmin = "superadmin"
    admin = "admin"
    support = "support"
    installer = "installer"
    readonly = "readonly"


class User(SQLModel, table=True):
    username: str = Field(primary_key=True, index=True)
    credential_hash: str
    role: UserRole = UserRole.admin
    full_name: str | None = None
    email: str | None = None
    is_active: bool = True
    mfa_enabled: bool = False
    mfa_seed: str | None = None
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)
    last_login_at: datetime | None = None


class Device(SQLModel, table=True):
    serial: str = Field(primary_key=True, index=True)
    claim_token_hash: str
    agent_token_hash: str | None = None
    name: str | None = None
    customer: str | None = None
    site: str | None = None
    model: str | None = None
    ip_address: str | None = None
    zerotier_node_id: str | None = None
    zerotier_network_id: str | None = None
    firmware: str | None = None
    target_firmware: str | None = None
    authorized: bool = False
    status: DeviceStatus = DeviceStatus.pending
    last_seen: datetime | None = None
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)


class AuditLog(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    event: str
    actor: str
    serial: str | None = None
    detail: str | None = None
    created_at: datetime = Field(default_factory=now_utc)


class DeviceSSHHost(SQLModel, table=True):
    serial: str = Field(primary_key=True)
    public_key: str
    ready: bool = False
    updated_at: datetime = Field(default_factory=now_utc)


class Job(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    serial: str = Field(index=True)
    kind: str
    payload_json: str
    status: str = "queued"
    result: str | None = None
    created_at: datetime = Field(default_factory=now_utc)
    updated_at: datetime = Field(default_factory=now_utc)


class BrowserTicket(SQLModel, table=True):
    digest: str = Field(primary_key=True)
    serial: str = Field(index=True)
    actor: str
    address: str
    expires_at: float = Field(index=True)
    claimed: bool = False


class SSHRecording(SQLModel, table=True):
    id: str = Field(primary_key=True)
    serial: str = Field(index=True)
    actor: str = Field(index=True)
    actor_name: str
    target: str
    started_at: datetime = Field(default_factory=now_utc,index=True)
    ended_at: datetime | None = None
    status: str = "recording"
    event_count: int = 0
    byte_count: int = 0
    duration: float = 0
    last_digest: str = "0"*64
    reason: str | None = None


class DeviceBrowserSecret(SQLModel, table=True):
    serial: str = Field(primary_key=True)
    ciphertext: str
    updated_at: datetime = Field(default_factory=now_utc)
    updated_by: str = ""


class DeviceLoxBerryProvisioning(SQLModel, table=True):
    serial: str = Field(primary_key=True)
    revision: str
    ciphertext: str | None = None
    status: str = "pending"
    created_at: datetime = Field(default_factory=now_utc)
    applied_at: datetime | None = None


class ProductionRun(SQLModel, table=True):
    id: str = Field(primary_key=True)
    ticket_digest: str = Field(index=True,unique=True)
    expires_at: float
    actor: str
    created_at: datetime = Field(default_factory=now_utc)
    serial: str | None = Field(default=None,index=True)
    claim_ciphertext: str | None = None
    status: str = "waiting"
    agent_seen: bool = False
    finished_at: datetime | None = None


# Registry tables are additive: existing device labels remain readable during rollout.
class Customer(SQLModel, table=True):
    name: str = Field(primary_key=True)
    name_key: str = Field(index=True, unique=True)
    created_at: datetime = Field(default_factory=now_utc)


class Site(SQLModel, table=True):
    id: str = Field(primary_key=True)
    customer: str = Field(index=True)
    name: str
    registry_key: str = Field(index=True, unique=True)
    address: str
    latitude: float
    longitude: float
    updated_at: datetime = Field(default_factory=now_utc)
