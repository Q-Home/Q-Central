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
        self.device = {"serial":"QBX-fixture","name":"LoxBerry fixture","status":"online","authorized":True,
            "ip_address":"10.147.17.44","last_seen":"2026-12-13T08:00:00Z","model":"NanoPi R5C",
            "apps":[],"metrics":{}}
        def api(route):
            path = urlsplit(route.request.url).path
            if path == "/api/auth/me":
                data = {"username":"admin","role":self.role,"auth_provider":"entra"}
            elif path == "/api/auth/config":
                data = {"provider":"entra","configured":True}
            elif path == "/api/devices":
                data = [self.device]
            elif path == "/api/monitoring/overview":
                data = {"devices":[self.device],"totals":{"devices":1,"online":1,"pending":0,"alerts":0}}
            elif path.endswith("/loxberry"):
                data = {"serial":self.device["serial"],"url":"https://10.147.17.44/","ip_address":"10.147.17.44"}
            else:
                data = {}
            route.fulfill(status=200,json=data)
        self.context.route("**/api/**",api)
        def socket(ws):
            ws.send(json.dumps({"type":"ready"}))
            ws.on_message(lambda value:self.messages.append(json.loads(value)))
        self.context.route_web_socket("**/loxberry/ws",socket)
        self.page = self.context.new_page()
        self.page.on("pageerror",lambda error:self.errors.append(str(error)))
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
