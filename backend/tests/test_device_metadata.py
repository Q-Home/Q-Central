"""Verify label persistence, field isolation, authorization and audit attribution."""
import json
import os
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel,Session,create_engine,select


class DeviceMetadataTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY","qcentral-device-edit-test-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL","sqlite://")
        from qcentral import device_metadata as api
        from qcentral.models import Device,User,UserRole,AuditLog
        from qcentral.security import create_admin_session,get_settings
        self.api,self.Device,self.User,self.Role,self.Audit=api,Device,User,UserRole,AuditLog
        self.engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        from qcentral.locations import seed_customers, site_key
        from qcentral.models import Customer, Site
        with Session(self.engine) as session:
            seed_customers(session)
            session.add(Customer(name="Customer A",name_key="customer a"))
            for name in ("Old site","New site","Allowed","Planning"):
                session.add(Site(id=name,customer="Customer A",name=name,
                    registry_key=site_key("Customer A",name),address="Teststraat 1, Gent, België",
                    latitude=51.05,longitude=3.72))
            session.add(Site(id="gent",customer="Q-Home",name="Gent",
                registry_key=site_key("Q-Home","Gent"),address="Teststraat 2, Gent, België",
                latitude=51.05,longitude=3.72))
            session.add(User(username="admin@example.test",credential_hash="unused",role=UserRole.admin))
            session.add(Device(serial="QBX-one",claim_token_hash="claim-hash",agent_token_hash="agent-hash",
                name="Old name",customer="Customer A",site="Old site",ip_address="10.147.17.44",
                status="offline",authorized=True,firmware="10.0.14"))
            session.commit()
        app=FastAPI();app.include_router(api.router)
        def db():
            with Session(self.engine) as session:yield session
        app.dependency_overrides[api.get_session]=db
        self.client=TestClient(app,base_url="https://central.example.test")
        self.addCleanup(self.client.close)
        self.client.cookies.set("qcentral_session",create_admin_session("admin@example.test",provider=get_settings().auth_mode))

    def patch(self,value,path="/api/devices/QBX-one"):
        return self.client.patch(path,json=value)

    def test_edit_offline_device_persists_labels_and_attributes_audit(self):
        response=self.patch({"name":"  Magazijn België  ","customer":"Q-Home","site":"Gent"})
        self.assertEqual(response.status_code,200)
        value=response.json()
        self.assertEqual(value["name"],"Magazijn België")
        self.assertEqual(set(value),{"serial","name","customer","site","updated_at"})
        with Session(self.engine) as session:
            device=session.get(self.Device,"QBX-one")
            self.assertEqual((device.name,device.customer,device.site),("Magazijn België","Q-Home","Gent"))
            self.assertEqual((device.firmware,device.status,device.agent_token_hash,device.ip_address),
                ("10.0.14","offline","agent-hash","10.147.17.44"))
            log=session.exec(select(self.Audit)).one()
            self.assertEqual((log.event,log.actor,log.serial),("device_metadata_updated","admin@example.test","QBX-one"))
            self.assertEqual(json.loads(log.detail)["changes"]["site"],{"before":"Old site","after":"Gent"})

    def test_partial_updates_preserve_other_labels_and_explicit_empty_clears(self):
        self.assertEqual(self.patch({"site":"New site"}).status_code,200)
        self.assertEqual(self.patch({"customer":None}).status_code,422)
        response=self.patch({"name":"  "})
        self.assertEqual(response.json()["site"],"New site")
        self.assertIsNone(response.json()["name"])
        self.assertEqual(response.json()["customer"],"Customer A")
        with Session(self.engine) as session:
            self.assertEqual(session.get(self.Device,"QBX-one").site,"New site")

    def test_noop_does_not_change_timestamp_or_create_audit_event(self):
        with Session(self.engine) as session:
            before=session.get(self.Device,"QBX-one").updated_at
        self.assertEqual(self.patch({"name":" Old name "}).status_code,200)
        self.assertEqual(self.patch({}).status_code,200)
        with Session(self.engine) as session:
            self.assertEqual(session.get(self.Device,"QBX-one").updated_at,before)
            self.assertEqual(session.exec(select(self.Audit)).all(),[])

    def test_only_active_editors_can_save(self):
        for role in (self.Role.readonly,self.Role.support):
            with Session(self.engine) as session:
                user=session.get(self.User,"admin@example.test");user.role=role
                session.add(user);session.commit()
            self.assertEqual(self.patch({"name":"Forbidden"}).status_code,403)
        with Session(self.engine) as session:
            user=session.get(self.User,"admin@example.test");user.role=self.Role.superadmin
            session.add(user);session.commit()
        self.assertEqual(self.patch({"site":"Allowed"}).status_code,200)
        with Session(self.engine) as session:
            user=session.get(self.User,"admin@example.test");user.role=self.Role.installer
            session.add(user);session.commit()
        self.assertEqual(self.patch({"site":"Planning"}).status_code,200)
        with Session(self.engine) as session:
            user=session.get(self.User,"admin@example.test");user.is_active=False
            session.add(user);session.commit()
        self.assertEqual(self.patch({"site":"Forbidden"}).status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.patch({"name":"Forbidden"}).status_code,401)
        self.assertEqual(self.client.patch("/api/devices/QBX-one",headers={"X-Agent-Token":"agent-hash"},
            json={"name":"Forbidden"}).status_code,401)

    def test_unknown_device_validation_and_immutable_agent_fields(self):
        self.assertEqual(self.patch({"name":"New"},"/api/devices/missing").status_code,404)
        for value in ({"site":"a"*256},{"name":True},{"customer":{}},{"name":"embedded\nnewline"},
                      {"serial":"other"},{"authorized":False},{"agent_token_hash":"bad"},{"model":"bad"}):
            with self.subTest(value=value):
                self.assertEqual(self.patch(value).status_code,422)
        with Session(self.engine) as session:
            self.assertEqual(session.get(self.Device,"QBX-one").name,"Old name")
            self.assertEqual(session.exec(select(self.Audit)).all(),[])

    def test_stripped_api_alias_and_pending_devices_can_be_edited(self):
        with Session(self.engine) as session:
            device=session.get(self.Device,"QBX-one");device.status="pending";device.authorized=False
            session.add(device);session.commit()
        self.assertEqual(self.patch({"site":"Planning"},"/devices/QBX-one").status_code,200)
