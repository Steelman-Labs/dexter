import json
from dataclasses import dataclass
from pathlib import Path

from vla_protocol.messages import CombineRule, CombineRuleName, PlayNumbers

SETTINGS_KEYS = ("name", "play", "combine", "step_status")
STEP_STATUS_KEYS = ("complete_threshold", "impossible_threshold")


class ModelSettingsError(Exception):
    pass


@dataclass(frozen=True)
class StepThresholds:
    complete: float
    impossible: float


@dataclass(frozen=True)
class ModelSettings:
    name: str
    play: PlayNumbers
    step_status: StepThresholds


def load_model_settings(path: Path) -> ModelSettings:
    try:
        raw = json.loads(path.read_text())
        if not isinstance(raw, dict) or set(raw) != set(SETTINGS_KEYS):
            keys = sorted(raw) if isinstance(raw, dict) else type(raw).__name__
            raise ValueError(f"the keys must be {', '.join(SETTINGS_KEYS)}, got {keys}")
        return read_settings(raw)
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ModelSettingsError(f"cannot read the model settings {path}: {error!r}") from error


def read_settings(raw: dict) -> ModelSettings:
    name = raw["name"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name must be a non-blank string")
    require_play_to_end(CombineRule.from_map(raw["combine"]))
    return ModelSettings(name, PlayNumbers.from_map(raw["play"]), read_thresholds(raw["step_status"]))


def require_play_to_end(combine: CombineRule) -> None:
    if combine.name is not CombineRuleName.PLAY_TO_END:
        raise ValueError(
            f"the server serves a step model, which plays to end, the settings say {combine.name.value}"
        )


def read_thresholds(raw: dict) -> StepThresholds:
    if not isinstance(raw, dict) or set(raw) != set(STEP_STATUS_KEYS):
        raise ValueError(f"step_status must have the keys {', '.join(STEP_STATUS_KEYS)}, got {raw!r}")
    return StepThresholds(read_probability(raw, "complete_threshold"), read_probability(raw, "impossible_threshold"))


def read_probability(raw: dict, name: str) -> float:
    value = raw[name]
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value <= 1:
        raise ValueError(f"step_status {name} must be a probability above 0 and at most 1, got {value!r}")
    return float(value)
