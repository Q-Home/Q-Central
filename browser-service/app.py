"""Isolated browser renderer. No database, Central cookies or SSH keys are mounted."""
import asyncio
import base64
import contextlib
import ipaddress
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from playwright.async_api import async_playwright, Error as BrowserError

MAX_FILE = 8 * 1024 * 1024
MAX_SESSIONS = 2


def valid_target(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port not in (None, 443) or parsed.username or parsed.password:
        raise ValueError("Only device HTTPS on port 443 is allowed")
    address = ipaddress.ip_address(parsed.hostname or "")
    if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
        raise ValueError("Invalid browser target")
    return url


def allowed_url(value, target):
    parsed, expected = urlsplit(value), urlsplit(target)
    return (parsed.scheme in ("https", "wss") and parsed.hostname == expected.hostname
            and (parsed.port or 443) == (expected.port or 443) and not parsed.username and not parsed.password)


def dimension(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Invalid browser dimensions")
    return value


@asynccontextmanager
async def lifespan(app):
    async with async_playwright() as playwright:
        # The renderer is isolated in its own non-root, read-only container.
        browser = await playwright.chromium.launch(headless=True, chromium_sandbox=False,
            args=["--disable-dev-shm-usage", "--disable-features=WebRtcAllowInputVolumeAdjustment"])
        app.state.browser = browser
        app.state.active = 0
        try:
            yield
        finally:
            await browser.close()


app = FastAPI(lifespan=lifespan)


@app.get("/healthz")
def health():
    return {"ok": True}


class RemoteBrowser:
    def __init__(self, browser, websocket, target, credentials=None):
        self.browser, self.websocket, self.target = browser, websocket, target
        self.credentials = credentials
        self.auth_needed = False
        self.context, self.page = None, None
        self.width, self.height = 1280, 800
        self.dialog, self.chooser = None, None
        self.tasks = set()

    def task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        # Consume exceptions without writing page content or credentials to logs.
        task.add_done_callback(lambda future: None if future.cancelled() else future.exception())

    async def send(self, **message):
        await self.websocket.send_json(message)

    async def route(self, route):
        if allowed_url(route.request.url, self.target):
            await route.continue_()
        else:
            await route.abort()

    async def socket_route(self, route):
        if allowed_url(route.url, self.target):
            route.connect_to_server()
        else:
            await route.close()

    async def open(self, credentials=None):
        if self.context:
            await self.context.close()
        self.dialog, self.chooser = None, None
        self.auth_needed = False
        if credentials is not None:
            self.credentials = credentials
        http_credentials = None
        if self.credentials is not None:
            username, password = self.credentials.get("username"), self.credentials.get("password")
            if not isinstance(username,str) or not isinstance(password,str) or not 1 <= len(username) <= 256 or not 1 <= len(password) <= 2048:
                raise ValueError("Invalid browser credentials")
            # Scope Basic/Digest credentials to this enrolled device only.
            parsed = urlsplit(self.target)
            http_credentials = {"username":username,"password":password,"origin":parsed.scheme+"://"+parsed.netloc}
        self.context = await self.browser.new_context(
            viewport={"width": self.width, "height": self.height},
            ignore_https_errors=True, service_workers="block", accept_downloads=True,
            http_credentials=http_credentials)
        await self.context.route("**/*", self.route)
        await self.context.route_web_socket("**/*", self.socket_route)
        self.page = await self.context.new_page()
        self.page.on("response", lambda response: self.task(self.authentication_response(response)))
        self.page.on("requestfailed", lambda request: self.task(self.authentication_failure(request)))
        self.page.on("dialog", lambda dialog: self.task(self.show_dialog(dialog)))
        self.page.on("filechooser", lambda chooser: self.task(self.show_upload(chooser)))
        self.page.on("download", lambda download: self.task(self.download(download)))
        self.context.on("page", lambda page: self.task(self.popup(page)) if page != self.page else None)
        await self.navigate(self.target)

    async def popup(self, page):
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10000)
            if allowed_url(page.url, self.target):
                await self.navigate(page.url)
        except BrowserError:
            pass
        finally:
            with contextlib.suppress(BrowserError):
                await page.close()

    async def require_auth(self):
        if not self.auth_needed:
            self.auth_needed = True
            await self.send(type="auth_required")

    async def authentication_response(self, response):
        if response.status == 401 and allowed_url(response.url,self.target):
            await self.require_auth()

    async def authentication_failure(self, request):
        if allowed_url(request.url,self.target) and "ERR_INVALID_AUTH_CREDENTIALS" in (request.failure or ""):
            await self.require_auth()

    async def navigation_done(self, response):
        if response and response.status == 401:
            await self.require_auth()
        elif not self.auth_needed:
            await self.send(type="ready")

    async def navigation_error(self, exc):
        if "ERR_INVALID_AUTH_CREDENTIALS" in str(exc):
            await self.require_auth()
        else:
            await self.send(type="error", message="De HTTPS-interface van dit toestel is niet bereikbaar.")

    async def navigate(self, url):
        self.auth_needed = False
        try:
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
            await self.navigation_done(response)
        except BrowserError as exc:
            await self.navigation_error(exc)

    async def show_dialog(self, dialog):
        self.dialog = dialog
        await self.send(type="dialog", kind=dialog.type, message=dialog.message[:4000],
                        default=dialog.default_value[:1000])

    async def show_upload(self, chooser):
        self.chooser = chooser
        await self.send(type="upload_required", multiple=chooser.is_multiple())

    async def download(self, download):
        file = await download.path()
        if not file or Path(file).stat().st_size > MAX_FILE:
            await self.send(type="error", message="Downloads zijn beperkt tot 8 MB.")
            return
        await self.send(type="download", name=Path(download.suggested_filename).name,
                        data=base64.b64encode(Path(file).read_bytes()).decode())

    async def frames(self):
        while True:
            try:
                page = self.page
                if page and not page.is_closed():
                    image = await page.screenshot(type="jpeg", quality=65, timeout=3000)
                    await self.send(type="frame", data=base64.b64encode(image).decode(),
                                    width=self.width, height=self.height)
            except BrowserError:
                pass
            await asyncio.sleep(0.25)

    async def command(self, value):
        kind = value.get("type")
        if kind == "credentials":
            username, password = value.get("username"), value.get("password")
            if not isinstance(username, str) or not isinstance(password, str) or len(username) > 256 or len(password) > 2048:
                raise ValueError("Invalid credentials")
            await self.open({"username": username, "password": password})
        elif kind == "viewport":
            self.width = dimension(value.get("width"), 640, 1920)
            self.height = dimension(value.get("height"), 360, 1200)
            await self.page.set_viewport_size({"width": self.width, "height": self.height})
        elif kind == "pointer":
            x, y = value.get("x"), value.get("y")
            if type(x) not in (int, float) or type(y) not in (int, float) or not 0 <= x <= self.width or not 0 <= y <= self.height:
                raise ValueError("Invalid pointer")
            action, button = value.get("action"), value.get("button", "left")
            if button not in ("left", "right", "middle"):
                raise ValueError("Invalid pointer button")
            await self.page.mouse.move(x, y)
            if action == "down":
                await self.page.mouse.down(button=button)
            elif action == "up":
                await self.page.mouse.up(button=button)
            elif action != "move":
                raise ValueError("Invalid pointer action")
        elif kind == "key":
            key = value.get("key")
            if not isinstance(key, str) or not 1 <= len(key) <= 100:
                raise ValueError("Invalid key")
            await self.page.keyboard.press(key)
        elif kind == "text":
            text = value.get("data")
            if not isinstance(text, str) or len(text) > 32768:
                raise ValueError("Invalid text")
            await self.page.keyboard.insert_text(text)
        elif kind == "wheel":
            x, y = value.get("x"), value.get("y")
            if type(x) not in (int, float) or type(y) not in (int, float) or abs(x) > 10000 or abs(y) > 10000:
                raise ValueError("Invalid scroll")
            await self.page.mouse.wheel(x, y)
        elif kind == "home":
            await self.navigate(self.target)
        elif kind in ("back", "reload"):
            try:
                if kind == "back":
                    response = await self.page.go_back(wait_until="domcontentloaded", timeout=15000)
                else:
                    response = await self.page.reload(wait_until="domcontentloaded", timeout=15000)
                await self.navigation_done(response)
            except BrowserError as exc:
                await self.navigation_error(exc)
        elif kind == "dialog_result":
            if self.dialog:
                dialog, self.dialog = self.dialog, None
                if value.get("accept") is True:
                    text = value.get("text", "")
                    if not isinstance(text, str) or len(text) > 4000:
                        raise ValueError("Invalid dialog text")
                    await dialog.accept(text)
                else:
                    await dialog.dismiss()
        elif kind == "upload":
            if not self.chooser:
                raise ValueError("No file input is waiting")
            name, data = value.get("name"), value.get("data")
            if not isinstance(name, str) or not isinstance(data, str) or len(data) > 12_000_000:
                raise ValueError("Invalid upload")
            buffer = base64.b64decode(data, validate=True)
            if len(buffer) > MAX_FILE:
                raise ValueError("Upload exceeds 8 MB")
            chooser, self.chooser = self.chooser, None
            await chooser.set_files({"name": Path(name.replace("\\", "/")).name,
                "mimeType": "application/octet-stream", "buffer": buffer})
            await self.send(type="ready")
        else:
            raise ValueError("Unsupported browser command")

    async def run(self):
        await self.open()
        queue = asyncio.Queue(maxsize=256)

        async def commands():
            while True:
                value = await queue.get()
                try:
                    await self.command(value)
                except BrowserError as exc:
                    await self.navigation_error(exc)

        async def incoming():
            while True:
                raw = await self.websocket.receive_text()
                if len(raw) > 12_000_000:
                    raise ValueError("Browser input too large")
                value = json.loads(raw)
                if not isinstance(value, dict):
                    raise ValueError("Invalid browser input")
                # Modal dialogs must be answerable while the triggering click waits.
                if value.get("type") in ("dialog_result", "upload"):
                    await self.command(value)
                else:
                    await queue.put(value)

        tasks = [asyncio.create_task(fn()) for fn in (self.frames, commands, incoming)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.context:
            await self.context.close()


@app.websocket("/session")
async def session(websocket: WebSocket):
    authorization = websocket.headers.get("authorization", "")
    if not authorization.startswith("Bearer ") or len(authorization) > 160:
        await websocket.close(code=1008)
        return
    try:
        # The worker cannot choose a host. Central resolves a one-use ticket.
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(
                os.getenv("API_INTERNAL_URL", "http://api:8080") + "/internal/loxberry/resolve",
                json={"token": authorization[7:]})
            response.raise_for_status()
            payload = response.json()
            target = valid_target(payload["url"])
            credentials = payload.get("credentials")
    except (httpx.HTTPError, ValueError, KeyError):
        await websocket.close(code=1008)
        return
    if app.state.active >= MAX_SESSIONS:
        await websocket.close(code=1013)
        return
    app.state.active += 1
    await websocket.accept()
    renderer = RemoteBrowser(app.state.browser, websocket, target, credentials)
    try:
        await renderer.run()
    except WebSocketDisconnect:
        pass
    except (BrowserError, ValueError, OSError):
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.send_json({"type": "error", "message": "De browserverbinding is gesloten."})
    finally:
        try:
            await renderer.close()
        finally:
            app.state.active -= 1
            with contextlib.suppress(RuntimeError, WebSocketDisconnect):
                await websocket.close()
