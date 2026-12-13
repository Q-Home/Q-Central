import asyncio
import base64
import functools
import http.server
import json
import os
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from playwright.async_api import async_playwright
from app import RemoteBrowser, allowed_url, valid_target, dimension

HTML = b"""<!doctype html><html><body>
<h1>LoxBerry fixture</h1><a id="protected" href="/auth">Protected</a>
<input id="name"><button id="modal" onclick="document.querySelector('#answer').textContent=confirm('Bevestigen?')">Dialog</button>
<p id="answer"></p><input type="file" id="file" onchange="document.querySelector('#filename').textContent=this.files[0].name"><p id="filename"></p>
<script>fetch('http://127.0.0.1:9/blocked').catch(()=>{});</script>
</body></html>"""


class TargetTests(unittest.TestCase):
    def test_only_device_https_is_accepted(self):
        self.assertEqual(valid_target("https://10.147.17.44/"),"https://10.147.17.44/")
        for url in ("http://10.147.17.44/","https://localhost/","https://127.0.0.1/",
                    "https://169.254.169.254/","https://10.147.17.44:8443/","https://user:pass@10.147.17.44/"):
            with self.assertRaises(ValueError):
                valid_target(url)

    def test_requests_and_websockets_are_bound_to_device_origin(self):
        target = "https://10.147.17.44/"
        self.assertTrue(allowed_url(target+"admin/",target))
        self.assertTrue(allowed_url("wss://10.147.17.44/socket",target))
        for url in ("https://10.147.17.45/","http://10.147.17.44/","https://10.147.17.44:8000/",
                    "http://api:8080/","file:///etc/passwd"):
            self.assertFalse(allowed_url(url,target))

    def test_viewport_limits(self):
        self.assertEqual(dimension(1280,640,1920),1280)
        for value in (True,0,10000,"1280"):
            with self.assertRaises(ValueError):
                dimension(value,640,1920)


class FakeSocket:
    def __init__(self):
        self.output = asyncio.Queue()
        self.input = asyncio.Queue()
    async def send_json(self,value):
        await self.output.put(value)
    async def receive_text(self):
        return json.dumps(await self.input.get())
    async def next(self,kind):
        while True:
            value = await asyncio.wait_for(self.output.get(),20)
            if value["type"] == kind:
                return value


class RendererTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes",
            "-keyout",str(root/"key.pem"),"-out",str(root/"cert.pem"),"-days","1",
            "-subj","/CN=localhost"],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/auth") and self.headers.get("Authorization") != "Basic bG94YmVycnk6c2VjcmV0":
                    self.send_response(401)
                    self.send_header("WWW-Authenticate",'Basic realm="LoxBerry"')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type","text/html")
                self.end_headers()
                self.wfile.write(HTML)
            def log_message(self,*args):
                pass
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(root/"cert.pem",root/"key.pem")
        cls.server.socket = context.wrap_socket(cls.server.socket,server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever,daemon=True)
        cls.thread.start()
        cls.target = "https://127.0.0.1:" + str(cls.server.server_port) + "/"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    async def asyncSetUp(self):
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=True)
        self.socket = FakeSocket()
        self.renderer = RemoteBrowser(self.browser,self.socket,self.target)

    async def asyncTearDown(self):
        await self.renderer.close()
        await self.browser.close()
        await self.playwright.stop()

    async def test_self_signed_https_render_typing_and_screenshot(self):
        await self.renderer.open()
        self.assertEqual(await self.renderer.page.locator("h1").inner_text(),"LoxBerry fixture")
        box = await self.renderer.page.locator("#name").bounding_box()
        for action in ("down","up"):
            await self.renderer.command({"type":"pointer","action":action,"x":box["x"]+5,"y":box["y"]+5})
        await self.renderer.command({"type":"text","data":"QBX-test"})
        self.assertEqual(await self.renderer.page.locator("#name").input_value(),"QBX-test")
        frames = asyncio.create_task(self.renderer.frames())
        try:
            frame = await self.socket.next("frame")
            self.assertTrue(base64.b64decode(frame["data"]).startswith(b"\xff\xd8"))
        finally:
            frames.cancel()
            await asyncio.gather(frames,return_exceptions=True)

    async def test_http_basic_login_stays_in_ephemeral_browser_context(self):
        self.renderer.target = self.target+"auth"
        await self.renderer.open()
        self.assertEqual((await self.socket.next("auth_required"))["type"],"auth_required")
        await self.renderer.command({"type":"credentials","username":"loxberry","password":"secret"})
        self.assertEqual(await self.renderer.page.locator("h1").inner_text(),"LoxBerry fixture")

    async def test_modal_response_can_arrive_while_the_click_waits(self):
        running = asyncio.create_task(self.renderer.run())
        try:
            await self.socket.next("ready")
            box = await self.renderer.page.locator("#modal").bounding_box()
            for action in ("down","up"):
                await self.socket.input.put({"type":"pointer","action":action,"x":box["x"]+5,"y":box["y"]+5})
            self.assertEqual((await self.socket.next("dialog"))["kind"],"confirm")
            await self.socket.input.put({"type":"dialog_result","accept":True})
            await self.renderer.page.wait_for_function("document.querySelector('#answer').textContent === 'true'")
        finally:
            running.cancel()
            await asyncio.gather(running,return_exceptions=True)

    async def test_file_upload_remains_inside_browser_session(self):
        await self.renderer.open()
        clicked = asyncio.create_task(self.renderer.page.locator("#file").click())
        await self.socket.next("upload_required")
        await self.renderer.command({"type":"upload","name":"fixture.txt","data":base64.b64encode(b"fixture").decode()})
        await clicked
        self.assertEqual(await self.renderer.page.locator("#filename").inner_text(),"fixture.txt")

    async def test_saved_credentials_automatically_authenticate_fresh_context(self):
        self.renderer.target = self.target+"auth"
        self.renderer.credentials = {"username":"loxberry","password":"secret"}
        await self.renderer.open()
        self.assertEqual(await self.renderer.page.locator("h1").inner_text(),"LoxBerry fixture")
        await self.socket.next("ready")
        self.assertFalse(self.renderer.auth_needed)
        # Reconnecting starts another context with the same secret.
        await self.renderer.open()
        self.assertEqual(await self.renderer.page.locator("h1").inner_text(),"LoxBerry fixture")
        self.assertFalse(self.renderer.auth_needed)

    async def test_http_authentication_from_a_link_surfaces_login_form(self):
        await self.renderer.open()
        await self.socket.next("ready")
        with __import__("contextlib").suppress(Exception):
            await self.renderer.page.locator("#protected").click(timeout=5000)
        await self.socket.next("auth_required")
        self.assertTrue(self.renderer.auth_needed)

    async def test_invalid_saved_credentials_surface_login_and_can_be_replaced(self):
        self.renderer.target = self.target+"auth"
        self.renderer.credentials = {"username":"loxberry","password":"wrong"}
        await self.renderer.open()
        await self.socket.next("auth_required")
        await self.renderer.command({"type":"credentials","username":"loxberry","password":"secret"})
        await self.socket.next("ready")
        self.assertFalse(self.renderer.auth_needed)
        self.assertEqual(await self.renderer.page.locator("h1").inner_text(),"LoxBerry fixture")
