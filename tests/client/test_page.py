from contextlib import contextmanager

import pytest

from dexter_client import BatchStatus, OpenUrl, SessionError, open_session
from dexter_client.adapter import PageAdapter
from dexter_client.page import PageInput
from vla_protocol import Platform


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
    name = Platform.LINUX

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
