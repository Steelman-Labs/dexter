import json

import pytest

from dexter_client.address import ServerAddress
from dexter_setup.credentials import KEYCHAIN_SERVICE
from dexter_setup.settings import SETUP_FILE, SavedSetup, Settings


def test_settings_read_the_dexter_environment(monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "ws://example:1/ws")
    monkeypatch.setenv("DEXTER_API_KEY", "k")
    monkeypatch.setenv("DEXTER_TAKEOVER_S", "2.5")
    settings = Settings()
    assert (settings.server_url, settings.api_key, settings.takeover_s) == ("ws://example:1/ws", "k", 2.5)


def test_empty_environment_values_read_as_none(monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "")
    monkeypatch.setenv("DEXTER_API_KEY", "")
    monkeypatch.setenv("DEXTER_LOCAL_SERVER_FROM", "")
    settings = Settings()
    assert (settings.server_url, settings.api_key, settings.local_server_from) == (None, None, None)


def test_a_non_positive_takeover_is_refused(monkeypatch):
    monkeypatch.setenv("DEXTER_TAKEOVER_S", "0")
    with pytest.raises(ValueError, match="takeover_s"):
        Settings()


def test_nothing_is_saved_at_first(tmp_path):
    saved = SavedSetup(tmp_path)
    assert saved.load() is None
    assert saved.runs_here() is False


def test_a_saved_address_round_trips_with_its_key_in_the_keychain(tmp_path, memory_keyring):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("https://api.example", "secret"))
    assert saved.load() == ServerAddress("https://api.example", "secret")
    assert "secret" not in (tmp_path / SETUP_FILE).read_text()
    assert memory_keyring.items == {(KEYCHAIN_SERVICE, "api-key"): "secret"}


def test_saving_an_address_without_a_key_removes_the_old_key(tmp_path, memory_keyring):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("https://api.example", "secret"))
    saved.save(ServerAddress("ws://127.0.0.1:8765/ws", None))
    assert saved.load() == ServerAddress("ws://127.0.0.1:8765/ws", None)
    assert memory_keyring.items == {}


def test_runs_here_is_saved_and_reset(tmp_path):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("ws://127.0.0.1:8765/ws", None), runs_here=True)
    assert saved.runs_here() is True
    saved.save(ServerAddress("ws://127.0.0.1:8765/ws", None))
    assert saved.runs_here() is False


def test_save_creates_the_folder(tmp_path):
    folder = tmp_path / "a" / "b"
    SavedSetup(folder).save(ServerAddress("ws://h:1/ws", None))
    assert (folder / SETUP_FILE).exists()


@pytest.mark.parametrize("content", ["{", "{}", '{"url": 3}', '{"url": "http://x"}', "[]"])
def test_a_broken_saved_file_names_its_path(tmp_path, content):
    (tmp_path / SETUP_FILE).write_text(content)
    with pytest.raises(ValueError, match=SETUP_FILE):
        SavedSetup(tmp_path).load()


def test_a_hosted_address_without_a_saved_key_is_broken(tmp_path):
    (tmp_path / SETUP_FILE).write_text(json.dumps({"url": "https://api.example"}))
    with pytest.raises(ValueError, match="needs a key"):
        SavedSetup(tmp_path).load()


def test_the_model_is_read_from_the_environment_and_empty_reads_as_none(monkeypatch):
    monkeypatch.setenv("DEXTER_MODEL", "dexter-2")
    assert "dexter-2" == Settings(_env_file=None).model
    monkeypatch.setenv("DEXTER_MODEL", "")
    assert None is Settings(_env_file=None).model


def test_a_saved_model_round_trips(tmp_path, memory_keyring):
    saved = SavedSetup(tmp_path)
    saved.save(ServerAddress("https://api.example", "secret", "dexter-2"))
    assert {"url": "https://api.example", "model": "dexter-2"} == json.loads((tmp_path / SETUP_FILE).read_text())
    assert ServerAddress("https://api.example", "secret", "dexter-2") == saved.load()
    saved.save(ServerAddress("https://api.example", "secret"))
    assert {"url": "https://api.example"} == json.loads((tmp_path / SETUP_FILE).read_text())
    assert None is saved.load().model
