from threading import Event
from typing import Protocol, runtime_checkable
from urllib.parse import urlsplit

from vla_client.session import Refused


@runtime_checkable
class Navigator(Protocol):
    def open_url(self, url: str, stopped: Event) -> None: ...


def require_navigation(surface: object) -> Navigator:
    if not isinstance(surface, Navigator):
        raise Refused("open_url needs a background session. Set background_url on the first act.")
    return surface


def require_web_url(url: str) -> str:
    if not url.isprintable() or url != url.strip():
        raise ValueError("Web addresses cannot contain control characters or surrounding whitespace")
    parts = urlsplit(url)
    if any(character.isspace() for character in parts.netloc):
        raise ValueError("Web addresses cannot contain whitespace in the hostname")
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.port == 0
        or parts.username is not None
        or "\\" in url
    ):
        raise ValueError("Use an HTTP or HTTPS address without credentials")
    return url
