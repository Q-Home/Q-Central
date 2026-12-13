import asyncio
import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine
from starlette.websockets import WebSocketDisconnect


class LoxBerryTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY", "loxberry-test-secret-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL", "sqlite://")
        from qcentral import loxberry
        from qcentral.models import User, UserRole, Device, BrowserTicket
        from qcentral.security import create_admin_session, get_settings
        self.module, self.User, self.Role, self.Device, self.Ticket = loxberry, User, UserRole, Device, BrowserTicket
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread":False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        settings = get_settings().model_copy(update={"external_url":"https://central.example.test"})
        for name, value in (("engine",self.engine),("get_settings",lambda:settings)):
            patcher = patch.object(loxberry,name,value)
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(loxberry.router)
        def db():
            with Session(self.engine) as session:
                yield session
        app.dependency_overrides[loxberry.get_session] = db
        self.client = TestClient(app,base_url="https://central.example.test")
        self.addCleanup(self.client.close)
        self.token = create_admin_session("admin",provider=get_settings().auth_mode)
        self.client.cookies.set("qcentral_session",self.token)
        with Session(self.engine) as session:
            session.add(User(username="admin",credential_hash="unused",role=UserRole.admin))
            for serial, address in (("QBX-one","10.147.17.44"),("QBX-two","10.147.17.45")):
                session.add(Device(serial=serial,claim_token_hash="unused",authorized=True,
                    ip_address=address,status="online",last_seen=datetime.now(timezone.utc)))
            session.commit()

    def test_selected_device_is_resolved_without_ssh_agent_requirement(self):
        one = self.client.get("/api/devices/QBX-one/loxberry")
        two = self.client.get("/api/devices/QBX-two/loxberry")
        self.assertEqual(one.status_code,200)
        self.assertEqual(one.json()["url"],"https://10.147.17.44/")
        self.assertEqual(two.json()["url"],"https://10.147.17.45/")
        self.assertEqual(self.client.get("/devices/QBX-one/loxberry").status_code,200)

    def test_authentication_and_active_admin_role_are_required(self):
        for role in (self.Role.readonly,self.Role.installer,self.Role.support):
            with Session(self.engine) as session:
                user = session.get(self.User,"admin")
                user.role = role
                session.add(user)
                session.commit()
            self.assertEqual(self.client.get("/api/devices/QBX-one/loxberry").status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/devices/QBX-one/loxberry").status_code,401)

    def test_offline_disabled_unapproved_and_invalid_ip_are_rejected(self):
        changes = [("last_seen",datetime.now(timezone.utc)-timedelta(hours=1),409),
            ("status","disabled",403),("authorized",False,403),
            ("ip_address","127.0.0.1",409),("ip_address","169.254.169.254",409),
            ("ip_address","https://unrelated.example",409)]
        for field,value,status in changes:
            with self.subTest(field=field,value=value):
                with Session(self.engine) as session:
                    device = session.get(self.Device,"QBX-one")
                    old = getattr(device,field)
                    setattr(device,field,value)
                    session.add(device)
                    session.commit()
                self.assertEqual(self.client.get("/api/devices/QBX-one/loxberry").status_code,status)
                with Session(self.engine) as session:
                    device = session.get(self.Device,"QBX-one")
                    setattr(device,field,old)
                    session.add(device)
                    session.commit()

    def test_ticket_is_random_hashed_and_single_use(self):
        token = self.module.issue_ticket("QBX-one","admin","10.147.17.44")
        self.assertNotEqual(token,self.module.issue_ticket("QBX-one","admin","10.147.17.44"))
        self.client.cookies.clear()
        response = self.client.post("/internal/loxberry/resolve",json={"token":token})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{"serial":"QBX-one","url":"https://10.147.17.44/"})
        self.assertEqual(self.client.post("/internal/loxberry/resolve",json={"token":token}).status_code,401)
        self.assertEqual(self.client.post("/internal/loxberry/resolve",json={"token":"x"*43}).status_code,401)

    def test_ticket_rechecks_expiry_actor_and_target(self):
        for change in ("expired","role","address"):
            token = self.module.issue_ticket("QBX-one","admin","10.147.17.44")
            with Session(self.engine) as session:
                if change == "expired":
                    import hashlib
                    ticket = session.get(self.Ticket,hashlib.sha256(token.encode()).hexdigest())
                    ticket.expires_at = time.time()-1
                    session.add(ticket)
                elif change == "role":
                    user = session.get(self.User,"admin")
                    user.is_active = False
                    session.add(user)
                else:
                    device = session.get(self.Device,"QBX-one")
                    device.ip_address = "10.147.17.99"
                    session.add(device)
                session.commit()
            response = self.client.post("/internal/loxberry/resolve",json={"token":token})
            self.assertIn(response.status_code,(401,403))
            with Session(self.engine) as session:
                user = session.get(self.User,"admin")
                user.is_active = True
                device = session.get(self.Device,"QBX-one")
                device.ip_address = "10.147.17.44"
                session.add(user)
                session.add(device)
                session.commit()

    def test_cross_origin_websocket_never_connects_to_worker(self):
        with patch.object(self.module.websockets,"connect") as connect:
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/api/devices/QBX-one/loxberry/ws",
                        headers={"origin":"https://unrelated.example"}):
                    pass
            connect.assert_not_called()

    def test_browser_inputs_cannot_select_an_arbitrary_host_or_execute_code(self):
        for kind in ("url","navigate","evaluate","shell","connect"):
            with self.assertRaises(ValueError):
                self.module.validate_input(json.dumps({"type":kind,"url":"https://unrelated.example"}))
        with self.assertRaises(ValueError):
            self.module.validate_input("[]")
        self.assertEqual(self.module.validate_input('{"type":"home"}'),{"type":"home"})

    def test_browser_websocket_forwards_inputs_and_rechecks_account(self):
        class Worker:
            def __init__(self):
                self.messages = None
            async def __aenter__(self):
                self.messages = asyncio.Queue()
                await self.messages.put('{"type":"ready"}')
                return self
            async def __aexit__(self,*args):
                pass
            def __aiter__(self):
                return self
            async def __anext__(self):
                return await self.messages.get()
            async def send(self,value):
                await self.messages.put(json.dumps({"type":"received","value":json.loads(value)}))
        worker = Worker()
        with patch.object(self.module.websockets,"connect",return_value=worker) as connect, \
             patch.object(self.module,"ACCESS_INTERVAL",0.05):
            with self.client.websocket_connect("/api/devices/QBX-one/loxberry/ws",
                    headers={"origin":"https://central.example.test"}) as ws:
                self.assertEqual(ws.receive_json()["type"],"ready")
                ws.send_json({"type":"text","data":"test"})
                self.assertEqual(ws.receive_json()["value"]["data"],"test")
                header = connect.call_args.kwargs["additional_headers"]["Authorization"]
                self.assertTrue(header.startswith("Bearer "))
                self.assertNotIn(self.token,header)
                self.assertNotIn("Cookie",connect.call_args.kwargs["additional_headers"])
                with Session(self.engine) as session:
                    user = session.get(self.User,"admin")
                    user.is_active = False
                    session.add(user)
                    session.commit()
                self.assertEqual(ws.receive_json()["type"],"error")
                with self.assertRaises(WebSocketDisconnect):
                    ws.receive_json()
