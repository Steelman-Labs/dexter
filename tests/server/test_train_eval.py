import json

import pytest
import torch
from dexter_train.cli import build_eval_parser, main_eval
from dexter_train.dataset import EPISODES_FILE
from dexter_train.eval import evaluate, expected_calibration, pointer_correct
from dexter_train.trainer import episode_prompt

from tests.server.test_train_loop import synthetic_episode, write_jsonl


def test_episode_prompt_matches_serving_format():
    assert episode_prompt("close", (960, 540)) == (
        "Device: pc. Screen: 960x540. Task: close"
    )


def test_episode_prompt_keeps_baked_device():
    assert episode_prompt("Device: mac. Task: quit", (800, 600)) == (
        "Device: mac. Screen: 800x600. Task: quit"
    )


def test_pointer_correct_uses_l2_threshold():
    inside = torch.tensor([0.5, 0.5])
    at_edge = torch.tensor([0.5 + 0.05, 0.5])
    beyond = torch.tensor([0.5 + 0.06, 0.5])
    assert pointer_correct(inside, inside, 0.05)
    assert pointer_correct(at_edge, inside, 0.05)
    assert not pointer_correct(beyond, inside, 0.05)


@pytest.mark.skipif(
    not torch.backends.mps.is_available(), reason="MPS device unavailable"
)
def test_pointer_correct_across_devices():
    pred = torch.tensor([0.5, 0.5], device="mps")
    target = torch.tensor([0.5, 0.5])
    assert pointer_correct(pred, target)
    assert expected_calibration(
        torch.tensor([[0.0, 1.0]], device="mps"), torch.tensor([1])
    ) == 0.0


def test_expected_calibration_extremes():
    perfect = torch.tensor([[0.0, 1.0]])
    assert expected_calibration(perfect, torch.tensor([1])) == 0.0
    wrong_confident = torch.tensor([[1.0, 0.0]])
    assert expected_calibration(wrong_confident, torch.tensor([1])) == 1.0


def test_evaluate_reports_metrics_for_tiny_checkpoint(tiny_model, tmp_path):
    root = tmp_path / "episodes"
    root.mkdir()
    episodes = [synthetic_episode(root, number) for number in range(2)]
    write_jsonl(root, episodes)
    metrics = evaluate(tiny_model, root, device="cpu")
    assert set(metrics) == {"pointer", "gesture", "status"}
    for name in ("pointer", "gesture"):
        assert metrics[name]["total"] == 2
        assert 0.0 <= metrics[name]["accuracy"] <= 1.0
        assert metrics[name]["correct"] <= metrics[name]["total"]
    assert metrics["status"]["total"] == 2
    assert 0.0 <= metrics["status"]["ece"] <= 1.0


def test_eval_cli_writes_json(tiny_model, tmp_path):
    root = tmp_path / "episodes"
    root.mkdir()
    write_jsonl(root, [synthetic_episode(root)])
    out = tmp_path / "metrics.json"
    args = build_eval_parser().parse_args(
        ["--base", str(tiny_model), "--episodes", str(root), "--out", str(out)]
    )
    assert main_eval(args) == 0
    payload = json.loads(out.read_text())
    assert payload["pointer"]["total"] == 1
    assert payload["gesture"]["total"] == 1
    assert payload["status"]["total"] == 1


def test_evaluate_rejects_missing_episodes_file(tiny_model, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / EPISODES_FILE).write_text("")
    with pytest.raises(ValueError, match="no episodes"):
        evaluate(tiny_model, empty, device="cpu")


def test_evaluate_resumes_from_progress_without_loading_model(tmp_path):
    root = tmp_path / "episodes"
    root.mkdir()
    episodes = [synthetic_episode(root, number) for number in range(2)]
    write_jsonl(root, episodes)
    progress = tmp_path / "progress.jsonl"
    done = []
    for index in range(2):
        done.append(
            {
                "index": index,
                "pointer": True,
                "gesture": True,
                "status": True,
                "status_probs": [0.1, 0.2, 0.7],
                "status_label": 1,
            }
        )
    progress.write_text("\n".join(json.dumps(row) for row in done) + "\n")
    metrics = evaluate(
        tmp_path / "no-such-checkpoint",
        root,
        device="cpu",
        progress_path=progress,
    )
    assert metrics["pointer"]["correct"] == 2
    assert metrics["gesture"]["correct"] == 2
    assert metrics["status"]["correct"] == 2
    assert metrics["status"]["total"] == 2
