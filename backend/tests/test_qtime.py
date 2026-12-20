import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlalchemy.pool import StaticPool


class RelayTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY", "test-qtime-key-for-isolated-backend-tests")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL", "sqlite://")
        from qcentral import qtime as q
        from qcentral.schemas import HeartbeatRequest
        self.q = q
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.serial = "QBX-2c:cf:67:d4:52:e70"
        self.cfg = SimpleNamespace(zerotier_network_id="1234567890abcdef", qtime_cidr="10.121.0.0/16",
                                   qtime_directory=self.root.name, qtime_sso_secret="x"*40)
        box = q.Device(serial=self.serial, authorized=True, status=q.DeviceStatus.online, claim_token_hash="unused")
        self.body = HeartbeatRequest(serial=self.serial, metrics={"zerotier": {"node_id": "1234567890",
            "networks": [{"id": self.cfg.zerotier_network_id, "status": "OK",
                          "assigned_addresses": ["10.121.15.193/16", "fd00::1/64"]}]}})
        q.record_overlay(box, self.body, self.cfg.zerotier_network_id)
        self.db.add(box)
        self.db.add(q.AuditLog(serial=self.serial, event="heartbeat", actor="agent",
                               detail=json.dumps({"metrics": self.body.metrics})))
        self.db.commit()
        self.box = box
        folder = Path(self.root.name) / self.serial.lower().replace(":", "-")
        folder.mkdir()
        (folder / "access.json").write_text(json.dumps({"serial": self.serial, "building": 19,
            "node": "1234567890", "usage": "u"*40, "sso": "s"*40}))
        app = FastAPI()
        app.include_router(q.router, prefix="/api")
        app.include_router(q.router)
        app.dependency_overrides[q.get_session] = lambda: self.db
        app.dependency_overrides[q.require_portal_token] = lambda: "portal"
        self.client = TestClient(app)
        self.path = "/api/portal/qtime/" + self.serial.upper() + "/"
        self.headers = {"X-QTime-Building": "19"}
        self.settings = patch.object(q, "get_settings", return_value=self.cfg)
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.tls = patch.object(q.ssl.SSLContext, "load_verify_locations")
        self.tls.start()
        self.addCleanup(self.tls.stop)

    def test_check_and_web_use_overlay_not_lan(self):
        with patch.object(self.q, "upstream", return_value=Response('{"status":"healthy"}')) as call:
            result = self.client.post(self.path + "check", headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["serial"], self.serial)
            self.assertEqual(call.call_args.args[0], "https://10.121.15.193:8443/api/v1/health")
            headers = dict(self.headers, **{"X-QTime-Method":"GET","X-QTime-Path":"/api/v1/hr/export?day=1",
                "X-QTime-Node":"1234567890", "X-QTime-Bearer":"jwt", "X-Portal-Token":"private"})
            result = self.client.post(self.path[4:] + "web", headers=headers)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(call.call_args.args[3]["authorization"], "Bearer jwt")
            self.assertNotIn("x-portal-token", call.call_args.args[3])

    def test_binding_stale_and_sso_gates(self):
        with patch.object(self.q, "upstream") as call:
            self.assertEqual(self.client.post(self.path+"check",headers={"X-QTime-Building":"18"}).status_code,403)
            self.assertEqual(self.client.post(self.path+"admin",headers=self.headers).status_code,403)
            self.box.status = self.q.DeviceStatus.disabled
            self.db.commit()
            self.assertNotEqual(self.client.post(self.path+"check",headers=self.headers).status_code,200)
            call.assert_not_called()

    def test_reject_ambiguous_or_untrusted_metadata(self):
        self.body.metrics["zerotier"]["networks"][0]["assigned_addresses"].append("10.121.15.194/16")
        self.q.record_overlay(self.box,self.body,self.cfg.zerotier_network_id)
        self.assertNotIn("_qtime_overlay", self.body.metrics)
        self.body.metrics["zerotier"]["node_id"] = "bbbbbbbbbb"
        self.q.record_overlay(self.box,self.body,self.cfg.zerotier_network_id)
        self.assertEqual(self.box.zerotier_node_id,"1234567890")

    def test_no_arbitrary_destinations_or_internal_paths(self):
        for path in ["https://outside.test", "//other", "/api/v1/portal/admin", "/a/../b", "/%2fother"]:
            with self.assertRaises(self.q.HTTPException):
                self.q.web_request({"x-qtime-method":"GET","x-qtime-path":path})

    def test_registration_matches_exact_serial_and_never_replaces_existing_binding(self):
        from qcentral import qtime_register
        ca = Path(self.root.name) / "pilot.crt"
        ca.write_text("test public CA")
        with patch.object(qtime_register, "get_settings", return_value=self.cfg), \
             patch.object(qtime_register, "engine", self.db.get_bind()), \
             patch("sys.argv", ["qtime_register","--serial", self.serial.upper(), "--building","19","--ca",str(ca)]), \
             patch("builtins.input", return_value="1234567890"):
            with self.assertRaises(SystemExit):
                qtime_register.main()
            folder = ca.parent / self.serial.lower().replace(":", "-")
            folder.rename(ca.parent / "backup")
            qtime_register.main()
            access = json.loads((folder / "access.json").read_text())
            self.assertEqual(access["serial"], self.serial)
            self.assertEqual(access["building"], 19)
            self.assertNotIn("ip", access)

    def test_usage_and_admin_have_separate_upstream_secrets(self):
        with patch.object(self.q, "upstream", return_value=Response('{}')) as call:
            self.assertEqual(self.client.post(self.path+"usage", headers=self.headers).status_code, 200)
            self.assertEqual(call.call_args.args[3], {"X-QTime-Token": "u"*40})
            result = self.client.post(self.path+"admin", headers={**self.headers, "X-QTime-SSO":"x"*40},
                                      json={"subject":"42", "role":"admin"})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(call.call_args.args[3]["X-QTime-SSO"], "s"*40)
            self.assertEqual(json.loads(call.call_args.args[4]), {"subject":"42", "renew":False})

    def test_expired_heartbeat_blocks_forwarding(self):
        last = self.db.exec(self.q.select(self.q.AuditLog)).one()
        last.created_at -= self.q.timedelta(minutes=12)
        self.db.commit()
        with patch.object(self.q, "upstream") as call:
            result = self.client.post(self.path+"check",headers=self.headers)
            self.assertEqual(result.json()["detail"], "stale")
            call.assert_not_called()
