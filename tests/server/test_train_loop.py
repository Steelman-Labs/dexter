import json

import torch
from dexter_train.cli import main
from dexter_train.dataset import EPISODES_FILE, FRAMES_DIR, Episode
from dexter_train.trainer import Trainer, train

from dexter_model.episode import PixelSize, TaskStatus
from dexter_server.runner import Fire, ModelRunner
from tests.server.support import jpeg as jpeg_bytes


def synthetic_episode(root, number=0):
    name = f"frame-{number}.jpg"
    (root / FRAMES_DIR).mkdir(exist_ok=True)
    frame = root / FRAMES_DIR / name
    frame.write_bytes(jpeg_bytes(number, (180, 240)))
    return Episode(
        task=f"click the target {number}",
        status=int(TaskStatus.COMPLETE),
        source_wh=(240, 180),
        frames=(f"{FRAMES_DIR}/{name}",) * 2,
        states=(
            (0.5, 0.5, 0.0, 0.0, 0.0),
            (0.5, 0.5, 0.0, 0.0, 0.0),
            (0.5, 0.5, 0.0, 0.0, 0.0),
        ),
        actions=torch.tensor(
            [[0.4, 0.4, 0.0, 0.0, 0.0], [0.6, 0.6, 0.0, 0.0, 0.0]]
        ),
        times=(0.0, 1 / 30, 2 / 30),
    )


def write_jsonl(root, episodes):
    with (root / EPISODES_FILE).open("w") as handle:
        for episode in episodes:
            handle.write(
                json.dumps(
                    {
                        "task": episode.task,
                        "status": episode.status,
                        "source_wh": list(episode.source_wh),
                        "frames": list(episode.frames),
                        "states": [list(row) for row in episode.states],
                        "actions": episode.actions.tolist(),
                        "times": list(episode.times),
                        "held": episode.held,
                    }
                )
                + "\n"
            )


def test_trainer_reduces_pointer_loss_on_a_fixed_batch(tiny_model, tmp_path):
    root = tmp_path / "episodes"
    root.mkdir()
    episodes = [synthetic_episode(root, number) for number in range(2)]
    write_jsonl(root, episodes)
    trainer = Trainer(tiny_model, device="cpu", lr=1e-4, episodes_root=root)
    first = trainer.step(episodes[0])
    for _ in range(10):
        parts = trainer.step(episodes[0])
    assert parts["pointer"] < first["pointer"]
    assert all(value == value for value in parts.values())


def test_trained_checkpoint_serves_actions(tiny_model, tmp_path):
    root = tmp_path / "episodes"
    root.mkdir()
    episodes = [synthetic_episode(root)]
    write_jsonl(root, episodes)
    out = tmp_path / "tuned"
    train(tiny_model, root, out, steps=2, lr=1e-4, device="cpu", log_every=1)
    runner = ModelRunner.load(out, "cpu", (PixelSize(240, 180),))
    fire = Fire(
        jpegs=[(root / name).read_bytes() for name in episodes[0].frames],
        states=[[0.5, 0.5, 0.0, 0.0, 0.0], [0.5, 0.5, 0.0, 0.0, 0.0], [0.5, 0.5, 0.0, 0.0, 0.0]],
        times=[0.0, 1 / 30, 2 / 30],
        instruction_start=0,
        task=episodes[0].task,
    )
    result = runner.run(fire)
    assert len(result.actions) > 0
    assert 0.0 <= result.pointer_xy[0] <= 1.0


def test_cli_entry_exists():
    assert callable(main)
