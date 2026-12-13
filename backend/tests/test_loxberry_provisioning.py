"""Exercise encrypted new-install hand-off, retries and activation boundaries."""
import json
import os
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel,Session,create_engine,select


class PasswordProvisioningTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY","qcentral-provision-test-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL","sqlite://")
        from qcentral import loxberry_provisioning as api,loxberry_secrets as secrets
        from qcentral.models import Device,DeviceBrowserSecret,DeviceLoxBerryProvisioning,AuditLog,User,UserRole
        from qcentral.security import hash_secret,get_settings
        self.api,self.secrets=api,secrets
        self.Device,self.Secret,self.Plan,self.Audit=Device,DeviceBrowserSecret,DeviceLoxBerryProvisioning,AuditLog
        self.engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.settings=get_settings().model_copy()
        setting_patch=patch.object(secrets,"get_settings",lambda:self.settings)
        setting_patch.start();self.addCleanup(setting_patch.stop)
        with Session(self.engine) as session:
            session.add(User(username="admin",credential_hash="unused",role=UserRole.admin))
            for serial,token in (("QBX-one",None),("QBX-two",None),("QBX-old","existing-token")):
                session.add(Device(serial=serial,claim_token_hash=hash_secret("claim-"+serial),
                    agent_token_hash=hash_secret(token) if token else None,authorized=True,status="online"))
            session.commit()
        app=FastAPI();app.include_router(api.router)
        def db():
            with Session(self.engine) as session:yield session
        app.dependency_overrides[api.get_session]=db
        self.client=TestClient(app)
        self.addCleanup(self.client.close)

    def prepare(self,serial="QBX-one",claim=None):
        return self.client.post("/api/provision/loxberry/prepare",
            json={"serial":serial,"claim_token":claim or "claim-"+serial})

    def enroll(self,serial="QBX-one"):
        from qcentral.security import hash_secret
        with Session(self.engine) as session:
            device=session.get(self.Device,serial)
            device.agent_token_hash=hash_secret("agent-"+serial)
            session.add(device);session.commit()

    def desired(self,serial="QBX-one",token=None):
        return self.client.post("/api/agent/loxberry/provision",headers={"X-Agent-Token":token or "agent-"+serial},
            json={"serial":serial})

    def complete(self,revision,serial="QBX-one"):
        return self.client.post("/api/agent/loxberry/provision/complete",headers={"X-Agent-Token":"agent-"+serial},
            json={"serial":serial,"revision":revision})

    def test_password_is_unique_encrypted_and_stable_across_retries(self):
        passwords=[]
        for serial in ("QBX-one","QBX-two"):
            initial=self.prepare(serial)
            self.assertEqual(initial.status_code,200)
            self.assertNotIn("password",initial.text)
            self.assertEqual(initial.headers["cache-control"],"no-store")
            self.enroll(serial)
            first=self.desired(serial).json()
            self.assertEqual(first["credentials"]["username"],"loxberry")
            self.assertRegex(first["credentials"]["password"],r"^[A-Za-z0-9_-]{43}$")
            self.assertEqual(self.desired(serial).json(),first)
            self.assertEqual(self.prepare(serial).json()["revision"],first["revision"])
            passwords.append(first["credentials"]["password"])
            with Session(self.engine) as session:
                plan=session.get(self.Plan,serial)
                self.assertNotIn(passwords[-1],plan.ciphertext)
                self.assertIsNone(session.get(self.Secret,serial))
        self.assertNotEqual(*passwords)

    def test_activation_only_after_ack_and_ack_retry_preserves_later_manual_secret(self):
        self.prepare();self.enroll()
        desired=self.desired().json()
        with Session(self.engine) as session:
            with self.assertRaises(Exception) as caught:self.api.require_ready(session,"QBX-one")
            self.assertEqual(caught.exception.status_code,409)
        self.assertEqual(self.complete("x"*32).status_code,409)
        response=self.complete(desired["revision"])
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["status"],"applied")
        self.assertNotIn("credentials",self.desired().json())
        with Session(self.engine) as session:
            self.api.require_ready(session,"QBX-one")
            self.assertEqual(self.secrets.credentials(session,"QBX-one"),desired["credentials"])
            plan=session.get(self.Plan,"QBX-one")
            self.assertIsNone(plan.ciphertext)
            self.secrets.save(session,"QBX-one","admin",self.secrets.BrowserCredentials(username="custom",password="changed"))
        self.assertEqual(self.complete(desired["revision"]).status_code,200)
        with Session(self.engine) as session:
            self.assertEqual(self.secrets.credentials(session,"QBX-one")["password"],"changed")
            logs=session.exec(select(self.Audit)).all()
            self.assertEqual(sum(log.event=="loxberry_password_provisioned" for log in logs),1)
            self.assertTrue(all(desired["credentials"]["password"] not in (log.detail or "") for log in logs))

    def test_existing_enrollment_or_manual_secret_is_preserved(self):
        self.assertEqual(self.prepare("QBX-old").json()["status"],"skipped")
        self.assertEqual(self.desired("QBX-old",token="existing-token").json()["status"],"skipped")
        with Session(self.engine) as session:
            self.secrets.save(session,"QBX-two","admin",self.secrets.BrowserCredentials(username="owner",password="existing"))
        self.assertEqual(self.prepare("QBX-two").json()["status"],"skipped")
        with Session(self.engine) as session:
            self.assertEqual(self.secrets.credentials(session,"QBX-two")["password"],"existing")

    def test_claim_and_agent_are_device_bound_and_disabled_devices_rejected(self):
        self.assertEqual(self.prepare(claim="wrong").status_code,401)
        self.assertEqual(self.prepare("missing").status_code,401)
        self.prepare();self.enroll()
        self.assertEqual(self.desired(token="other-agent").status_code,401)
        self.assertEqual(self.desired("QBX-two",token="agent-QBX-one").status_code,401)
        with Session(self.engine) as session:
            device=session.get(self.Device,"QBX-one");device.status="disabled"
            session.add(device);session.commit()
        self.assertEqual(self.prepare().status_code,403)
        self.assertEqual(self.desired().status_code,403)

    def test_pending_plan_blocks_manual_secret_edits_and_bad_key_cannot_activate(self):
        self.prepare();self.enroll();revision=self.desired().json()["revision"]
        with Session(self.engine) as session:
            with self.assertRaises(Exception) as caught:
                self.secrets.save(session,"QBX-one","admin",self.secrets.BrowserCredentials(username="other",password="wrong"))
            self.assertEqual(caught.exception.status_code,409)
        self.settings=self.settings.model_copy(update={"secret_key":"another-key-at-least-32-characters-long"})
        self.assertEqual(self.desired().status_code,409)
        self.assertEqual(self.complete(revision).status_code,409)
        with Session(self.engine) as session:self.assertIsNone(session.get(self.Secret,"QBX-one"))

    def test_real_api_and_installer_resume_after_lost_completion_response(self):
        from qcentral import loxberry_device_setup as setup
        import requests
        cfg={"central_url":"https://central.test","serial":"QBX-one","claim_token":"claim-QBX-one"}
        with patch.object(setup,"is_loxberry",return_value=True):
            self.assertEqual(setup.prepare(self.client,cfg),"pending")
        self.enroll()
        original=setup.post
        applied=[]
        def lost_reply(client,cfg,path,body,token=None):
            result=original(client,cfg,path,body,token)
            if path.endswith("/complete"):raise requests.Timeout("reply lost")
            return result
        with patch.object(setup,"install_password",side_effect=lambda value:applied.append(value)),patch.object(setup,"post",side_effect=lost_reply):
            with self.assertRaises(requests.Timeout):setup.apply(self.client,cfg,"agent-QBX-one")
        with patch.object(setup,"install_password") as install:
            self.assertEqual(setup.apply(self.client,cfg,"agent-QBX-one"),"applied")
            install.assert_not_called()
        with Session(self.engine) as session:
            self.assertEqual(self.secrets.credentials(session,"QBX-one"),applied[0])
