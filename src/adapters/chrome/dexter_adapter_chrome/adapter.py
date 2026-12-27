import sys
from contextlib import contextmanager

from dexter_adapter_chrome.browser import Browser
from dexter_adapter_chrome.input import ChromeInput
from dexter_client.adapter import PageAdapter
from vla_protocol import Platform


def host_platform() -> Platform:
    platforms = {"darwin": Platform.MACOS, "linux": Platform.LINUX, "win32": Platform.WINDOWS}
    if sys.platform not in platforms:
        raise RuntimeError(f"Unsupported Chrome platform: {sys.platform}")
    return platforms[sys.platform]


class ChromeAdapter(PageAdapter):
    name = host_platform()

    @contextmanager
    def launch(self):
        with Browser(self.display).running() as browser:
            yield ChromeInput(browser)
