import base64
import json
import os
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


@unittest.skipUnless(os.getenv("QCENTRAL_UI_TEST_URL"),"Frontend preview not configured")
class BrowserUITests(unittest.TestCase):
    def setUp(self):
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True)
        self.context = self.browser.new_context(viewport={"width":1440,"height":1000})
        self.role, self.messages, self.errors = "admin", [], []
        self.authenticated=True
        self.auth_provider="entra"
        self.production_run=None
        self.factory_metadata={"serial":"QBX-001122334455","name":None,"customer":"NEW","site":None,"updated_at":"2026-12-13T11:00:00+00:00"}
        self.assignments=[]
        self.websockets=[]
        self.secret_writes=[]
        self.device_patches=[]
        self.edit_error=False
        self.device = {"serial":"QBX-fixture","name":"LoxBerry fixture","status":"online","authorized":True,
            "ip_address":"10.147.17.44","last_seen":"2026-12-13T08:00:00Z","model":"NanoPi R5C",
            "apps":[],"metrics":{},"customer":"Customer A","site":"Old site"}
        def api(route):
            path = urlsplit(route.request.url).path
            if path == "/api/auth/me":
                if not self.authenticated:
                    route.fulfill(status=401,json={"detail":"Sign in"})
                    return
                data = {"username":"admin","role":self.role,"auth_provider":self.auth_provider}
            elif path=="/api/auth/logout":
                self.authenticated=False
                data={"ok":True}
            elif path=="/api/auth/login":
                self.authenticated=True
                data={"username":"admin","role":self.role}
            elif path == "/api/auth/config":
                data = {"provider":self.auth_provider,"configured":True}
            elif path == "/api/locations":
                data={"customers":[{"name":name,"staging":name=="NEW"} for name in
                    ("Q-Home","NEW","Customer A","Customer B")],
                    "sites":[{"id":customer+name,"customer":customer,"name":name,
                        "address":"Teststraat 1, Gent, België","latitude":51.05,"longitude":3.72}
                        for customer,name in (("Q-Home","Gent"),("Customer A","Old site"),("Customer B","Gent"))]}
            elif path.endswith("/location-suggestion"):
                data={"suggestion":None}
            elif path == "/api/devices/QBX-fixture" and route.request.method=="PATCH":
                changes=route.request.post_data_json
                self.device_patches.append(changes)
                if self.edit_error:
                    route.fulfill(status=403,json={"detail":"Geen toegang."})
                    return
                self.device.update(changes)
                data={key:self.device.get(key) for key in ("serial","name","customer","site")}
                data["updated_at"]="2026-12-13T11:00:00+00:00"
            elif path=="/api/production/runs":
                if route.request.method=="POST":
                    self.production_run={"id":"r"*32,"serial":None,"status":"waiting","assignment_url":None,"label_url":None}
                    data={**self.production_run,"command":"curl https://central.test/install | bash --production-token fixture-ticket","expires_in":7200}
                else:data={"runs":[self.production_run] if self.production_run else []}
            elif path.startswith("/api/production/runs/"):
                data=self.production_run
            elif path.endswith("/metadata"):
                data=self.factory_metadata
            elif path.endswith("/assign"):
                value=route.request.post_data_json
                self.assignments.append(value)
                self.factory_metadata.update({"customer":value["customer"],"site":value["site"]})
                data=self.factory_metadata
            elif path.endswith("/label"):
                data={"serial":self.factory_metadata["serial"],"assignment_url":self.base+"/assign?device="+self.factory_metadata["serial"],
                    "qr_url":"/api/production/devices/"+self.factory_metadata["serial"]+"/qr.svg"}
            elif path.endswith("/qr.svg"):
                route.fulfill(status=200,content_type="image/svg+xml",body='<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><path d="M0 0h100v100H0z"/></svg>')
                return
            elif path == "/api/devices":
                data = [self.device]
            elif path == "/api/monitoring/overview":
                data = {"devices":[self.device],"totals":{"devices":1,"online":1,"pending":0,"alerts":0}}
            elif path == "/api/ssh/recordings":
                data = {"recordings":[self.recording()]}
            elif path.endswith("/events"):
                data = {"recording":self.recording(),"events":[
                    {"seq":0,"kind":"start","offset":0,"time":"2026-12-13T08:00:00+00:00","data":{"cols":100,"rows":30}},
                    {"seq":1,"kind":"i","offset":0.1,"time":"2026-12-13T08:00:00.1+00:00","data":base64.b64encode(b"whoami\r").decode()},
                    {"seq":2,"kind":"c","offset":0.2,"time":"2026-12-13T08:00:00.2+00:00","data":{"command":"whoami","cwd":"/root"}},
                    {"seq":3,"kind":"o","offset":0.3,"time":"2026-12-13T08:00:00.3+00:00","data":base64.b64encode(b"root\r\n").decode()},
                    {"seq":4,"kind":"end","offset":0.5,"time":"2026-12-13T08:00:00.5+00:00","data":{}}],
                    "complete":True,"next_after":4}
            elif path.endswith("/loxberry/credentials"):
                if route.request.method=="PUT":
                    self.secret_writes.append(route.request.post_data_json)
                    data={"configured":True,"source":"secret"}
                else:
                    self.secret_writes.clear()
                    data={"configured":False,"source":"default"}
            elif path.endswith("/loxberry"):
                data = {"serial":self.device["serial"],"url":"https://10.147.17.44/","ip_address":"10.147.17.44","authentication":{"configured":bool(self.secret_writes)}}
            else:
                data = {}
            route.fulfill(status=200,json=data)
        self.context.route("**/api/**",api)
        def socket(ws):
            ws.send(json.dumps({"type":"ready"}))
            def received(value):
                payload=json.loads(value)
                self.messages.append(payload)
                if payload["type"]=="credentials":
                    ws.send(json.dumps({"type":"ready"}))
            ws.on_message(received)
        self.context.route_web_socket("**/loxberry/ws",socket)
        self.page = self.context.new_page()
        self.page.on("pageerror",lambda error:self.errors.append(str(error)))
        self.page.on("websocket",lambda websocket:self.websockets.append(websocket.url))
        self.base = os.environ["QCENTRAL_UI_TEST_URL"]

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()

    def details(self):
        self.page.goto(self.base)
        self.page.get_by_role("button",name="Devices",exact=True).click()
        self.page.get_by_role("button",name="Details",exact=True).click()

    def test_selected_device_opens_embedded_browser_page_and_sends_input(self):
        self.details()
        with self.context.expect_page() as created:
            self.page.get_by_role("button",name="Open LoxBerry",exact=True).click()
        browser = created.value
        browser.on("pageerror",lambda error:self.errors.append(str(error)))
        browser.wait_for_url("**/loxberry?device=QBX-fixture")
        browser.get_by_role("status").filter(has_text="Verbonden").wait_for()
        self.assertIn("https://10.147.17.44/",browser.locator(".lox-header").inner_text())
        screen = browser.locator("canvas")
        screen.click(position={"x":100,"y":100})
        browser.keyboard.type("QBX-test")
        browser.get_by_role("button",name="Startpagina",exact=True).click()
        self.assertTrue(any(value["type"]=="pointer" for value in self.messages))
        self.assertTrue(any(value["type"]=="text" for value in self.messages))
        self.assertTrue(any(value["type"]=="home" for value in self.messages))
        browser.wait_for_timeout(1000)
        self.assertEqual(browser.locator(".enroll-fab,.device-tools-fab").count(),0)
        self.assertEqual(self.errors,[])
        os.makedirs("artifacts",exist_ok=True)
        browser.screenshot(path="artifacts/loxberry-browser.png")

    def test_readonly_account_has_no_browser_button(self):
        self.role = "readonly"
        self.details()
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.get_by_role("button",name="Open LoxBerry",exact=True).count(),0)

    def recording(self):
        return {"id":"a"*32,"serial":"QBX-fixture","actor":"admin@example.test","actor_name":"Admin One",
            "target":"10.147.17.44","started_at":"2026-12-13T08:00:00+00:00",
            "ended_at":"2026-12-13T08:00:00.5+00:00","status":"closed","event_count":5,"byte_count":30,
            "duration":0.5,"last_digest":"b"*64,"reason":None}

    def test_ssh_recording_replay_shows_actor_commands_and_never_opens_ssh(self):
        self.page.goto(self.base+"/ssh-recordings?device=QBX-fixture")
        self.page.locator(".recording-list button").first.click()
        self.page.get_by_role("status").filter(has_text="integriteit gecontroleerd").wait_for()
        self.assertIn("admin@example.test",self.page.locator(".recording-meta").inner_text())
        self.page.get_by_role("checkbox",name="Ruwe toetsinvoer tonen").check()
        self.assertIn("whoami",self.page.locator(".recording-timeline").inner_text())
        self.assertIn("Admin One",self.page.locator(".recording-timeline").inner_text())
        self.page.get_by_role("button",name="Afspelen",exact=True).click()
        self.page.wait_for_timeout(800)
        self.assertIn("0.5 / 0.5",self.page.locator(".recording-detail .recording-controls").inner_text())
        self.page.get_by_role("button",name="Naar begin",exact=True).click()
        self.page.get_by_role("slider",name="Replay tijdstip").focus()
        self.page.keyboard.press("End")
        self.page.wait_for_timeout(100)
        self.assertEqual(self.websockets,[])
        self.assertEqual(self.page.locator(".enroll-fab,.device-tools-fab").count(),0)
        self.assertEqual(self.errors,[])

    def test_device_login_can_be_opened_without_popup_and_saved_as_secret(self):
        self.page.goto(self.base+"/loxberry?device=QBX-fixture")
        self.page.get_by_role("status").filter(has_text="Verbonden").wait_for()
        self.assertIn("loxberry / loxberry",self.page.locator(".lox-login-mode").inner_text())
        self.page.get_by_role("button",name="Aanmelding",exact=True).click()
        self.page.get_by_label("LoxBerry-gebruiker",exact=True).fill("webadmin")
        self.page.get_by_label("Wachtwoord",exact=True).fill("fixture-secret")
        self.page.get_by_role("button",name="Aanmelden bij LoxBerry",exact=True).click()
        self.page.locator(".lox-login-mode").filter(has_text="opgeslagen toestel-secret").wait_for()
        self.page.locator(".lox-auth").wait_for(state="hidden")
        self.page.get_by_role("status").filter(has_text="Verbonden").wait_for()
        self.assertEqual(self.secret_writes,[{"username":"webadmin","password":"fixture-secret"}])
        self.assertIn("opgeslagen toestel-secret",self.page.locator(".lox-login-mode").inner_text())
        self.assertTrue(any(value.get("type")=="credentials" and value.get("username")=="webadmin" for value in self.messages))
        self.page.get_by_role("button",name="Aanmelding",exact=True).click()
        self.assertEqual(self.page.get_by_label("Wachtwoord",exact=True).input_value(),"")
        self.page.get_by_role("button",name="Opgeslagen secret verwijderen",exact=True).click()
        self.page.locator(".lox-login-mode").filter(has_text="loxberry / loxberry").wait_for()
        self.page.get_by_role("status").filter(has_text="Verbonden").wait_for()
        self.assertIn("loxberry / loxberry",self.page.locator(".lox-login-mode").inner_text())
        self.assertEqual(self.secret_writes,[])
        self.assertEqual(self.errors,[])

    def test_device_labels_save_immediately_refresh_and_filter_by_new_site(self):
        self.details()
        self.page.get_by_role("button",name="Toestel bewerken",exact=True).click()
        form=self.page.get_by_role("form",name="Toestel bewerken")
        form.get_by_label("Naam",exact=True).fill("Magazijn Gent")
        form.get_by_label("Klant",exact=True).select_option("Q-Home")
        form.get_by_label("Site / fysiek adres",exact=True).select_option("Gent")
        # A live refresh replaces device props without erasing the current draft.
        with self.page.expect_response("**/api/monitoring/overview"):
            self.page.get_by_role("button",name="Auto refresh:",exact=False).click()
        self.assertEqual(form.get_by_label("Naam",exact=True).input_value(),"Magazijn Gent")
        form.get_by_role("button",name="Opslaan",exact=True).click()
        self.page.get_by_text("Toestelgegevens opgeslagen.",exact=True).wait_for()
        self.assertEqual(self.device_patches,[{"name":"Magazijn Gent","customer":"Q-Home","site":"Gent"}])
        self.assertIn("Magazijn Gent",self.page.locator(".device-inventory-table").inner_text())
        self.assertIn("Gent",self.page.locator(".device-metadata").inner_text())
        search=self.page.get_by_placeholder("Zoek device, platform, klant, site...")
        search.fill("Gent")
        self.assertEqual(self.page.locator(".device-inventory-table tbody tr").count(),1)
        search.fill("Old site")
        self.assertEqual(self.page.locator(".device-inventory-table tbody tr").count(),0)
        self.details()
        self.assertIn("Magazijn Gent",self.page.locator(".device-detail-drawer h2").first.inner_text())
        self.assertEqual(self.errors,[])

    def test_device_editor_cancel_and_denied_save_keep_current_values(self):
        self.details()
        self.page.get_by_role("button",name="Toestel bewerken",exact=True).click()
        form=self.page.get_by_role("form",name="Toestel bewerken")
        form.get_by_label("Naam",exact=True).fill("Discarded")
        form.get_by_role("button",name="Annuleren",exact=True).click()
        self.assertEqual(self.device_patches,[])
        self.assertIn("LoxBerry fixture",self.page.locator(".device-detail-drawer h2").first.inner_text())
        self.page.get_by_role("button",name="Toestel bewerken",exact=True).click()
        form.get_by_label("Naam",exact=True).fill("Retry name")
        self.edit_error=True
        form.get_by_role("button",name="Opslaan",exact=True).click()
        form.get_by_role("alert").wait_for()
        self.assertEqual(form.get_by_label("Naam",exact=True).input_value(),"Retry name")
        self.assertEqual(self.device["name"],"LoxBerry fixture")
        self.edit_error=False
        form.get_by_role("button",name="Opslaan",exact=True).click()
        self.page.get_by_text("Toestelgegevens opgeslagen.",exact=True).wait_for()
        self.assertEqual(self.device["name"],"Retry name")
        self.assertEqual(self.errors,[])

    def test_readonly_device_details_show_labels_without_edit_button(self):
        self.role="readonly"
        self.details()
        self.assertIn("Old site",self.page.locator(".device-metadata").inner_text())
        self.assertEqual(self.page.get_by_role("button",name="Toestel bewerken",exact=True).count(),0)
        self.assertEqual(self.errors,[])

    def test_production_has_no_manual_identity_fields_and_returns_printable_serial(self):
        self.page.goto(self.base)
        with self.context.expect_page() as created:
            self.page.get_by_role("button",name="+ Productie",exact=True).click()
        production=created.value
        production.on("pageerror",lambda error:self.errors.append(str(error)))
        production.get_by_role("heading",name="Q-Box productie",exact=True).wait_for()
        self.assertEqual(production.locator("input").count(),0)
        production.get_by_role("button",name="Start productie",exact=True).click()
        production.get_by_label("Productiecommando").wait_for()
        self.assertNotIn("--serial",production.get_by_label("Productiecommando").input_value())
        serial=self.factory_metadata["serial"]
        self.production_run.update({"serial":serial,"status":"enrolled",
            "assignment_url":self.base+"/assign?device="+serial,"label_url":"/labels?device="+serial})
        production.get_by_role("status").filter(has_text="Serienummer geregistreerd").wait_for(timeout=10000)
        self.assertEqual(production.get_by_role("link",name="Print sticker",exact=True).count(),0)
        self.assertEqual(production.get_by_role("link",name="Klant en site toewijzen",exact=True).count(),0)
        self.production_run["status"]="ready"
        production.get_by_role("status").filter(has_text="Productie voltooid").wait_for(timeout=10000)
        self.assertEqual(production.locator(".production-result .factory-serial").inner_text(),serial)
        with self.context.expect_page() as printed:
            production.get_by_role("link",name="Print sticker",exact=True).first.click()
        label=printed.value
        label.on("pageerror",lambda error:self.errors.append(str(error)))
        label.get_by_role("button",name="Sticker afdrukken").wait_for()
        label.wait_for_function("document.querySelector('.label-body img')?.naturalWidth > 0")
        self.assertEqual(label.locator(".label-serial").inner_text(),serial)
        self.assertNotIn("fixture-ticket",label.locator(".box-label").inner_text())
        label.emulate_media(media="print")
        self.assertTrue(label.locator(".box-label").is_visible())
        self.assertFalse(label.get_by_role("heading",name="Printsticker").is_visible())
        self.assertEqual(label.locator(".enroll-fab,.device-tools-fab").count(),0)
        self.assertEqual(self.errors,[])

    def test_qr_page_requires_login_then_keeps_device_and_assigns_new_customer_site(self):
        self.authenticated=False;self.auth_provider="local"
        serial=self.factory_metadata["serial"]
        self.page.goto(self.base+"/assign?device="+serial)
        self.page.get_by_role("heading",name="Aanmelden bij Q-Central").wait_for()
        self.assertEqual(self.assignments,[])
        self.page.get_by_label("Gebruikersnaam",exact=True).fill("admin")
        self.page.get_by_label("Wachtwoord",exact=True).fill("fixture-password")
        self.page.get_by_role("button",name="Aanmelden",exact=True).click()
        self.page.get_by_role("heading",name="Q-Box toewijzen",exact=True).wait_for()
        self.assertIn("device="+serial,self.page.url)
        self.page.get_by_label("Klant",exact=True).select_option("Customer B")
        self.page.get_by_label("Site / fysiek adres",exact=True).select_option("Gent")
        self.page.get_by_role("button",name="Toewijzen",exact=True).click()
        self.page.get_by_role("status").filter(has_text="Q-Box toegewezen").wait_for()
        self.assertEqual(self.assignments,[{"customer":"Customer B","site":"Gent","expected_customer":"NEW","expected_site":None}])
        self.assertEqual(self.errors,[])

    def test_readonly_account_cannot_open_factory_workflows(self):
        self.role="readonly"
        self.page.goto(self.base+"/production")
        self.page.get_by_role("heading",name="Geen toegang",exact=True).wait_for()
        self.assertEqual(self.page.get_by_role("button",name="Start productie",exact=True).count(),0)

    def test_signin_screen_never_shows_device_management_actions(self):
        self.authenticated=False
        self.page.goto(self.base)
        self.page.get_by_role("button",name="Aanmelden met Microsoft",exact=True).wait_for()
        self.page.wait_for_timeout(1200)
        self.assertEqual(self.page.locator(".enroll-fab,.device-tools-fab,.enroll-backdrop").count(),0)
        self.assertEqual(self.errors,[])

    def test_logout_removes_device_management_actions(self):
        self.page.goto(self.base)
        self.page.get_by_role("button",name="+ Productie",exact=True).wait_for()
        self.page.get_by_role("button",name="Logout",exact=True).click()
        self.page.get_by_role("button",name="Aanmelden met Microsoft",exact=True).wait_for()
        self.assertEqual(self.page.locator(".enroll-fab,.device-tools-fab,.enroll-backdrop").count(),0)
        self.assertEqual(self.errors,[])

    def test_expired_session_hides_device_actions_after_refresh(self):
        self.page.goto(self.base)
        self.page.get_by_role("button",name="+ Productie",exact=True).wait_for()
        self.page.get_by_role("button",name="Delete Device",exact=True).click()
        self.page.locator(".enroll-backdrop").wait_for()
        self.context.route("**/api/devices",lambda route:route.fulfill(status=401,json={"detail":"Expired"}))
        self.page.get_by_role("button",name="Auto refresh:",exact=False).dispatch_event("click")
        self.page.get_by_role("button",name="Aanmelden met Microsoft",exact=True).wait_for()
        self.assertEqual(self.page.locator(".enroll-fab,.device-tools-fab,.enroll-backdrop").count(),0)
        self.assertEqual(self.errors,[])

    def test_readonly_account_has_no_production_or_delete_actions(self):
        self.role="readonly"
        self.page.goto(self.base)
        self.page.get_by_role("button",name="Logout",exact=True).wait_for()
        self.assertEqual(self.page.locator(".enroll-fab,.device-tools-fab").count(),0)
