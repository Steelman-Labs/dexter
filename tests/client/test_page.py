from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from dexter_client import BatchStatus, Cancelled, OpenUrl, SessionError, SessionHolder, open_session
from dexter_client.actions import Controls
from dexter_client.adapter import PageAdapter
from dexter_client.page import PageInput
from tests.client.fake_thin import FakeThin
from vla_client.session import Phase, Refused, SessionState


class MemoryInput(PageInput):
    def insert_text(self, text):
        raise AssertionError(text)

    def press(self, key):
        raise AssertionError(key)

    def release(self, key):
        raise AssertionError(key)

    def send_motion(self, point):
        raise AssertionError(point)

    def send_button(self, change):
        raise AssertionError(change)

    def scroll(self, ticks):
        raise AssertionError(ticks)


class MemoryPage(PageAdapter):
    failure = None

    @contextmanager
    def launch(self):
        self.history = []
        try:
            yield MemoryInput(self, 'Memory', self.display)
        finally:
            self.history.append('closed')

    def title(self):
        return self.history[-1]

    def open_url(self, url, stopped):
        self.history.append(url)


def test_page_session_without_desktop_services(thin_factory, local_address):
    page = MemoryPage('https://example.org/', (800, 600))
    with open_session(page, local_address) as session:
        assert session.windows()[0].title == page.start_url
        with pytest.raises(SessionError, match='already in use'):
            open_session(page, local_address)
        action = OpenUrl('https://example.org/next')
        assert session.submit([action]).wait().status is BatchStatus.COMPLETE
        assert session.windows()[0].title == action.url
    assert page.history == [page.start_url, action.url, 'closed']


def test_ended_session_cannot_navigate():
    page = MemoryPage('https://example.org/', (800, 600))
    with page.open_page() as surface:
        thin = FakeThin(surface, [])
        thin.set_state(SessionState(Phase.CLOSED))
        with pytest.raises(Refused, match='open_url'):
            OpenUrl('https://example.org/next').run(Controls(thin, surface), Event())
        assert page.history == [page.start_url]


def test_close_cancels_the_first_page_load(local_address, thin_factory):
    started = Event()

    class Pending(MemoryPage):
        def open_url(self, url, stopped):
            started.set()
            assert stopped.wait(3)

    page = Pending('https://example.org/', (800, 600))
    holder = SessionHolder(page, local_address)
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(holder.ensure)
        assert started.wait(1)
        assert holder.close() is None
        with pytest.raises(Cancelled):
            opening.result()
    assert not page.lock.locked()
    assert not thin_factory.made
