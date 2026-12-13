"""Factory tickets, hardware serials, NEW labels and authenticated assignment."""
import json
import os
import shlex
import time
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel,Session,create_engine,select


class ProductionTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY","qcentral-production-test-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL","sqlite://")
        from qcentral import production as api,device_metadata
        from qcentral.models import Device,ProductionRun,User,UserRole,AuditLog
        from qcentral.security import create_admin_session,get_settings
        self.api,self.Device,self.Run,self.User,self.Role,self.Audit=api,Device,ProductionRun,User,UserRole,AuditLog
        self.engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        self.settings=get_settings().model_copy(update={"external_url":"https://central.example.test"})
        settings_patch=patch.object(api,"get_settings",lambda:self.settings)
        settings_patch.start();self.addCleanup(settings_patch.stop)
        from qcentral.locations import seed_customers, site_key
        from qcentral.models import Customer, Site
        with Session(self.engine) as session:
            seed_customers(session)
            session.add(Customer(name="Customer A",name_key="customer a"))
            session.add(Site(id="gent",customer="Customer A",name="Gent",
                registry_key=site_key("Customer A","Gent"),address="Teststraat 1, Gent, België",
                latitude=51.05,longitude=3.72))
            session.add(User(username="admin",credential_hash="unused",role=UserRole.admin))
            session.commit()
        app=FastAPI();app.include_router(api.router);app.include_router(device_metadata.router)
        def db():
            with Session(self.engine) as session:yield session
        app.dependency_overrides[api.get_session]=db
        self.client=TestClient(app,base_url="https://central.example.test")
        self.addCleanup(self.client.close)
        self.client.cookies.set("qcentral_session",create_admin_session("admin",provider=get_settings().auth_mode))
        self.serial="QBX-001122334455"

    def start(self):
        response=self.client.post("/api/production/runs")
        self.assertEqual(response.status_code,200)
        value=response.json()
        ticket=shlex.split(value["command"].split("--production-token ",1)[1])[0]
        return value,ticket

    def register(self,ticket,serial=None):
        return self.client.post("/api/production/enroll",json={"ticket":ticket,"serial":serial or self.serial})

    def test_auto_serial_new_defaults_and_retry_reuses_same_claim(self):
        run,ticket=self.start()
        self.assertNotIn("--serial",run["command"])
        first=self.register(ticket)
        self.assertEqual(first.status_code,200)
        self.assertEqual(first.headers["cache-control"],"no-store")
        self.assertEqual(self.register(ticket).json(),first.json())
        self.assertEqual(self.register(ticket,"QBX-001122334466").status_code,409)
        with Session(self.engine) as session:
            device=session.get(self.Device,self.serial)
            self.assertEqual((device.name,device.customer,device.site),(self.serial,"NEW",None))
            row=session.get(self.Run,run["id"])
            self.assertNotIn(ticket,row.ticket_digest)
            self.assertNotIn(first.json()["claim_token"],row.claim_ciphertext)
        public=self.client.get("/api/production/runs/"+run["id"])
        self.assertEqual(public.json()["serial"],self.serial)
        self.assertNotIn(ticket,public.text)
        self.assertNotIn(first.json()["claim_token"],public.text)
        self.assertNotIn("command",public.json())

    def test_existing_serial_and_invalid_mac_never_overwrite_device(self):
        _,ticket=self.start();self.register(ticket)
        _,other=self.start()
        self.assertEqual(self.register(other).status_code,409)
        for serial in ("custom-name","QBX-000000000000","QBX-011122334455","QBX-00112233445a"):
            self.assertEqual(self.register(other,serial).status_code,422)

    def test_expired_unknown_or_revoked_ticket_cannot_register(self):
        run,ticket=self.start()
        self.assertEqual(self.register("invalid").status_code,401)
        with Session(self.engine) as session:
            row=session.get(self.Run,run["id"]);row.expires_at=time.time()-1
            session.add(row);session.commit()
        self.assertEqual(self.register(ticket).status_code,401)
        self.assertEqual(self.client.get("/api/production/runs/"+run["id"]).json()["status"],"expired")
        _,fresh=self.start()
        with Session(self.engine) as session:
            user=session.get(self.User,"admin");user.is_active=False
            session.add(user);session.commit()
        self.assertEqual(self.register(fresh).status_code,403)

    def test_completion_requires_enrolled_agent_and_never_exposes_secrets_in_label(self):
        run,ticket=self.start();data=self.register(ticket).json()
        body={"ticket":ticket,"serial":self.serial,"run_id":run["id"]}
        self.assertEqual(self.client.post("/api/production/complete",json=body).status_code,409)
        with Session(self.engine) as session:
            device=session.get(self.Device,self.serial);device.agent_token_hash="agent-hash"
            session.add(device);session.commit()
        response=self.client.post("/api/production/complete",json=body)
        self.assertEqual(response.json()["status"],"ready")
        self.assertEqual(self.client.post("/api/production/complete",json=body).status_code,200)
        label=self.client.get("/api/production/devices/"+self.serial+"/label").json()
        self.assertEqual(label["assignment_url"],"https://central.example.test/assign?device="+self.serial)
        with patch.object(self.api.qrcode,"make",wraps=self.api.qrcode.make) as make:
            svg=self.client.get(label["qr_url"])
            self.assertEqual(make.call_args.args[0],label["assignment_url"])
        self.assertEqual(svg.status_code,200)
        self.assertTrue(ElementTree.fromstring(svg.content).tag.endswith("svg"))
        self.assertNotIn(ticket,svg.text)
        self.assertNotIn(data["claim_token"],json.dumps(label))
        with Session(self.engine) as session:
            logs=session.exec(select(self.Audit)).all()
            self.assertEqual(sum(log.event=="production_completed" for log in logs),1)
            self.assertTrue(all(ticket not in (log.detail or "") and data["claim_token"] not in (log.detail or "") for log in logs))

    def test_qr_assignment_is_authenticated_validated_and_protects_concurrent_changes(self):
        _,ticket=self.start();self.register(ticket)
        path="/api/production/devices/"+self.serial+"/assign"
        with Session(self.engine) as session:
            device=session.get(self.Device,self.serial);device.agent_token_hash="agent-hash"
            session.add(device)
            self.api.observe_heartbeat(session,self.serial)
            session.commit()
        body={"customer":"Customer A","site":"Gent","expected_customer":"NEW","expected_site":None}
        self.assertEqual(self.client.post(path,json={**body,"customer":"NEW"}).status_code,422)
        self.assertEqual(self.client.post(path,json=body).status_code,200)
        self.assertEqual(self.client.post(path,json={**body,"customer":"Customer B"}).status_code,409)
        with Session(self.engine) as session:
            device=session.get(self.Device,self.serial)
            self.assertEqual((device.customer,device.site),("Customer A","Gent"))
            log=session.exec(select(self.Audit).where(self.Audit.event=="device_assigned")).one()
            self.assertEqual(log.actor,"admin")
        self.client.cookies.clear()
        self.assertEqual(self.client.post(path,json=body).status_code,401)
        self.assertEqual(self.client.get("/api/production/devices/"+self.serial+"/label").status_code,401)

    def test_non_admin_cannot_produce_print_or_assign(self):
        _,ticket=self.start();self.register(ticket)
        with Session(self.engine) as session:
            user=session.get(self.User,"admin");user.role=self.Role.readonly
            session.add(user);session.commit()
        self.assertEqual(self.client.post("/api/production/runs").status_code,403)
        self.assertEqual(self.client.get("/api/production/runs").status_code,403)
        self.assertEqual(self.client.get("/api/production/devices/"+self.serial+"/label").status_code,403)

    def test_heartbeat_recovers_completion_after_wrapper_reboot_without_last_ack(self):
        from qcentral.models import DeviceLoxBerryProvisioning
        run,ticket=self.start();self.register(ticket)
        with Session(self.engine) as session:
            device=session.get(self.Device,self.serial);device.agent_token_hash="agent-hash"
            session.add(device)
            session.add(DeviceLoxBerryProvisioning(serial=self.serial,revision="revision",ciphertext="encrypted",status="pending"))
            session.commit()
            self.api.observe_heartbeat(session,self.serial)
            session.commit()
        self.assertEqual(self.client.get("/api/production/runs/"+run["id"]).json()["status"],"password_pending")
        with Session(self.engine) as session:
            plan=session.get(DeviceLoxBerryProvisioning,self.serial);plan.status="applied"
            session.add(plan)
            row=session.get(self.Run,run["id"]);row.expires_at=time.time()-1
            session.add(row);session.commit()
        self.assertEqual(self.client.get("/api/production/runs/"+run["id"]).json()["status"],"ready")

    def test_sticker_and_assignment_require_completed_factory_installation(self):
        _,ticket=self.start();self.register(ticket)
        prefix="/api/production/devices/"+self.serial
        self.assertEqual(self.client.get(prefix+"/label").status_code,409)
        self.assertEqual(self.client.post(prefix+"/assign",json={
            "customer":"Customer","site":"Site","expected_customer":"NEW","expected_site":"NEW"}).status_code,409)
