from contextlib import contextmanager

from dexter_adapter_chrome.browser import Browser
from dexter_adapter_chrome.input import ChromeInput
from dexter_client.adapter import PageAdapter


class ChromeAdapter(PageAdapter):
    @contextmanager
    def launch(self):
        with Browser(self.display).running() as browser:
            yield ChromeInput(browser)
