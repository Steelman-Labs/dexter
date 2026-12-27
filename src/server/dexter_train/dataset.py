import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import torch

log = logging.getLogger(__name__)

EPISODES_FILE = "episodes.jsonl"
FRAMES_DIR = "frames"
ROWS_NDIM = 2
ACTION_WIDTH = 5
FRAMES_PER_ROW = 2
REQUIRED_KEYS = ("task", "status", "source_wh", "frames", "states", "actions", "times")


@dataclass(frozen=True)
class Episode:
    task: str
    status: int
    source_wh: tuple[int, int]
    frames: tuple[str, ...]
    states: tuple[tuple[float, ...], ...]
    actions: torch.Tensor
    times: tuple[float, ...]
    held: bool = False
    source: str = field(default="")


def _require(condition, message: str) -> None:
    if not condition:
        raise ValueError(message)


def parse_episode(raw: dict, source: str = "") -> Episode:
    missing = [key for key in REQUIRED_KEYS if key not in raw]
    _require(not missing, f"an episode is missing {missing}: {source}")
    _require(
        len(raw["frames"]) == FRAMES_PER_ROW,
        f"an episode row holds {FRAMES_PER_ROW} frames: {source}",
    )
    _require(len(raw["states"]) >= 1, f"an episode needs state rows: {source}")
    _require(len(raw["actions"]) >= 1, f"an episode needs action rows: {source}")
    _require(
        len(raw["times"]) == len(raw["states"]),
        f"an episode needs one time per state row: {source}",
    )
    _require(
        raw["status"] in (0, 1, 2), f"an episode status is 0, 1 or 2: {source}"
    )
    actions = torch.tensor(raw["actions"], dtype=torch.float32)
    _require(
        actions.ndim == ROWS_NDIM and actions.shape[1] == ACTION_WIDTH,
        f"action rows must be (n, {ACTION_WIDTH}): {source}",
    )
    log.debug(
        "parsed episode %s: %d action rows, status %d",
        source,
        actions.shape[0],
        raw["status"],
    )
    return Episode(
        task=raw["task"],
        status=int(raw["status"]),
        source_wh=tuple(raw["source_wh"]),
        frames=tuple(raw["frames"]),
        states=tuple(tuple(row) for row in raw["states"]),
        actions=actions,
        times=tuple(raw["times"]),
        held=bool(raw.get("held", False)),
        source=source,
    )


def load_episodes(root: Path) -> list[Episode]:
    path = Path(root) / EPISODES_FILE
    _require(path.is_file(), f"no {EPISODES_FILE} under {root}")
    episodes = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        episodes.append(parse_episode(json.loads(line), source=f"{path}:{number}"))
    _require(episodes, f"{path} holds no episodes")
    log.info("loaded %d episodes from %s", len(episodes), root)
    return episodes
