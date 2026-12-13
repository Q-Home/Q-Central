"""Exercise production through the same /api stripping used by Caddy."""
import contextlib
import io
import json
import os
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel,Session,create_engine


class StripAPI:
    def __init__(self,app):
        self.app=app
    async def __call__(self,scope,receive,send):
        if scope["type"]=="http" and scope["path"].startswith("/api/"):
            scope={**scope,"path":scope["path"][4:],"raw_path":scope["path"][4:].encode()}
        await self.app(scope,receive,send)


class ProductionProxyTests(unittest.TestCase):
    def test_full_registration_agent_login_heartbeat_password_and_assignment(self):
        os.environ.setdefault("Q_CENTRAL_SECRET_KEY","qcentral-proxy-production-key-at-least-32-characters")
        os.environ.setdefault("Q_CENTRAL_DATABASE_URL","sqlite://")
        from qcentral.main import app
        from qcentral.db import get_session
        from qcentral.config import get_settings
        from qcentral.models import User,UserRole,Device,DeviceBrowserSecret,ProductionRun
        from qcentral.security import create_admin_session,verify_secret
        from qcentral import production_device_setup as setup,loxberry_device_setup as passwords
        from qbox_agent import agent
        engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        SQLModel.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        from qcentral.locations import seed_customers, site_key
        from qcentral.models import Customer, Site
        with Session(engine) as session:
            seed_customers(session)
            session.add(Customer(name="Customer A",name_key="customer a"))
            session.add(Site(id="gent",customer="Customer A",name="Gent",
                registry_key=site_key("Customer A","Gent"),address="Teststraat 1, Gent, België",
                latitude=51.05,longitude=3.72))
            session.add(User(username="admin",credential_hash="unused",role=UserRole.admin))
            session.commit()
        previous=app.dependency_overrides.copy()
        def db():
            with Session(engine) as session:yield session
        app.dependency_overrides[get_session]=db
        self.addCleanup(lambda:(app.dependency_overrides.clear(),app.dependency_overrides.update(previous)))
        base=str(get_settings().external_url).rstrip("/")
        client=TestClient(StripAPI(app),base_url=base)
        self.addCleanup(client.close)
        client.cookies.set("qcentral_session",create_admin_session("admin",provider=get_settings().auth_mode))
        release={"latest":{"ready":True,"url":"https://example.test/agent.tar.gz","sha256":"a"*64,"version":"10.0.14"}}
        self.assertEqual(client.post("/api/serials",json={
            "serial":"unregistered","customer":"Unknown","site":"Gent"}).status_code,422)
        self.assertEqual(client.post("/api/serials",json={
            "serial":"registered","customer":"Customer A","site":"Gent"}).status_code,200)
        serial="QBX-001122334455"
        with tempfile.TemporaryDirectory() as directory,patch("qcentral.device_enrollment._agent_releases",return_value=release):
            root=Path(directory)
            hardware=root/"hardware.py"
            hardware.write_text("def hardware_hostname(): return '"+serial+"'\n")
            run=client.post("/api/production/runs")
            self.assertEqual(run.status_code,200)
            run=run.json()
            ticket=shlex.split(run["command"].split("--production-token ",1)[1])[0]
            paths=[]
            def transport(base,path,body=None):
                paths.append(path)
                response=client.get(path) if body is None else client.post(path,json=body)
                response.raise_for_status()
                return response.content
            def install(arguments,**kwargs):
                installer=Path(arguments[1]).read_text()
                self.assertIn("WAIT_FOR_POWER_BUTTON",installer)
                self.assertIn("configure_loxberry_https",installer)
                self.assertIn("zerotier-cli join",installer)
                self.assertIn("--once --provision",installer)
                cfg={"serial":arguments[arguments.index("--serial")+1],
                     "claim_token":arguments[arguments.index("--claim-token")+1],"central_url":base,"firmware":"10.0.14"}
                config=root/"config.json";token=root/"agent-token"
                config.write_text(json.dumps(cfg))
                with patch.object(passwords,"is_loxberry",return_value=True):
                    self.assertEqual(passwords.prepare(client,cfg),"pending")
                def agent_post(url,**options):
                    return client.post(url,**options)
                with patch.object(agent,"CONFIG",config),patch.object(agent,"TOKEN",token),\
                     patch.object(agent,"zerotier_node_id",return_value=None),patch.object(agent,"ip_addr",return_value="10.147.17.44"),\
                     patch.object(agent.requests,"post",side_effect=agent_post),patch.object(agent,"sync_access"),\
                     patch.object(agent,"metrics",return_value={"agent_version":"10.0.14"}),patch.object(agent,"installed_apps",return_value=[]):
                    agent.provision(cfg)
                    agent.heartbeat(cfg)
                with patch.object(passwords,"install_password") as write:
                    self.assertEqual(passwords.apply(client,cfg,token.read_text().strip()),"applied")
                    write.assert_called_once()
                self.assertNotIn("claim_token",json.loads(config.read_text()))
                with Session(engine) as session:
                    device=session.get(Device,serial)
                    self.assertTrue(verify_secret(token.read_text().strip(),device.agent_token_hash))
                    self.assertEqual((device.name,device.customer,device.site),(serial,"NEW",None))
                    self.assertIsNotNone(session.get(DeviceBrowserSecret,serial))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(setup.produce(base,ticket,hardware,transport,install),serial)
            self.assertEqual(paths,["/api/devices/install.sh","/api/production/enroll","/api/production/complete"])
            self.assertEqual(client.get("/api/production/runs/"+run["id"]).json()["status"],"ready")
            label=client.get("/api/production/devices/"+serial+"/label")
            self.assertEqual(label.status_code,200)
            self.assertIn("/assign?device="+serial,label.json()["assignment_url"])
            assigned=client.post("/api/production/devices/"+serial+"/assign",json={
                "customer":"Customer A","site":"Gent","expected_customer":"NEW","expected_site":None})
            self.assertEqual(assigned.status_code,200)
            self.assertEqual(assigned.json()["site"],"Gent")
