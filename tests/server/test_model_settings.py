import json

import pytest

from dexter_server.model_settings import ModelSettings, ModelSettingsError, StepThresholds, load_model_settings
from tests.server.support import SETTINGS_FIXTURE
from vla_protocol.messages import PlayNumbers

ENTRY = json.loads(SETTINGS_FIXTURE.read_text())


def write(tmp_path, entry):
    path = tmp_path / "model_settings.json"
    path.write_text(json.dumps(entry))
    return path


def test_the_settings_of_a_model_are_read():
    expected = ModelSettings("dexter-test", PlayNumbers(0.4, 0.002, 0.06, 2.0), StepThresholds(0.6, 0.7))
    assert expected == load_model_settings(SETTINGS_FIXTURE)


@pytest.mark.parametrize("missing", ["name", "play", "combine", "step_status"])
def test_a_missing_key_raises(tmp_path, missing):
    entry = {key: value for key, value in ENTRY.items() if key != missing}
    with pytest.raises(ModelSettingsError, match=missing):
        load_model_settings(write(tmp_path, entry))


@pytest.mark.parametrize("stale", [{"guidance": "Name the exact item."}, {"capture_sizes": ["1366x768"]}])
def test_an_unknown_key_raises(tmp_path, stale):
    with pytest.raises(ModelSettingsError, match=next(iter(stale))):
        load_model_settings(write(tmp_path, ENTRY | stale))


def test_settings_that_are_not_a_map_raise(tmp_path):
    with pytest.raises(ModelSettingsError, match="keys"):
        load_model_settings(write(tmp_path, ["name"]))


def test_a_blank_name_raises(tmp_path):
    with pytest.raises(ModelSettingsError, match="name"):
        load_model_settings(write(tmp_path, {**ENTRY, "name": " "}))


def test_a_missing_play_number_raises(tmp_path):
    with pytest.raises(ModelSettingsError, match="cursor_deadzone"):
        load_model_settings(write(tmp_path, {**ENTRY, "play": {"button_threshold": 0.5}}))


def test_a_missing_file_raises(tmp_path):
    with pytest.raises(ModelSettingsError, match="cannot read"):
        load_model_settings(tmp_path / "none.json")


@pytest.mark.parametrize("name", ["play_steps", "replace"])
def test_a_combine_rule_other_than_play_to_end_raises(tmp_path, name):
    with pytest.raises(ModelSettingsError, match=name):
        load_model_settings(write(tmp_path, ENTRY | {"combine": {"name": name, "numbers": {}}}))


@pytest.mark.parametrize(
    "thresholds",
    [
        {"complete_threshold": 0.6},
        {"complete_threshold": 0.6, "impossible_threshold": 0.0},
        {"complete_threshold": 1.5, "impossible_threshold": 0.6},
        {"complete_threshold": True, "impossible_threshold": 0.6},
        {"complete_threshold": 0.6, "impossible_threshold": 0.6, "other": 0.5},
        [0.6, 0.6],
    ],
)
def test_step_status_thresholds_must_be_two_probabilities(tmp_path, thresholds):
    with pytest.raises(ModelSettingsError, match="step_status"):
        load_model_settings(write(tmp_path, ENTRY | {"step_status": thresholds}))
