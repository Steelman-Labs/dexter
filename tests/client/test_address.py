import threading

import pytest

from dexter_client.address import ServerAddress
from tests.interfaces.protocol_fakes import FakeApiServer, FakeDesktop, FakeStream, wait_until
from vla_client.screen import PixelFrameSource
from vla_client.session import (
    Address,
    ApiError,
    FixedEndpoint,
    HostedApi,
    HostedApiEndpoint,
    LinkLoss,
    Phase,
    ThinSession,
)
from vla_protocol import Platform


def test_own_server_needs_no_key():
    address = ServerAddress("ws://127.0.0.1:8765/ws", None)
    assert not address.hosted
    endpoint = address.endpoint(None)
    assert isinstance(endpoint, FixedEndpoint)
    assert endpoint.endpoint() == Address("ws://127.0.0.1:8765/ws", None)


def test_hosted_address_uses_the_api_endpoint():
    address = ServerAddress("https://api.example.org", "secret")
    api = HostedApi("https://api.example.org", "secret")
    endpoint = address.endpoint(api)
    assert address.hosted
    assert isinstance(endpoint, HostedApiEndpoint)
    assert endpoint.api is api


def test_hosted_address_without_a_client_is_refused():
    with pytest.raises(ValueError, match="API client"):
        ServerAddress("https://api.example.org", "secret").endpoint(None)


@pytest.mark.parametrize("url", ["http://x.org", "ftp://x.org", "x.org", "ws://"])
def test_bad_url_is_refused(url):
    with pytest.raises(ValueError, match="URL"):
        ServerAddress(url, None)


@pytest.mark.parametrize("key", [None, ""])
def test_hosted_address_needs_a_key(key):
    with pytest.raises(ValueError, match="needs a key"):
        ServerAddress("https://api.example.org", key)


HOSTED = "https://api.example.org"
SESSIONS_PATH = "/api/vla/sessions"


def opened_body(address: ServerAddress) -> bytes:
    hosted = FakeApiServer()
    address.endpoint(hosted.api()).open(threading.Event(), lambda text: None)
    return next(content for method, path, content in hosted.calls if method == "POST" and path == SESSIONS_PATH)


def test_an_unset_model_asks_the_api_for_its_default():
    address = ServerAddress(HOSTED, "secret")
    assert None is address.model
    assert b"{}" == opened_body(address)


def test_a_named_model_is_sent_in_the_session_request():
    address = ServerAddress(HOSTED, "secret", "dexter-2")
    endpoint = address.endpoint(HostedApi(HOSTED, "secret"))
    assert "dexter-2" == endpoint.model
    assert b'{"model":"dexter-2"}' == opened_body(address)


def test_an_unknown_model_surfaces_the_detail_of_the_422():
    detail = "no model 'nope' is served; served: dexter, dexter-2"
    hosted = FakeApiServer()
    hosted.open_error = (422, detail)
    endpoint = ServerAddress(HOSTED, "secret", "nope").endpoint(hosted.api())
    with pytest.raises(ApiError) as caught:
        endpoint.open(threading.Event(), lambda text: None)
    assert f"POST {SESSIONS_PATH}: {detail}" == str(caught.value)
    assert 422 == caught.value.status_code


def test_an_unknown_model_ends_the_session_with_the_detail_of_the_422():
    detail = "no model 'nope' is served; served: dexter, dexter-2"
    hosted = FakeApiServer()
    hosted.open_error = (422, detail)
    endpoint = ServerAddress(HOSTED, "secret", "nope").endpoint(hosted.api())
    session = ThinSession(
        endpoint, FakeDesktop(), PixelFrameSource(FakeStream()), Platform.MACOS, "0.1.0", LinkLoss.END_SESSION
    )
    session.open()
    assert wait_until(lambda: session.state().phase is Phase.FAILED)
    assert f"POST {SESSIONS_PATH}: {detail}" == session.state().detail
    session.close()


@pytest.mark.parametrize("url", ["ws://127.0.0.1:8765/ws", "wss://gpu.example.org/ws"])
def test_a_model_with_an_own_server_is_refused(url):
    with pytest.raises(ValueError, match="Only the hosted API takes a model"):
        ServerAddress(url, None, "dexter-2")
