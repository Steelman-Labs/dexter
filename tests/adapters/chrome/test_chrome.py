import asyncio
import io
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from dexter_adapter_chrome import ChromeAdapter
from dexter_adapter_chrome import browser as browser_module
from dexter_adapter_chrome.input import CHROME_KEY_NAMES
from dexter_client import BatchStatus, OpenUrl, ScreenPoint, ServerAddress, connect
from dexter_client.page import PAGE_KEYS
from tests.client.fake_helpers import wait_until
from tests.interfaces.protocol_fakes import FakeSessionServer, release_after_first_image
from vla_client.screen import CaptureLost, MouseCommand
from vla_protocol import Rect
from vla_protocol.config import SCROLL_PX_PER_NOTCH


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"""<title>Start</title><body style="height:4000px;margin:0" onscroll="document.title=scrollY">
        <button style="position:absolute;left:45%;top:45%;width:10%;height:10%" onclick="document.title='Clicked'">Center</button><input ondblclick="document.title='Double'" style="width:200px;height:60px" oninput="document.title=this.value" onclick="document.body.style.background='red'">
        <button style="position:absolute;top:80px;left:0" onclick="window.open('/')">Popup</button>
        <select style="position:absolute;top:150px;left:0;width:150px;height:40px" onchange="document.title=this.value">
        <option>Newest</option><option>Price</option><option>Rating</option></select>""")


@pytest.fixture
def site():
    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/"
        finally:
            server.shutdown()
            worker.join()


def test_chrome(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        frames = desk.browser
        frames.start(desk.display_rects()[0])
        stopped = threading.Event()
        desk.click(ScreenPoint(30, 30), "left", 1, stopped)

        def red():
            image = Image.open(io.BytesIO(frames.newest(Rect(300, 300, 100, 100))))
            assert image.size == (100, 100)
            return image.getpixel((0, 0))[1] < 10

        assert wait_until(red)
        desk.type_text("test", stopped)
        desk.press_keys(["backspace"], stopped)
        assert desk.list_windows()[0].title == "tes"
        desk.apply(MouseCommand(ScreenPoint(400, 400), False, False, -1))
        assert wait_until(lambda: desk.list_windows()[0].title == str(SCROLL_PX_PER_NOTCH))
        frames.stop()


@pytest.mark.parametrize(
    "bad", ["file:///etc/hosts", "javascript:alert(1)", "https://user:password@example.org", "chrome://settings"]
)
def test_invalid_url(bad):
    with pytest.raises(ValueError, match="HTTP"):
        ChromeAdapter(bad, (1512, 982))


def test_model_click_and_navigation(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with (
        FakeSessionServer(on_message=release_after_first_image()) as model,
        connect(adapter, ServerAddress(model.url, None)) as session,
    ):
        session.pointer("Click the center", 1)
        assert session.windows()[0].title == "Clicked"
        result = session.submit([OpenUrl(site + "next")]).wait()
        assert result.status is BatchStatus.COMPLETE
        assert session.windows()[0].title == "Start"
    assert not adapter.lock.locked()


def test_popup_ends_session(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        with pytest.raises(CaptureLost, match="new tab"):
            desk.click(ScreenPoint(20, 90), "left", 1, threading.Event())
        before = desk.position()
        with pytest.raises(CaptureLost, match="new tab"):
            desk.move(ScreenPoint(450, 450), threading.Event())
        assert desk.position() == before


def test_model_double_click(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        for down in (True, False, True, False):
            desk.apply(MouseCommand(ScreenPoint(30, 30), down, False, 0))
        assert desk.list_windows()[0].title == "Double"


def test_stop_interrupts_navigation(site):
    pending = threading.Event()
    release = threading.Event()

    class Slow(Site):
        def do_GET(self):
            pending.set()
            release.wait(10)

    adapter = ChromeAdapter(site, (1512, 982))
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), Slow) as slow,
        FakeSessionServer() as model,
        connect(adapter, ServerAddress(model.url, None)) as session,
    ):
        threading.Thread(target=slow.serve_forever, daemon=True).start()
        try:
            batch = session.submit([OpenUrl(f"http://127.0.0.1:{slow.server_port}/")])
            assert pending.wait(5)
            session.stop()
            assert wait_until(lambda: batch.progress().status is BatchStatus.STOPPED, timeout_s=2)
            assert session.windows()[0].title == "Start"
        finally:
            release.set()
            slow.shutdown()


def test_navigation_does_not_wait_for_web_fonts(site):
    pending = threading.Event()
    release = threading.Event()

    class SlowFont(Site):
        def do_GET(self):
            if self.path == "/font":
                pending.set()
                release.wait(10)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<style>@font-face{font-family:slow;src:url('/font')}body{font-family:slow}</style>Text")

    adapter = ChromeAdapter(site, (1512, 982))
    with (
        ThreadingHTTPServer(("127.0.0.1", 0), SlowFont) as slow,
        FakeSessionServer() as model,
        connect(adapter, ServerAddress(model.url, None)) as session,
    ):
        threading.Thread(target=slow.serve_forever, daemon=True).start()
        try:
            batch = session.submit([OpenUrl(f"http://127.0.0.1:{slow.server_port}/")])
            assert pending.wait(5)
            assert wait_until(lambda: batch.progress().status is BatchStatus.COMPLETE, timeout_s=2)
        finally:
            release.set()
            slow.shutdown()


def test_select_by_keyboard_when_the_native_menu_is_missing_from_frames(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        stopped = threading.Event()
        desk.click(ScreenPoint(30, 170), "left", 1, stopped)
        desk.press_keys(["r"], stopped)
        desk.press_keys(["enter"], stopped)
        assert desk.list_windows()[0].title == "Rating"


def test_full_frame_preserves_chrome_jpeg(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        frames = desk.browser
        frames.run(frames.cdp.send("Page.stopScreencast"))
        assert frames.newest(adapter.display) == frames.jpeg


def test_invalid_click_count_does_not_move_the_pointer(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        original = desk.position()
        with pytest.raises(ValueError, match="count"):
            desk.click(ScreenPoint(30, 30), "left", 4, threading.Event())
        assert desk.position() == original


def test_chrome_rejects_an_empty_chord_before_input(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        with pytest.raises(ValueError, match="no keys"):
            desk.require_keys([])
        with pytest.raises(ValueError, match="no keys"):
            desk.press_keys([], threading.Event())


def test_typing_a_newline_submits_the_focused_form(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser
        browser.run(
            browser.page.set_content(
                """<form onsubmit="document.title=this.q.value;return false"><input name=q></form>"""
            )
        )
        browser.run(browser.page.focus("input"))
        desk.type_text("café\r\n", threading.Event())
        assert desk.list_windows()[0].title == "café"


def test_unresponsive_page_fails_the_stream(site, monkeypatch):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser
        monkeypatch.setattr(browser_module, "REQUEST_TIMEOUT_S", 0.05)
        with pytest.raises(CaptureLost, match="timed out"):
            browser.run(asyncio.sleep(0.5))
        with pytest.raises(CaptureLost, match="timed out"):
            browser.check()


def test_navigation_captures_the_new_page_even_without_a_stream_update(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser
        browser.run(browser.page.evaluate("document.body.style.background = 'red'"))

        def green_channel():
            return Image.open(io.BytesIO(browser.newest(adapter.display))).getpixel((400, 400))[1]

        assert wait_until(lambda: green_channel() < 10)
        browser.cdp.remove_listener("Page.screencastFrame", browser.frame)
        browser.open_url(site + "next", threading.Event())
        assert green_channel() > 245


def test_a_navigation_timeout_does_not_disable_an_open_browser(site, monkeypatch):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser

        async def late(*args, **kwargs):
            await asyncio.sleep(browser_module.REQUEST_TIMEOUT_S)
            raise browser_module.Error("navigation deadline")

        with monkeypatch.context() as patch:
            patch.setattr(browser_module, "REQUEST_TIMEOUT_S", 0.05)
            patch.setattr(browser.page, "goto", late)
            with pytest.raises(RuntimeError, match="navigation deadline"):
                browser.open_url(site, threading.Event())
        assert desk.list_windows()[0].title == "Start"


def test_a_failed_click_still_records_the_successful_move(site, monkeypatch):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:

        async def failed(*args, **kwargs):
            raise browser_module.Error("click failed")

        monkeypatch.setattr(desk.page.mouse, "down", failed)
        point = ScreenPoint(30, 30)
        with pytest.raises(RuntimeError, match="click failed"):
            desk.click(point, "left", 1, threading.Event())
        assert desk.position() == point


def test_stop_after_moving_prevents_the_click(site, monkeypatch):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        stopped = threading.Event()
        move = desk.send_motion

        def stop_after_move(point):
            move(point)
            stopped.set()

        monkeypatch.setattr(desk, "send_motion", stop_after_move)
        desk.click(ScreenPoint(756, 491), "left", 1, stopped)
        assert desk.list_windows()[0].title == "Start"


def test_a_corrupt_stream_update_fails_instead_of_freezing(site):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser
        with pytest.raises(CaptureLost, match="frame"):
            browser.run(browser.frame({"data": "not base64!", "sessionId": 0}))


def test_failed_capture_after_navigation_never_serves_the_old_page(site, monkeypatch):
    adapter = ChromeAdapter(site, (1512, 982))
    with adapter.open_page() as desk:
        browser = desk.browser
        original = browser.cdp.send

        async def send(method, params=None):
            if method == "Page.captureScreenshot":
                raise browser_module.Error("context lost")
            return await original(method, params)

        monkeypatch.setattr(browser.cdp, "send", send)
        with pytest.raises(CaptureLost, match="context lost"):
            browser.open_url(site + "next", threading.Event())
        with pytest.raises(CaptureLost, match="context lost"):
            browser.newest(adapter.display)


@pytest.mark.parametrize("address", ["http://exa mple.org", "http://example.org:99999/", "https://example.org/\n"])
def test_refuse_malformed_web_address_before_launch(address):
    with pytest.raises(ValueError, match="Port out of range|control characters|hostname"):
        ChromeAdapter(address, (1512, 982))


def test_all_advertised_page_keys_have_a_playwright_mapping():
    assert set(PAGE_KEYS) == set(CHROME_KEY_NAMES)


def test_normal_shutdown_is_not_a_browser_failure(site):
    with ChromeAdapter(site, (1512, 982)).open_page() as page:
        browser = page.browser
    assert browser.failure is None


def test_move_to_same_position_after_navigation_reaches_new_document(site):
    with ChromeAdapter(site, (1512, 982)).open_page() as page:
        stopped = threading.Event()
        point = ScreenPoint(400, 200)
        page.move(point, stopped)
        page.open_url(site + 'next', stopped)
        page.browser.run(page.page.evaluate("() => {document.onmousemove = () => document.title = 'moved'}"))
        page.move(point, stopped)
        assert page.browser.title() == 'moved'


def test_shutdown_timeout_keeps_a_useful_error(site):
    with ChromeAdapter(site, (1512, 982)).open_page() as page:
        browser = page.browser
        browser.closing = True
        with pytest.raises(CaptureLost, match='shutdown timed out'):
            browser.wait_for(asyncio.sleep(1), 0.02)


def test_stop_after_page_commits_does_not_wait_for_remaining_body(site):
    release = threading.Event()

    class Partial(Site):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(b'<title>Partial</title><body>partial')
            self.wfile.flush()
            release.wait(15)

    with (
        ThreadingHTTPServer(('127.0.0.1', 0), Partial) as server,
        ChromeAdapter(site, (1512, 982)).open_page() as page,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stopped = threading.Event()
        try:
            task = pool.submit(page.open_url, f'http://127.0.0.1:{server.server_port}/', stopped)
            assert wait_until(lambda: page.browser.title() == 'Partial')
            stopped.set()
            task.result(timeout=2)
            page.open_url(site, threading.Event())
            assert page.browser.title() == 'Start'
        finally:
            release.set()
            server.shutdown()


def test_redirect_during_paint_captures_the_destination(site, monkeypatch):
    with ChromeAdapter(site, (1512, 982)).open_page() as page:
        browser = page.browser
        original = browser.page.evaluate

        async def redirect_on_paint(expression):
            monkeypatch.setattr(browser.page, 'evaluate', original)
            return await original("() => {location.replace('/destination'); return new Promise(() => {})}")

        monkeypatch.setattr(browser.page, 'evaluate', redirect_on_paint)
        page.open_url(site + 'redirect', threading.Event())
        assert browser.page.url == site + 'destination'
        assert browser.title() == 'Start'
        assert browser.newest(browser.display)
