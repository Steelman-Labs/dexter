import asyncio
import base64
import io
from contextlib import AsyncExitStack, contextmanager
from threading import Event, Thread
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import Error, async_playwright

from dexter_client.config import STOP_WITHIN_S, WAIT_POLL_S
from vla_client.config import JPEG_QUALITY, REQUEST_TIMEOUT_S
from vla_client.screen import CaptureLost, ScreenPoint
from vla_protocol import Rect


def require_web_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or "\\" in url:
        raise ValueError("Use an HTTP or HTTPS address without credentials")
    return url


class Browser:
    def __init__(self, display: Rect):
        self.display = display
        self.cursor = ScreenPoint(display.w // 2, display.h // 2)
        self.jpeg: bytes | None = None
        self.failure: str | None = None
        self.loop = asyncio.new_event_loop()
        self.resources = AsyncExitStack()
        self.closing = False

    @contextmanager
    def running(self, url):
        worker = Thread(target=self.loop.run_forever, daemon=True)
        worker.start()
        try:
            self.run(self.launch(url))
            yield self
        finally:
            self.closing = True
            try:
                self.wait_for(self.resources.aclose(), STOP_WITHIN_S)
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                worker.join()
                self.loop.close()

    def run(self, operation):
        if self.failure:
            operation.close()
            self.check()
        try:
            result = self.wait_for(operation, REQUEST_TIMEOUT_S)
        except Error as error:
            self.check()
            raise RuntimeError(f"Hidden Chrome: {error}") from error
        self.check()
        return result

    def wait_for(self, operation, timeout_s):
        future = asyncio.run_coroutine_threadsafe(operation, self.loop)
        try:
            return future.result(timeout=timeout_s)
        except TimeoutError as error:
            future.cancel()
            self.fail("Hidden Chrome timed out")
            raise CaptureLost(self.failure) from error

    def fail(self, reason):
        if self.failure is None:
            self.failure = reason

    def check(self):
        if self.failure:
            raise CaptureLost(self.failure)

    async def launch(self, url):
        driver = await self.resources.enter_async_context(async_playwright())
        browser = await driver.chromium.launch(channel="chrome", headless=True, chromium_sandbox=True)
        self.resources.push_async_callback(browser.close)
        context = await browser.new_context(
            viewport={"width": self.display.w, "height": self.display.h}, accept_downloads=False
        )
        self.page = await context.new_page()
        self.page.on("crash", lambda: self.fail("Hidden Chrome crashed"))
        self.page.on("close", lambda: self.fail("Hidden Chrome closed"))
        browser.on("disconnected", lambda: self.fail("Hidden Chrome disconnected"))
        context.on("page", self.new_tab)
        self.cdp = await context.new_cdp_session(self.page)
        await self.cdp.send("Page.enable")
        self.cdp.on("Page.windowOpen", self.new_tab)
        self.cdp.on("Page.screencastFrame", self.frame)
        await self.page.mouse.move(self.cursor.x, self.cursor.y)
        self.painted = asyncio.Event()
        await self.navigate(url, Event())

    def new_tab(self, event):
        self.fail("A new tab opened. Background mode supports only one tab.")

    async def navigate(self, url, stopped):
        url = require_web_url(url)
        navigation = asyncio.create_task(
            self.page.goto(url, wait_until="domcontentloaded", timeout=REQUEST_TIMEOUT_S * 1000)
        )
        try:
            while not navigation.done():
                await asyncio.wait([navigation], timeout=WAIT_POLL_S)
                if stopped.is_set() and not navigation.done():
                    await self.cdp.send("Page.stopLoading")
                    break
            await navigation
        except Error:
            if not stopped.is_set():
                raise
        finally:
            if not navigation.done():
                navigation.cancel()
        if not stopped.is_set():
            await self.refresh(stopped)

    async def refresh(self, stopped):
        if self.jpeg is not None:
            await self.cdp.send("Page.stopScreencast")
        self.painted.clear()
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": JPEG_QUALITY})
        async with asyncio.timeout(REQUEST_TIMEOUT_S):
            while not self.painted.is_set() and not stopped.is_set():
                self.check()
                await asyncio.sleep(WAIT_POLL_S)

    async def frame(self, event):
        self.jpeg = base64.b64decode(event["data"])
        self.painted.set()
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": event["sessionId"]})
        except Error as error:
            if not self.closing:
                self.fail(f"Hidden Chrome stopped sending frames: {error}")

    def start(self, display):
        if display != self.display:
            raise ValueError("Chrome has one display")
        self.check()

    def newest(self, rect):
        self.check()
        if self.jpeg is None:
            raise CaptureLost("Chrome has not sent a frame")
        if rect.x < 0 or rect.y < 0 or rect.x + rect.w > self.display.w or rect.y + rect.h > self.display.h:
            raise ValueError("View outside the Chrome page")
        if rect == self.display:
            return self.jpeg
        image = Image.open(io.BytesIO(self.jpeg)).crop((rect.x, rect.y, rect.x + rect.w, rect.y + rect.h))
        output = io.BytesIO()
        image.save(output, "JPEG", quality=JPEG_QUALITY)
        return output.getvalue()

    def stop(self):
        pass

    def restarts(self):
        return ()
