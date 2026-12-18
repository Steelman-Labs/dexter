import pytest

from dexter_client.address import ServerAddress
from dexter_setup.flow import (
    Configuration,
    InvalidInput,
    Selection,
    ServerChoice,
    Source,
    commit,
    hosted_address,
    load_configuration,
    own_address,
    server_choices,
    this_computer_address,
)
from dexter_setup.settings import DEFAULT_OWN_URL, HOSTED_URL, SavedSetup, Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("SERVER_URL", "API_KEY", "LOCAL_SERVER_FROM", "LOCAL_START_S", "TAKEOVER_S"):
        monkeypatch.delenv(f"DEXTER_{name}", raising=False)


def test_with_nothing_set_there_is_no_configuration(tmp_path):
    assert load_configuration(Settings(), SavedSetup(tmp_path)) == Configuration(Source.NONE, None, False, None)


def test_saved_settings_are_loaded(tmp_path):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("ws://example:1/ws", None), runs_here=True)
    configuration = load_configuration(Settings(), saved)
    assert configuration == Configuration(Source.SAVED, ServerAddress("ws://example:1/ws", None), True, None)


def test_explicit_environment_settings_win_over_saved_settings(tmp_path, monkeypatch):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("ws://saved:1/ws", None), runs_here=True)
    monkeypatch.setenv("DEXTER_SERVER_URL", "ws://env:2/ws")
    monkeypatch.setenv("DEXTER_API_KEY", "k")
    configuration = load_configuration(Settings(), saved)
    assert configuration == Configuration(Source.ENVIRONMENT, ServerAddress("ws://env:2/ws", "k"), False, None)


def test_a_broken_environment_address_comes_back_as_an_error_and_never_falls_back_to_saved(tmp_path, monkeypatch):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("ws://saved:1/ws", None))
    monkeypatch.setenv("DEXTER_SERVER_URL", "http://nope")
    configuration = load_configuration(Settings(), saved)
    assert configuration.source is Source.ENVIRONMENT
    assert configuration.address is None
    assert "ws://, wss:// or https://" in configuration.error


def test_a_hosted_environment_address_needs_its_key(tmp_path, monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "https://api.example")
    configuration = load_configuration(Settings(), SavedSetup(tmp_path))
    assert configuration.address is None
    assert "needs a key" in configuration.error


def test_a_broken_saved_file_comes_back_as_an_error(tmp_path):
    (tmp_path / "server.json").write_text("{")
    configuration = load_configuration(Settings(), SavedSetup(tmp_path))
    assert configuration.source is Source.SAVED
    assert configuration.address is None
    assert configuration.runs_here is False
    assert "server.json" in configuration.error


def test_choices_offer_this_computer_only_when_it_is_supported():
    assert server_choices(local_supported=True) == [ServerChoice.THIS_COMPUTER, ServerChoice.OWN, ServerChoice.HOSTED]
    assert server_choices(local_supported=False) == [ServerChoice.OWN, ServerChoice.HOSTED]


def test_this_computer_uses_the_local_default_address():
    assert this_computer_address() == Selection(ServerAddress(DEFAULT_OWN_URL, None), runs_here=True)


@pytest.mark.parametrize("url", ["ws://127.0.0.1:9/ws", "wss://host/ws"])
def test_an_own_address_accepts_websocket_urls(url):
    assert own_address(f"  {url} ", None) == Selection(ServerAddress(url, None), runs_here=False)


def test_an_own_address_keeps_its_key():
    assert own_address("ws://h:1/ws", "k").address.key == "k"


@pytest.mark.parametrize("url", ["", "http://h", "https://api.example", "ws://"])
def test_an_own_address_names_what_is_wrong(url):
    with pytest.raises(InvalidInput):
        own_address(url, None)


def test_the_https_error_points_to_the_hosted_choice():
    with pytest.raises(InvalidInput, match="hosted"):
        own_address("https://api.example", None)


def test_a_hosted_address_uses_the_stripped_key():
    assert hosted_address("  k \n") == Selection(ServerAddress(HOSTED_URL, "k"), runs_here=False)


def test_an_empty_hosted_key_is_refused():
    with pytest.raises(InvalidInput, match="key"):
        hosted_address("  ")


def test_commit_saves_the_selection_and_returns_the_new_configuration(tmp_path):
    saved = SavedSetup(tmp_path)
    current = load_configuration(Settings(), saved)
    result = commit(saved, current, Selection(ServerAddress(HOSTED_URL, "k"), runs_here=False))
    assert result == Configuration(Source.SAVED, ServerAddress(HOSTED_URL, "k"), False, None)
    assert saved.load() == ServerAddress(HOSTED_URL, "k")


def test_commit_saves_runs_here(tmp_path):
    saved = SavedSetup(tmp_path)
    commit(saved, load_configuration(Settings(), saved), this_computer_address())
    assert saved.runs_here() is True


def test_cancelling_keeps_the_existing_configuration_and_writes_nothing(tmp_path, memory_keyring):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress(HOSTED_URL, "k"))
    before = (tmp_path / "server.json").read_text(), dict(memory_keyring.items)
    current = load_configuration(Settings(), saved)
    assert commit(saved, current, None) == current
    assert ((tmp_path / "server.json").read_text(), dict(memory_keyring.items)) == before


def test_cancelling_a_broken_saved_file_leaves_the_file(tmp_path):
    (tmp_path / "server.json").write_text("{")
    saved = SavedSetup(tmp_path)
    current = load_configuration(Settings(), saved)
    assert commit(saved, current, None) == current
    assert (tmp_path / "server.json").read_text() == "{"


def test_environment_settings_cannot_be_replaced_by_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "ws://env:2/ws")
    saved = SavedSetup(tmp_path)
    current = load_configuration(Settings(), saved)
    with pytest.raises(ValueError, match="DEXTER_SERVER_URL"):
        commit(saved, current, this_computer_address())
    assert saved.load() is None


def test_the_environment_model_reaches_a_hosted_address(tmp_path, monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "https://api.example")
    monkeypatch.setenv("DEXTER_API_KEY", "k")
    monkeypatch.setenv("DEXTER_MODEL", "dexter-2")
    configuration = load_configuration(Settings(), SavedSetup(tmp_path))
    assert Configuration(Source.ENVIRONMENT, ServerAddress("https://api.example", "k", "dexter-2"), False, None) == configuration


def test_an_environment_model_with_an_own_server_is_an_error_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "ws://env:2/ws")
    monkeypatch.setenv("DEXTER_MODEL", "dexter-2")
    configuration = load_configuration(Settings(), SavedSetup(tmp_path))
    assert (Source.ENVIRONMENT, None) == (configuration.source, configuration.address)
    assert "Only the hosted API takes a model" in configuration.error


def test_an_environment_model_without_a_server_url_is_an_error_at_start(tmp_path, monkeypatch):
    monkeypatch.setenv("DEXTER_MODEL", "dexter-2")
    configuration = load_configuration(Settings(), SavedSetup(tmp_path))
    assert (Source.ENVIRONMENT, None) == (configuration.source, configuration.address)
    assert "DEXTER_MODEL is set, and DEXTER_SERVER_URL is not" in configuration.error
