"""Durable, encrypted SSH recordings with a verified event chain and admin APIs."""
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse, JSONResponse
from types import SimpleNamespace
from sqlmodel import Session, select

from .config import get_settings
from .db import engine, get_session
from .models import SSHRecording, User, UserRole, AuditLog
from .security import require_admin

class NoStoreJSON(JSONResponse):
    def __init__(self, content, **kwargs):
        headers = dict(kwargs.pop("headers",None) or {})
        headers["Cache-Control"] = "no-store"
        super().__init__(content,headers=headers,**kwargs)


router = APIRouter(tags=["SSH recordings"],default_response_class=NoStoreJSON)
ZERO = "0"*64


class RecordingError(Exception):
    pass


class RecordingLimit(RecordingError):
    pass


def cipher():
    settings = get_settings()
    key = settings.ssh_recording_key
    if not key:
        key = base64.urlsafe_b64encode(hashlib.sha256(
            ("qcentral-ssh-recording-v1:" + settings.secret_key).encode()).digest())
    return Fernet(key)


def recording_path(identifier):
    if not re.fullmatch(r"[a-f0-9]{32}",identifier):
        raise RecordingError("Invalid recording identifier")
    return Path(get_settings().ssh_recording_dir) / (identifier + ".qrec")


def canonical(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode()


def metadata(row):
    result = {name:getattr(row,name) for name in (
        "id","serial","actor","actor_name","target","started_at","ended_at","status",
        "event_count","byte_count","duration","last_digest","reason")}
    for name in ("started_at","ended_at"):
        if result[name]:
            value = result[name]
            result[name] = (value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)).isoformat()
    return result


def administrator(session, actor):
    user = session.get(User,actor)
    if not user or not user.is_active or user.role not in (UserRole.admin,UserRole.superadmin):
        raise HTTPException(403,"Een actieve beheerder is vereist voor SSH-opnames.")
    return user


def available(session, identifier, actor):
    administrator(session,actor)
    row = session.get(SSHRecording,identifier)
    if not row:
        raise HTTPException(404,"SSH-opname niet gevonden.")
    return row


class Recorder:
    def __init__(self, serial, actor, target):
        self.id = secrets.token_hex(16)
        self.lock = asyncio.Lock()
        self.start = time.monotonic()
        self.seq, self.bytes, self.digest = 0, 0, ZERO
        self.duration, self.last_sync = 0.0, 0.0
        self.crypto = cipher()
        self.closed = False
        self.fault = False
        directory = Path(get_settings().ssh_recording_dir)
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        fd = os.open(recording_path(self.id),os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        self.stream = os.fdopen(fd,"wb",buffering=0)
        try:
            with Session(engine) as session:
                user = session.get(User,actor)
                name = (user.full_name or user.email or actor) if user else actor
                session.add(SSHRecording(id=self.id,serial=serial,actor=actor,actor_name=name,target=target))
                session.commit()
            self._append("start",{"cols":100,"rows":30,"actor":actor,"serial":serial},True)
        except Exception as exc:
            self.stream.close()
            raise RecordingError("SSH recording could not start") from exc

    def _sync(self, status=None, reason=None):
        with Session(engine) as session:
            row = session.get(SSHRecording,self.id)
            row.event_count, row.byte_count = self.seq, self.bytes
            row.last_digest, row.duration = self.digest, self.duration
            if status:
                row.status, row.reason = status, reason
                row.ended_at = datetime.now(timezone.utc)
            session.add(row)
            session.commit()
        self.last_sync = time.monotonic()

    def _append(self, kind, data, force=False):
        if self.closed:
            raise RecordingError("Recording closed")
        settings = get_settings()
        size = len(data) if isinstance(data,bytes) else len(canonical(data))
        if not force and (self.bytes+size > settings.ssh_recording_max_bytes
                          or self.seq >= settings.ssh_recording_max_events):
            raise RecordingLimit("Recording limit reached")
        encoded = base64.b64encode(data).decode() if isinstance(data,bytes) else data
        event = {"v":1,"id":self.id,"seq":self.seq,"time":datetime.now(timezone.utc).isoformat(),
                 "offset":max(self.duration,time.monotonic()-self.start),
                 "kind":kind,"data":encoded,"previous":self.digest}
        raw = canonical(event)
        line = self.crypto.encrypt(raw) + b"\n"
        view = memoryview(line)
        while view:
            written = self.stream.write(view)
            if not written:
                raise OSError("Recording write failed")
            view = view[written:]
        os.fsync(self.stream.fileno())
        self.seq += 1
        self.bytes += size
        self.duration = event["offset"]
        self.digest = hashlib.sha256(raw).hexdigest()
        if force or time.monotonic()-self.last_sync > 1:
            self._sync()
        return event

    async def append(self, kind, data):
        async with self.lock:
            task = asyncio.create_task(asyncio.to_thread(self._append,kind,data))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # A cancelled relay must not close a file while its durable write runs.
                try:
                    await task
                except Exception:
                    self.fault = True
                raise
            except Exception as exc:
                if not isinstance(exc,RecordingLimit):
                    self.fault = True
                if isinstance(exc,RecordingError):
                    raise
                raise RecordingError("SSH recording write failed") from exc

    def _finish(self,status,reason):
        if self.closed:
            return
        try:
            if not self.fault:
                self._append("end",{"status":status,"reason":reason},True)
            else:
                status, reason = "failed", "recording_write_failed"
        except Exception:
            status, reason = "failed", "recording_write_failed"
        finally:
            self.closed = True
            self.stream.close()
            self._sync(status,reason)

    async def finish(self, status="closed", reason=None):
        async with self.lock:
            task = asyncio.create_task(asyncio.to_thread(self._finish,status,reason))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise


def verified_events(row, recover=False):
    previous, sequence, elapsed = ZERO, 0, 0.0
    anchored = row.event_count == 0
    crypto = cipher()
    try:
        with recording_path(row.id).open("rb") as stream:
            for line in stream:
                if not recover and row.status in ("interrupted","failed") and sequence >= row.event_count:
                    break
                if not line.endswith(b"\n"):
                    if recover:
                        break
                    raise RecordingError("Incomplete recording")
                raw = crypto.decrypt(line.strip())
                event = json.loads(raw)
                if (event.get("id") != row.id or event.get("seq") != sequence
                        or event.get("previous") != previous or event.get("offset",-1) < elapsed):
                    raise RecordingError("Recording chain mismatch")
                previous = hashlib.sha256(raw).hexdigest()
                sequence += 1
                elapsed = event["offset"]
                if sequence == row.event_count:
                    if previous != row.last_digest:
                        raise RecordingError("Recording anchor mismatch")
                    anchored = True
                yield event
        if not anchored:
            raise RecordingError("Recording anchor missing")
        if not recover and (sequence != row.event_count or previous != row.last_digest):
            raise RecordingError("Recording is incomplete")
    except (OSError,ValueError,InvalidToken,KeyError,TypeError) as exc:
        raise RecordingError("Recording cannot be verified") from exc


def recover_recordings():
    # A single API process owns all web-SSH sessions; restart ends their connections.
    with Session(engine) as session:
        rows = session.exec(select(SSHRecording).where(SSHRecording.status=="recording")).all()
        for row in rows:
            try:
                count, digest, duration, byte_count = 0, ZERO, 0.0, 0
                for event in verified_events(row,recover=True):
                    count += 1
                    byte_count += len(base64.b64decode(event["data"])) if event["kind"] in ("i","o") else len(canonical(event["data"]))
                    digest, duration = hashlib.sha256(canonical(event)).hexdigest(), event["offset"]
                row.event_count, row.last_digest, row.duration, row.byte_count = count, digest, duration, byte_count
                row.status, row.reason = "interrupted", "api_restarted"
            except RecordingError:
                row.status, row.reason = "corrupt", "integrity_check_failed"
            row.ended_at = datetime.now(timezone.utc)
            session.add(row)
        session.commit()


@router.get("/api/ssh/recordings")
@router.get("/ssh/recordings")
def recordings(serial: str|None=None, actor_filter: str|None=None,
               limit: int=Query(50,ge=1,le=100), offset: int=Query(0,ge=0),
               actor=Depends(require_admin), session:Session=Depends(get_session)):
    administrator(session,actor)
    statement = select(SSHRecording)
    if serial:
        statement = statement.where(SSHRecording.serial==serial)
    if actor_filter:
        statement = statement.where(SSHRecording.actor==actor_filter)
    rows = session.exec(statement.order_by(SSHRecording.started_at.desc(),SSHRecording.id.desc()).offset(offset).limit(limit)).all()
    return {"recordings":[metadata(row) for row in rows]}


@router.get("/api/ssh/recordings/{identifier}/events")
@router.get("/ssh/recordings/{identifier}/events")
def events(identifier:str, after:int=Query(-1,ge=-1), limit:int=Query(500,ge=1,le=1000),
           actor=Depends(require_admin),session:Session=Depends(get_session)):
    row = available(session,identifier,actor)
    if row.status=="recording":
        raise HTTPException(409,"Deze SSH-sessie loopt nog. Replay is beschikbaar na afsluiten.")
    if row.status=="corrupt":
        raise HTTPException(409,"De integriteit van deze opname kon niet worden bevestigd.")
    selected, size, complete = [], 0, True
    try:
        for event in verified_events(row):
            if event["seq"] <= after:
                continue
            if selected and (len(selected)>=limit or size+len(canonical(event))>2_000_000):
                complete=False
                break
            selected.append(event)
            size += len(canonical(event))
    except RecordingError:
        raise HTTPException(409,"De opname kon niet worden geverifieerd. Controleer de opnamesleutel en opslag.")
    session.add(AuditLog(event="ssh_recording_viewed",actor=actor,serial=row.serial,detail=identifier))
    session.commit()
    return {"recording":metadata(row),"events":selected,"complete":complete,
            "integrity":"verified_prefix" if row.status in ("failed","interrupted") else "verified",
            "next_after":selected[-1]["seq"] if selected else after}


@router.get("/api/ssh/recordings/{identifier}/export")
@router.get("/ssh/recordings/{identifier}/export")
def export(identifier:str, actor=Depends(require_admin),session:Session=Depends(get_session)):
    row = available(session,identifier,actor)
    if row.status in ("recording","corrupt"):
        raise HTTPException(409,"Deze opname kan nog niet worden geëxporteerd.")
    try:
        for _ in verified_events(row):
            pass
    except RecordingError:
        raise HTTPException(409,"De opname kon niet worden geverifieerd.")
    row = SimpleNamespace(**metadata(row))
    session.add(AuditLog(event="ssh_recording_exported",actor=actor,serial=row.serial,detail=identifier))
    session.commit()
    def stream():
        yield json.dumps({"version":2,"width":100,"height":30,"timestamp":int(datetime.fromisoformat(row.started_at).timestamp()),
            "title":row.serial+" · "+row.actor,"duration":row.duration})+"\n"
        decoders = {}
        import codecs
        for event in verified_events(row):
            kind,data = event["kind"],event["data"]
            if kind in ("o","i"):
                decoder = decoders.setdefault(kind,codecs.getincrementaldecoder("utf-8")(errors="replace"))
                yield json.dumps([event["offset"],kind,decoder.decode(base64.b64decode(data))],ensure_ascii=False)+"\n"
            elif kind=="r":
                yield json.dumps([event["offset"],"r",str(data["cols"])+"x"+str(data["rows"])])+"\n"
            elif kind=="c":
                yield json.dumps([event["offset"],"m","command: "+data["command"]],ensure_ascii=False)+"\n"
    return StreamingResponse(stream(),media_type="application/x-asciicast",
        headers={"Content-Disposition":'attachment; filename="'+identifier+'.cast"',"Cache-Control":"no-store"})
