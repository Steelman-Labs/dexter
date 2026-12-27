import io
import json

import pandas as pd
import pytest
from dexter_train.dataset import parse_episode
from dexter_train.screenspot import convert
from PIL import Image


def sample_episode_raw():
    return {
        "task": "close",
        "status": 1,
        "source_wh": [960, 540],
        "frames": ["frames/a.jpg", "frames/a.jpg"],
        "states": [[0.5, 0.5, 0.0, 0.0, 0.0]] * 3,
        "actions": [
            [0.5, 0.5, 1.0, 0.0, 0.0],
            [0.5, 0.5, 0.0, 0.0, 0.0],
            [0.5, 0.5, 0.0, 0.0, 0.0],
            [0.5, 0.5, 0.0, 0.0, 0.0],
        ],
        "times": [0.0, 1 / 30, 2 / 30],
    }


def test_parse_episode_round_trips():
    episode = parse_episode(sample_episode_raw(), source="x:1")
    assert episode.task == "close"
    assert episode.status == 1
    assert episode.actions.shape == (4, 5)
    assert episode.times == (0.0, 1 / 30, 2 / 30)


def test_parse_episode_rejects_missing_keys():
    raw = sample_episode_raw()
    del raw["task"]
    with pytest.raises(ValueError, match="missing"):
        parse_episode(raw, source="x:1")


def test_parse_episode_rejects_bad_action_width():
    raw = sample_episode_raw()
    raw["actions"] = [[0.5, 0.5, 1.0, 0.0]]
    with pytest.raises(ValueError, match="action rows"):
        parse_episode(raw, source="x:1")


def test_parse_episode_rejects_bad_status():
    raw = sample_episode_raw()
    raw["status"] = 9
    with pytest.raises(ValueError, match="status"):
        parse_episode(raw, source="x:1")


def test_screenspot_converter_writes_episodes(tmp_path):
    buffer = io.BytesIO()
    Image.new("RGB", (64, 32), color=(10, 20, 30)).save(buffer, format="PNG")
    frame = pd.DataFrame(
        [
            {
                "instruction": "close",
                "coordinates": {"x": 0.4, "y": 0.6},
                "image": {"bytes": buffer.getvalue()},
            }
        ]
    )
    parquet = tmp_path / "shard.parquet"
    frame.to_parquet(parquet)
    out = tmp_path / "episodes"
    count = convert([parquet], out)
    assert count == 1
    lines = (out / "episodes.jsonl").read_text().splitlines()
    assert len(lines) == 1
    episode = json.loads(lines[0])
    assert episode["actions"][0][:2] == [0.4, 0.6]
    assert len(episode["states"]) == len(episode["times"])
    assert (out / episode["frames"][0]).is_file()
