from collections.abc import Callable
from dataclasses import dataclass

import httpx

from dexter_client.address import API_SCHEME, ServerAddress
from dexter_client.errors import KeyRefused, key_refused
from vla_client.session import HostedApi, ModelInfo, ProbeOutcome, ProbeResult, probe_server
from vla_client.session import KeyRefused as ServerKeyRefused

HOSTED_URL = "https://api.steelmanlabs.com"
DEFAULT_LOCAL_URL = "ws://127.0.0.1:8765/ws"

Probe = Callable[[str, str | None], ProbeResult]
CheckHostedKey = Callable[[str, str], None]
ListModels = Callable[[ServerAddress], list[ModelInfo]]
ReplaceKey = Callable[["KeyRefusal"], str | None]


@dataclass(frozen=True)
class Discovery:
    url: str
    outcome: ProbeOutcome
    detail: str

    @property
    def found(self) -> bool:
        return self.outcome in (ProbeOutcome.FOUND, ProbeOutcome.BUSY)

    @property
    def needs_key(self) -> bool:
        return self.outcome is ProbeOutcome.KEY_REFUSED


@dataclass(frozen=True)
class KeyRefusal:
    url: str
    detail: str


class ServerNotFound(Exception):

    def __init__(self, url: str, detail: str) -> None:
        self.url = url
        self.detail = detail
        super().__init__(f"No Dexter-1 server answers at {url}: {detail}")


def discover(url: str, key: str | None = None, *, probe: Probe = probe_server) -> Discovery:
    result = probe(url, key)
    return Discovery(url, result.outcome, result.detail)


def hosted_models(address: ServerAddress, *, transport: httpx.BaseTransport | None = None) -> list[ModelInfo]:
    if not address.hosted:
        raise ValueError(f"{address.url} is not a hosted address")
    try:
        return HostedApi(address.url, str(address.key), transport).models()
    except ServerKeyRefused as error:
        raise key_refused(error) from error


def check_hosted_key(url: str, key: str, *, transport: httpx.BaseTransport | None = None) -> None:
    try:
        HostedApi(url, key, transport).models()
    except ServerKeyRefused as error:
        raise key_refused(error) from error


def verify_address(
    url: str,
    key: str | None,
    replace_key: ReplaceKey,
    *,
    probe: Probe = probe_server,
    check_hosted: CheckHostedKey = check_hosted_key,
) -> ServerAddress:
    while True:
        refusal = refusal_of(url, key, probe, check_hosted)
        if refusal is None:
            return ServerAddress(url, key)
        replacement = replace_key(refusal)
        if replacement is None or not replacement.strip():
            raise KeyRefused(refusal.detail)
        key = replacement.strip()


def refusal_of(url: str, key: str | None, probe: Probe, check_hosted: CheckHostedKey) -> KeyRefusal | None:
    if url.startswith(API_SCHEME):
        if not key:
            return KeyRefusal(url, "the hosted API needs a key")
        try:
            check_hosted(url, key)
        except ServerKeyRefused as error:
            return KeyRefusal(url, str(error))
        return None
    found = discover(url, key, probe=probe)
    if found.found:
        return None
    if found.needs_key:
        return KeyRefusal(url, found.detail)
    raise ServerNotFound(url, found.detail)
