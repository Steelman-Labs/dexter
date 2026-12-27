import logging
from pathlib import Path

import torch

from dexter_model.inference import (
    load_policy_and_preprocessor_for_inference,
    setup_backend,
)
from dexter_server.runner import loadable_checkpoint
from dexter_train.dataset import Episode, load_episodes
from dexter_train.labels import gesture_from_rows, pointer_target
from dexter_train.trainer import forward_heads

log = logging.getLogger(__name__)

POINTER_THRESHOLD = 0.05
ECE_BINS = 10
FP_TOLERANCE = 1e-6
METRIC_NAMES = ("pointer", "gesture", "status")


def pointer_correct(pred_xy: torch.Tensor, target_xy: torch.Tensor, threshold: float = POINTER_THRESHOLD) -> bool:
    distance = (pred_xy.float() - target_xy.float().to(pred_xy.device)).norm()
    return bool(distance <= threshold + FP_TOLERANCE)


def expected_calibration(probs: torch.Tensor, labels: torch.Tensor, bins: int = ECE_BINS) -> float:
    probs = probs.detach().float().cpu()
    confidence, prediction = probs.max(dim=-1)
    correct = (prediction == labels).float()
    ece = torch.tensor(0.0)
    for bin_index in range(bins):
        lower = bin_index / bins
        upper = (bin_index + 1) / bins
        in_bin = (confidence > lower) & (confidence <= upper)
        if bool(in_bin.any()):
            weight = in_bin.float().mean()
            gap = (confidence[in_bin].mean() - correct[in_bin].mean()).abs()
            ece = ece + weight * gap
    return float(ece)


class Evaluator:
    def __init__(self, checkpoint_dir: Path, device: str = "cpu"):
        self.device = torch.device(device)
        with loadable_checkpoint(Path(checkpoint_dir)) as resolved:
            self.policy, preprocessor, stats = load_policy_and_preprocessor_for_inference(resolved, device)
        self.policy.eval()
        self.backend = setup_backend(self.policy, preprocessor, stats["action"])
        log.info("evaluator loaded checkpoint %s on %s", checkpoint_dir, device)

    def episode_result(self, root: Path, episode: Episode) -> dict:
        with torch.no_grad():
            heads = forward_heads(self.policy, self.backend, self.device, root, episode)
        target = pointer_target(episode.actions)
        gesture = gesture_from_rows(episode.actions, held=episode.held)
        status_probs = torch.softmax(heads.status, dim=-1)[0]
        return {
            "pointer": pointer_correct(heads.pointer.xy[0], target),
            "gesture": int(heads.gesture[0].argmax()) == int(gesture),
            "status": int(heads.status[0].argmax()) == episode.status,
            "status_probs": status_probs,
            "status_label": episode.status,
        }


def evaluate(
    checkpoint_dir: Path,
    episodes_root: Path,
    device: str = "cpu",
    pointer_threshold: float = POINTER_THRESHOLD,
) -> dict:
    root = Path(episodes_root)
    episodes = load_episodes(root)
    evaluator = Evaluator(checkpoint_dir, device)
    correct = {name: 0 for name in METRIC_NAMES}
    status_probs_rows = []
    status_labels = []
    for episode in episodes:
        result = evaluator.episode_result(root, episode)
        for name in METRIC_NAMES:
            correct[name] += int(result[name])
        status_probs_rows.append(result["status_probs"])
        status_labels.append(result["status_label"])
        log.info(
            "episode %s: pointer %s gesture %s status %s",
            episode.source or episode.task[:40],
            result["pointer"],
            result["gesture"],
            result["status"],
        )
    metrics = {}
    for name in METRIC_NAMES:
        metrics[name] = {
            "correct": correct[name],
            "total": len(episodes),
            "accuracy": correct[name] / len(episodes),
        }
    metrics["pointer"]["threshold"] = pointer_threshold
    metrics["status"]["ece"] = expected_calibration(torch.stack(status_probs_rows), torch.tensor(status_labels))
    log.info(
        "evaluation done: pointer %.3f gesture %.3f status %.3f ece %.4f",
        metrics["pointer"]["accuracy"],
        metrics["gesture"]["accuracy"],
        metrics["status"]["accuracy"],
        metrics["status"]["ece"],
    )
    return metrics
