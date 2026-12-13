"""Registry, enrollment enforcement, installer access and non-authoritative IP data."""
import json
import os
import time
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel, Session, create_engine, select


class LocationTests(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY", "qcentral-location-tests-secret-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL", "sqlite://")
        from qcentral import locations, device_metadata, device_enrollment
        from qcentral.models import User, UserRole, Device, AuditLog
        from qcentral.security import create_admin_session, get_settings
        self.api, self.User, self.Role, self.Device, self.Audit = locations, User, UserRole, Device, AuditLog
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread":False}, poolclass=StaticPool)
        SQLModel.metadata.create_all(self.engine)
        self.addCleanup(self.engine.dispose)
        with Session(self.engine) as session:
            locations.seed_customers(session)
            session.add(User(username="admin",credential_hash="unused",role=UserRole.admin))
            session.add(Device(serial="box",claim_token_hash="claim",customer="NEW"))
            session.commit()
        app = FastAPI()
        for router in (locations.router, device_metadata.router, device_enrollment.router):
            app.include_router(router)
        def db():
            with Session(self.engine) as session:
                yield session
        app.dependency_overrides[locations.get_session] = db
        self.client = TestClient(app,base_url="https://central.example.test")
        self.addCleanup(self.client.close)
        self.client.cookies.set("qcentral_session",create_admin_session("admin",provider=get_settings().auth_mode))
        self.site = dict(customer="Q-Home", name="Magazijn", address="Teststraat 1, 9000 Gent, België",
                         latitude=51.05, longitude=3.72)

    def test_defaults_are_idempotent_and_new_has_no_fake_site(self):
        with Session(self.engine) as session:
            self.api.seed_customers(session)
        data = self.client.get("/api/locations").json()
        self.assertEqual({row["name"] for row in data["customers"]},{"NEW","Q-Home"})
        self.assertEqual(data["sites"],[])
        self.assertEqual(self.client.post("/api/sites",json={**self.site,"customer":"NEW"}).status_code,422)

    def test_registry_crud_duplicate_names_rename_and_reference_guards(self):
        self.assertEqual(self.client.post("/api/customers",json={"name":"  Acme  "}).status_code,200)
        self.assertEqual(self.client.post("/api/customers",json={"name":"acme"}).status_code,409)
        row = self.client.post("/api/sites",json={**self.site,"customer":"Acme"}).json()
        self.assertEqual(self.client.post("/api/sites",json={**self.site,"customer":"Acme","name":"magazijn"}).status_code,409)
        self.assertEqual(self.client.patch("/api/devices/box",json={"customer":"Acme","site":"Magazijn"}).status_code,200)
        self.assertEqual(self.client.delete("/api/sites/"+row["id"]).status_code,409)
        self.assertEqual(self.client.delete("/api/customers/Acme").status_code,409)
        self.assertEqual(self.client.patch("/api/sites/"+row["id"],json={
            **self.site,"customer":"Acme","name":"Depot","address":"Nieuwe straat 2, Gent, België"}).status_code,200)
        self.assertEqual(self.client.post("/api/customers",json={"name":"Other"}).status_code,200)
        self.assertEqual(self.client.patch("/api/customers/Acme",json={"name":"other"}).status_code,409)
        self.assertEqual(self.client.patch("/api/customers/Acme",json={"name":"Acme Europe"}).status_code,200)
        with Session(self.engine) as session:
            device = session.get(self.Device,"box")
            self.assertEqual((device.customer,device.site),("Acme Europe","Depot"))
        self.assertEqual(self.client.patch("/api/devices/box",json={"customer":"NEW","site":None}).status_code,200)
        self.assertEqual(self.client.delete("/api/sites/"+row["id"]).status_code,200)
        self.assertEqual(self.client.delete("/api/customers/Acme%20Europe").status_code,200)

    def test_add_and_change_reject_free_text_and_wrong_customer_site_pairs(self):
        self.client.post("/api/sites",json=self.site)
        for body in ({"customer":"Unknown","site":"Magazijn"},
                     {"customer":"Q-Home","site":"Unknown"},
                     {"customer":"NEW","site":"Magazijn"},
                     {"customer":"Q-Home","site":None}):
            self.assertEqual(self.client.patch("/api/devices/box",json=body).status_code,422)
            self.assertEqual(self.client.post("/api/devices/add",json={"serial":"new-box",**body}).status_code,422)
        self.assertEqual(self.client.post("/api/devices/add",json={
            "serial":"valid","customer":"Q-Home","site":"Magazijn"}).status_code,200)
        self.assertEqual(self.client.post("/api/devices/add",json={"serial":"staging"}).status_code,200)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(self.Device,"staging").site)
            self.assertEqual(session.get(self.Device,"box").customer,"NEW")

    def test_installer_can_manage_sites_and_confirm_assignment_but_cannot_manage_customers(self):
        with Session(self.engine) as session:
            user = session.get(self.User,"admin"); user.role=self.Role.installer
            session.add(user); session.commit()
        self.assertEqual(self.client.post("/api/sites",json=self.site).status_code,200)
        self.assertEqual(self.client.post("/api/customers",json={"name":"No"}).status_code,403)
        self.assertEqual(self.client.post("/api/devices/add",json={"serial":"No"}).status_code,403)
        self.assertEqual(self.client.patch("/api/devices/box",json={"customer":"Q-Home","site":"Magazijn"}).status_code,200)
        with Session(self.engine) as session:
            user = session.get(self.User,"admin"); user.role=self.Role.readonly
            session.add(user); session.commit()
        self.assertEqual(self.client.get("/api/locations").status_code,200)
        self.assertEqual(self.client.post("/api/sites",json=self.site).status_code,403)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/locations").status_code,401)

    def test_site_validation_does_not_accept_missing_address_or_out_of_range_coordinates(self):
        for value in ({"address":" "},{"latitude":91},{"longitude":181},{"customer":"missing"},{"name":""}):
            self.assertEqual(self.client.post("/api/sites",json={**self.site,**value}).status_code,422)

    def test_suggestion_is_separate_from_confirmed_assignment_and_expires(self):
        from qcentral.location_data import clean_suggestion
        value = dict(source="public_ip",ip="8.8.8.8",city="Gent",country="Belgium",
                     latitude=51.05,longitude=3.72,observed_at=int(time.time()))
        self.client.post("/api/sites",json=self.site)
        self.client.patch("/api/devices/box",json={"customer":"Q-Home","site":"Magazijn"})
        with Session(self.engine) as session:
            session.add(self.Audit(event="heartbeat",actor="agent",serial="box",
                                   detail=json.dumps({"metrics":{"location_suggestion":value}})))
            session.commit()
        response = self.client.get("/api/devices/box/location-suggestion")
        self.assertEqual(response.json()["suggestion"]["city"],"Gent")
        with Session(self.engine) as session:
            device = session.get(self.Device,"box")
            self.assertEqual((device.customer,device.site),("Q-Home","Magazijn"))
        for bad in ({"ip":"10.0.0.1"},{"latitude":100},{"longitude":float("inf")},
                    {"observed_at":int(time.time())-49*3600},{"observed_at":int(time.time())+3600},
                    {"source":"confirmed"}):
            self.assertIsNone(clean_suggestion({**value,**bad}))
        self.assertIsNone(clean_suggestion("invalid"))

    def test_proxy_stripped_routes_and_unknown_records(self):
        self.assertEqual(self.client.get("/locations").status_code,200)
        self.assertEqual(self.client.post("/sites",json=self.site).status_code,200)
        self.assertEqual(self.client.delete("/api/sites/missing").status_code,404)
        self.assertEqual(self.client.patch("/api/customers/missing",json={"name":"Other"}).status_code,404)


    def test_qhome_can_be_renamed_with_site_device_and_restart_consistency(self):
        from urllib.parse import quote
        self.client.post("/api/sites",json=self.site)
        self.client.patch("/api/devices/box",json={"customer":"Q-Home","site":"Magazijn"})
        renamed="Q / Home Belgium"
        response=self.client.patch("/api/customers/Q-Home",json={"name":renamed})
        self.assertEqual(response.status_code,200)
        with Session(self.engine) as session:
            self.api.seed_customers(session)
            self.api.seed_customers(session)
            device=session.get(self.Device,"box")
            self.assertEqual((device.customer,device.site),(renamed,"Magazijn"))
        data=self.client.get("/api/locations").json()
        self.assertEqual({row["name"] for row in data["customers"]},{"NEW",renamed})
        self.assertEqual(data["sites"][0]["customer"],renamed)
        self.assertEqual(self.client.patch("/customers/"+quote(renamed,safe=""),
            json={"name":"Q Home Europe"}).status_code,200)
        with Session(self.engine) as session:
            self.assertEqual(session.get(self.Device,"box").customer,"Q Home Europe")

    def test_staging_identity_and_duplicate_names_remain_protected(self):
        self.assertEqual(self.client.patch("/api/customers/NEW",json={"name":"Deployment"}).status_code,422)
        self.client.post("/api/customers",json={"name":"Existing"})
        self.assertEqual(self.client.patch("/api/customers/Q-Home",json={"name":"existing"}).status_code,409)
        self.assertEqual({row["name"] for row in self.client.get("/api/locations").json()["customers"]},
                         {"Q-Home","NEW","Existing"})
