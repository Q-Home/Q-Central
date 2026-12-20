import os
import re
import subprocess
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine


class RedeployTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY", "qcentral-redeploy-test-key-at-least-32-chars")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL", "sqlite://")
        from qcentral import redeploy as rd
        from qcentral.main import heartbeat
        from qcentral.models import Device, User, UserRole
        self.rd = rd
        self.engine = create_engine("sqlite://", poolclass=StaticPool,
                                    connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.serial = "QBX-2c:cf:67:d4:52:e7"
        with Session(self.engine) as session:
            session.add(User(username="admin", credential_hash="unused"))
            session.add(User(username="reader", credential_hash="unused", role=UserRole.readonly))
            session.add(Device(serial=self.serial, authorized=True, customer="Hinscha",
                               site="Site A", claim_token_hash=rd.hash_secret("first"),
                               agent_token_hash=rd.hash_secret("current")))
            session.commit()

        def db():
            with Session(self.engine) as session:
                yield session

        self.actor = "admin"
        app = FastAPI()
        app.include_router(rd.router, prefix="/api")
        app.include_router(rd.router)
        app.post("/api/agent/heartbeat")(heartbeat)
        app.dependency_overrides[rd.get_session] = db
        app.dependency_overrides[rd.require_admin] = lambda: self.actor
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        releases = patch.object(rd, "_agent_releases", return_value={"latest": {
            "ready": True, "url": "https://example.org/agent.tar.gz",
            "version": "11", "sha256": "a" * 64}})
        releases.start()
        self.addCleanup(releases.stop)

    def issue(self):
        result = self.client.post("/api/devices/redeploy", json={"serial": self.serial})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        command = result.json()["command"]
        subprocess.run(["bash", "-n", "-c", command], check=True)
        return re.search(r"redeploy_[a-zA-Z0-9_-]+", command).group()

    def post(self, ticket, token="current", suffix="", serial=None):
        return self.client.post("/agent/redeploy" + suffix,
                                headers={"X-Agent-Token": token},
                                json={"serial": serial or self.serial, "ticket": ticket})

    def beat(self, token):
        return self.client.post("/api/agent/heartbeat", json={"serial": self.serial},
                                headers={"X-Agent-Token": token})

    def test_confirm_on_heartbeat_only(self):
        ticket = self.issue()
        self.assertEqual(self.post(ticket, serial="other").status_code, 403)
        self.assertEqual(self.post(ticket, "wrong").status_code, 401)
        reply = self.post(ticket)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertIn("WorkingDirectory=/opt/qbox-agent", reply.json()["unit"])
        new = reply.json()["token"]
        self.assertEqual(self.post(ticket).status_code, 403)
        self.assertEqual(self.beat("current").status_code, 200)
        self.assertFalse(self.post(ticket, new, "/check").json()["confirmed"])
        self.assertEqual(self.beat(new).status_code, 200)
        self.assertTrue(self.post(ticket, new, "/check").json()["confirmed"])
        self.assertEqual(self.beat("current").status_code, 401)
        self.assertEqual(self.post(ticket, suffix="/abort").status_code, 409)
        with Session(self.engine) as session:
            d = session.get(self.rd.Device, self.serial)
            self.assertEqual((d.customer, d.site), ("Hinscha", "Site A"))
            self.assertFalse(self.rd.verify_secret("first", d.claim_token_hash))

    def test_abort(self):
        ticket = self.issue()
        new = self.post(ticket).json()["token"]
        self.assertEqual(self.client.post("/devices/redeploy", json={"serial": self.serial}).status_code, 409)
        self.assertEqual(self.post(ticket, suffix="/abort").status_code, 200)
        self.assertEqual(self.beat(new).status_code, 401)
        self.assertEqual(self.beat("current").status_code, 200)

    def test_role_replacement_and_expiry(self):
        first = self.issue()
        other = self.issue()
        self.assertEqual(self.post(first).status_code, 403)
        with Session(self.engine) as session:
            row = session.get(self.rd.RedeployTicket, self.serial)
            row.valid_until = 1
            session.add(row)
            session.commit()
        self.assertEqual(self.post(other).status_code, 403)
        self.actor = "reader"
        self.assertEqual(self.client.post("/devices/redeploy", json={"serial": self.serial}).status_code, 403)
        script = self.client.get("/api/agent/redeploy.py").text
        compile(script, "redeploy.py", "exec")
