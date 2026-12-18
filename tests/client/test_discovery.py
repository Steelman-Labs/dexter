import httpx
import pytest

from dexter_client.address import ServerAddress
from dexter_client.discovery import (
    DEFAULT_LOCAL_URL,
    HOSTED_URL,
    KeyRefusal,
    ServerNotFound,
    check_hosted_key,
    discover,
    hosted_models,
    verify_address,
)
from dexter_client.errors import KeyRefused as ClientKeyRefused
from vla_client.session import KeyRefused, ModelInfo, ModelState, ProbeOutcome, ProbeResult

FOUND = ProbeResult(ProbeOutcome.FOUND, "a Dexter-1 server answers")
BUSY = ProbeResult(ProbeOutcome.BUSY, "a Dexter-1 server answers and is busy")
NOTHING = ProbeResult(ProbeOutcome.NONE, "nothing answers there")
REFUSED = ProbeResult(ProbeOutcome.KEY_REFUSED, "a Dexter-1 server answers and refuses the key")


class Probe:
    def __init__(self, *answers: ProbeResult) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, url: str, key: str | None) -> ProbeResult:
        self.calls.append((url, key))
        return self.answers.pop(0)


def no_replacement(refusal: KeyRefusal) -> str | None:
    raise AssertionError("no key was refused")


def test_discovery_reports_what_the_probe_found():
    probe = Probe(FOUND)
    found = discover(DEFAULT_LOCAL_URL, probe=probe)
    assert found.found
    assert not found.needs_key
    assert probe.calls == [(DEFAULT_LOCAL_URL, None)]


def test_a_busy_server_counts_as_found_and_a_refused_key_as_found_but_locked():
    assert discover("ws://a/ws", probe=Probe(BUSY)).found
    refused = discover("ws://a/ws", probe=Probe(REFUSED))
    assert refused.needs_key
    assert not refused.found
    assert not discover("ws://a/ws", probe=Probe(NOTHING)).found


def test_a_server_that_answers_gives_its_address():
    address = verify_address(DEFAULT_LOCAL_URL, None, no_replacement, probe=Probe(FOUND))
    assert address == ServerAddress(DEFAULT_LOCAL_URL, None)


def test_no_server_fails_with_the_probe_detail():
    with pytest.raises(ServerNotFound, match="nothing answers there"):
        verify_address("ws://a/ws", None, no_replacement, probe=Probe(NOTHING))


def test_a_refused_key_asks_the_caller_for_a_replacement_and_tries_again():
    probe = Probe(REFUSED, REFUSED, FOUND)
    asked: list[KeyRefusal] = []
    replacements = iter(["second", "third"])

    def replace(refusal: KeyRefusal) -> str | None:
        asked.append(refusal)
        return next(replacements)

    address = verify_address("ws://a/ws", "first", replace, probe=probe)
    assert address == ServerAddress("ws://a/ws", "third")
    assert probe.calls == [("ws://a/ws", "first"), ("ws://a/ws", "second"), ("ws://a/ws", "third")]
    assert asked == [KeyRefusal("ws://a/ws", REFUSED.detail), KeyRefusal("ws://a/ws", REFUSED.detail)]


@pytest.mark.parametrize("answer", [None, "", "   "])
def test_a_caller_that_gives_no_replacement_gets_the_structured_refusal(answer):
    with pytest.raises(KeyRefused, match="refuses the key"):
        verify_address("ws://a/ws", "old", lambda refusal: answer, probe=Probe(REFUSED))


def refusing_api(status: int):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["Authorization"] == "Bearer good":
            return httpx.Response(200, json={"items": []})
        return httpx.Response(status, json={"detail": "bad key"})

    return httpx.MockTransport(handler)


@pytest.mark.parametrize("status", [401, 403])
def test_a_hosted_key_check_raises_key_refused(status):
    with pytest.raises(KeyRefused, match="bad key"):
        check_hosted_key(HOSTED_URL, "bad", transport=refusing_api(status))
    check_hosted_key(HOSTED_URL, "good", transport=refusing_api(status))


def models_api(request: httpx.Request) -> httpx.Response:
    if request.headers["Authorization"] != "Bearer good":
        return httpx.Response(401, json={"detail": "bad key"})
    item = {"name": "dexter-1", "default": True, "sessions_at_once": 2, "state": "ready", "ready_in_s": None}
    return httpx.Response(200, json={"items": [item]})


def test_hosted_models_lists_the_models_of_a_hosted_address():
    models = hosted_models(ServerAddress(HOSTED_URL, "good"), transport=httpx.MockTransport(models_api))
    assert models == [ModelInfo("dexter-1", True, 2, ModelState.READY, None)]


def test_hosted_models_raises_the_client_key_refusal_for_a_bad_key():
    with pytest.raises(ClientKeyRefused, match="bad key"):
        hosted_models(ServerAddress(HOSTED_URL, "bad"), transport=httpx.MockTransport(models_api))


def test_hosted_models_refuses_a_local_address():
    with pytest.raises(ValueError, match="not a hosted address"):
        hosted_models(ServerAddress("ws://a/ws", None))


def test_a_hosted_refusal_asks_for_a_replacement_before_trying_again():
    seen: list[str] = []

    def check(url: str, key: str) -> None:
        seen.append(key)
        if key != "good":
            raise KeyRefused("bad key", 401)

    address = verify_address(HOSTED_URL, "bad", lambda refusal: "good", check_hosted=check)
    assert address == ServerAddress(HOSTED_URL, "good")
    assert seen == ["bad", "good"]


def test_a_hosted_address_with_no_key_asks_for_one_first():
    seen: list[str] = []

    def check(url: str, key: str) -> None:
        seen.append(key)

    asked: list[KeyRefusal] = []

    def replace(refusal: KeyRefusal) -> str | None:
        asked.append(refusal)
        return "good"

    assert verify_address(HOSTED_URL, None, replace, check_hosted=check) == ServerAddress(HOSTED_URL, "good")
    assert seen == ["good"]
    assert asked[0].url == HOSTED_URL
