import asyncio
import base64
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel,Session,create_engine


class RecordingTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY","recording-test-signing-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL","sqlite://")
        from qcentral import ssh_recordings as recordings
        from qcentral.models import SSHRecording,User,UserRole
        from qcentral.security import create_admin_session,get_settings
        self.module,self.Row,self.User,self.Role=recordings,SSHRecording,User,UserRole
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings=get_settings().model_copy(update={"ssh_recording_dir":self.tmp.name})
        self.engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        for name,value in (("engine",self.engine),("get_settings",lambda:self.settings)):
            patcher=patch.object(recordings,name,value)
            patcher.start();self.addCleanup(patcher.stop)
        with Session(self.engine) as session:
            session.add(User(username="admin@example.test",credential_hash="unused",full_name="Admin One",role=UserRole.admin))
            session.commit()
        app=FastAPI();app.include_router(recordings.router)
        def db():
            with Session(self.engine) as session:yield session
        app.dependency_overrides[recordings.get_session]=db
        self.client=TestClient(app,base_url="https://central.example.test")
        self.addCleanup(self.client.close)
        token=create_admin_session("admin@example.test",provider=get_settings().auth_mode)
        self.client.cookies.set("qcentral_session",token)

    def record(self):
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        async def write():
            await recorder.append("i",b"secret-input\r")
            await recorder.append("o",b"root# \xe2")
            await recorder.append("o",b"\x82\xac\r\n")
            await recorder.append("r",{"cols":120,"rows":40})
            await recorder.append("c",{"command":"echo audit-one","cwd":"/root"})
            await recorder.finish()
        asyncio.run(write())
        return recorder

    def row(self,identifier):
        with Session(self.engine) as session:
            row=session.get(self.Row,identifier)
            session.expunge(row)
            return row

    def test_encrypted_durable_events_preserve_raw_io_operator_and_timing(self):
        recorder=self.record()
        path=self.module.recording_path(recorder.id)
        self.assertNotIn(b"secret-input",path.read_bytes())
        self.assertNotIn(b"echo audit-one",path.read_bytes())
        if os.name=="posix":self.assertEqual(path.stat().st_mode & 0o777,0o600)
        row=self.row(recorder.id)
        events=list(self.module.verified_events(row))
        self.assertEqual(row.actor_name,"Admin One")
        self.assertEqual(row.actor,"admin@example.test")
        self.assertEqual([event["seq"] for event in events],list(range(len(events))))
        self.assertEqual(b"".join(base64.b64decode(event["data"]) for event in events if event["kind"]=="o"),b"root# \xe2\x82\xac\r\n")
        self.assertTrue(all(events[i]["offset"]<=events[i+1]["offset"] for i in range(len(events)-1)))
        self.assertTrue(all("+00:00" in event["time"] for event in events))
        self.assertEqual(row.status,"closed")

    def test_paginated_events_verify_integrity_and_are_never_cached(self):
        recorder=self.record();after=-1;all_events=[]
        while True:
            response=self.client.get("/api/ssh/recordings/"+recorder.id+"/events",params={"after":after,"limit":2})
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers["cache-control"],"no-store")
            value=response.json();all_events.extend(value["events"])
            if value["complete"]:break
            after=value["next_after"]
        self.assertEqual([event["seq"] for event in all_events],list(range(len(all_events))))
        self.assertEqual(len(all_events),self.row(recorder.id).event_count)
        self.assertEqual(value["recording"]["actor"],"admin@example.test")
        self.assertTrue(value["recording"]["started_at"].endswith("+00:00"))

    def test_session_filter_and_current_admin_authorization(self):
        recorder=self.record()
        response=self.client.get("/api/ssh/recordings",params={"serial":"QBX-one","actor_filter":"admin@example.test"})
        self.assertEqual(response.json()["recordings"][0]["id"],recorder.id)
        self.assertEqual(self.client.get("/api/ssh/recordings?serial=other").json()["recordings"],[])
        with Session(self.engine) as session:
            user=session.get(self.User,"admin@example.test");user.role=self.Role.readonly
            session.add(user);session.commit()
        self.assertEqual(self.client.get("/api/ssh/recordings").status_code,403)
        self.assertEqual(self.client.get("/api/ssh/recordings/"+recorder.id+"/events").status_code,403)
        self.assertEqual(self.client.get("/api/ssh/recordings/"+recorder.id+"/export").status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/ssh/recordings").status_code,401)

    def test_modified_or_reordered_events_fail_integrity_check(self):
        for operation in ("modify","reorder","truncate"):
            with self.subTest(operation=operation):
                recorder=self.record();path=self.module.recording_path(recorder.id)
                lines=path.read_bytes().splitlines(keepends=True)
                if operation=="modify":lines[2]=b"x"+lines[2][1:]
                elif operation=="reorder":lines[1],lines[2]=lines[2],lines[1]
                else:lines.pop()
                path.write_bytes(b"".join(lines))
                self.assertEqual(self.client.get("/api/ssh/recordings/"+recorder.id+"/events").status_code,409)

    def test_export_contains_timed_input_output_resize_and_commands(self):
        recorder=self.record()
        response=self.client.get("/api/ssh/recordings/"+recorder.id+"/export")
        self.assertEqual(response.status_code,200)
        values=[json.loads(line) for line in response.text.splitlines()]
        self.assertEqual(values[0]["version"],2)
        self.assertEqual(values[0]["width"],100)
        self.assertEqual("".join(value[2] for value in values[1:] if value[1]=="o"),"root# €\r\n")
        self.assertIn("i",[value[1] for value in values[1:]])
        self.assertIn("r",[value[1] for value in values[1:]])
        self.assertIn("m",[value[1] for value in values[1:]])

    def test_write_failure_preserves_prefix_and_stops_before_forwarding(self):
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        async def exercise():
            with patch.object(recorder,"_append",side_effect=OSError("disk full")):
                with self.assertRaises(self.module.RecordingError):
                    await recorder.append("i",b"never-forward")
            await recorder.finish("failed","recording_write_failed")
        asyncio.run(exercise())
        row=self.row(recorder.id)
        self.assertEqual(row.status,"failed")
        self.assertEqual([event["kind"] for event in self.module.verified_events(row)],["start"])

    def test_limits_end_session_without_silently_disabling_recording(self):
        self.settings=self.settings.model_copy(update={"ssh_recording_max_bytes":1024})
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        async def exercise():
            with self.assertRaises(self.module.RecordingLimit):
                await recorder.append("i",b"x"*2048)
            await recorder.finish("limit_reached","recording_limit")
        asyncio.run(exercise())
        self.assertEqual(self.row(recorder.id).status,"limit_reached")

    def test_restart_recovers_authenticated_prefix_without_modifying_log(self):
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        asyncio.run(recorder.append("o",b"last output"))
        recorder.stream.close()
        path=self.module.recording_path(recorder.id)
        with path.open("ab") as stream:stream.write(b"incomplete trailing event")
        original=path.read_bytes()
        self.module.recover_recordings()
        row=self.row(recorder.id)
        self.assertEqual(row.status,"interrupted")
        self.assertEqual(path.read_bytes(),original)
        self.assertEqual([event["kind"] for event in self.module.verified_events(row)],["start","o"])

    def test_cancellation_waits_for_durable_write_before_closing_file(self):
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        original=recorder._append
        def delayed(*args):
            time.sleep(0.05)
            return original(*args)
        async def exercise():
            with patch.object(recorder,"_append",side_effect=delayed):
                writing=asyncio.create_task(recorder.append("i",b"typed"))
                await asyncio.sleep(0.01);writing.cancel()
                with self.assertRaises(asyncio.CancelledError):await writing
            await recorder.finish()
        asyncio.run(exercise())
        self.assertEqual([event["kind"] for event in self.module.verified_events(self.row(recorder.id))],["start","i","end"])

    def test_wrong_decryption_key_and_active_recording_fail_cleanly(self):
        recorder=self.module.Recorder("QBX-one","admin@example.test","10.147.17.44")
        self.assertEqual(self.client.get("/api/ssh/recordings/"+recorder.id+"/events").status_code,409)
        asyncio.run(recorder.finish())
        self.settings=self.settings.model_copy(update={"secret_key":"another-secret-value-at-least-32-characters"})
        self.assertEqual(self.client.get("/api/ssh/recordings/"+recorder.id+"/events").status_code,409)

    def test_recording_path_cannot_escape_storage_directory(self):
        with self.assertRaises(self.module.RecordingError):self.module.recording_path("../../secret")


class RelayFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_unrecorded_input_is_not_sent_to_ssh(self):
        from qcentral import terminal
        from qcentral.audit_shell import CommandMarkers
        from qcentral.ssh_recordings import RecordingError
        async def pending(*args):await asyncio.Future()
        websocket=Mock()
        websocket.receive_text=AsyncMock(side_effect=['{"type":"input","data":"danger"}'])
        process=Mock()
        process.stdout.read=pending
        process.stdin.drain=AsyncMock()
        recorder=Mock()
        recorder.append=AsyncMock(side_effect=RecordingError("failed"))
        with self.assertRaises(RecordingError):
            await terminal.relay(websocket,process,lambda:None,recorder,CommandMarkers("a"*24))
        process.stdin.write.assert_not_called()
