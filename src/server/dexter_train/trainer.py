import logging
import shutil
from pathlib import Path

import numpy as np
import torch
from PIL import Image
from torch import Tensor

from dexter_model.episode import SOURCE_SCREEN_WH, format_task_prompt, jpeg_to_uint8_chw, split_baked_device
from dexter_model.inference import (
    load_policy_and_preprocessor_for_inference,
    setup_backend,
)
from dexter_model.policy import POINTER_DIM
from dexter_server.config import PRETRAINED_DIR, PROMPT_DEVICE
from dexter_server.runner import loadable_checkpoint
from dexter_train.dataset import Episode, load_episodes
from dexter_train.labels import gesture_from_rows, pointer_target

log = logging.getLogger(__name__)

GRAD_CLIP = 1.0
TASK_PREFIX = "Task: "


def episode_prompt(task: str, source_wh: tuple[int, int]) -> str:
    baked_device, instruction = split_baked_device(task)
    if instruction.startswith(TASK_PREFIX):
        instruction = instruction[len(TASK_PREFIX) :]
    device = baked_device or PROMPT_DEVICE
    return format_task_prompt(instruction, device, source_wh[0], source_wh[1])


def forward_heads(policy, backend, device, episodes_root, episode: Episode):
    frames = [load_frame(episodes_root, name).to(device) for name in episode.frames]
    states = [torch.tensor(row, dtype=torch.float32).to(device) for row in episode.states]
    prepared = backend.prepare_batch(
        [frames],
        [states],
        [episode_prompt(episode.task, episode.source_wh)],
        obs_times_B=[list(episode.times)],
    )
    batch = {key: value.to(device) if isinstance(value, Tensor) else value for key, value in prepared.batch.items()}
    model = policy.model
    images = policy.prepare_images(batch)
    state = policy.prepare_state(batch)
    projection_state = policy.config.action_coordinates.encode(state, batch.get(SOURCE_SCREEN_WH))
    prefix = model.embed_prefix(
        images,
        projection_state,
        prepared.layout,
        fovea_images=policy.prepare_fovea_native(batch),
    )
    hidden = model.encode_prefix(prefix)
    return model.predict_heads(hidden, prefix)


def load_frame(root: Path, relative: str) -> Tensor:
    path = Path(root) / relative
    array = np.array(Image.open(path).convert("RGB"))
    return jpeg_to_uint8_chw(array)


class Trainer:
    def __init__(
        self,
        checkpoint_dir: Path,
        device: str = "cpu",
        lr: float = 1e-5,
        episodes_root: Path | None = None,
    ):
        self.base_dir = Path(checkpoint_dir)
        self.device = torch.device(device)
        with loadable_checkpoint(self.base_dir) as resolved:
            self.policy, preprocessor, stats = load_policy_and_preprocessor_for_inference(resolved, device)
        self.policy.train()
        self.backend = setup_backend(self.policy, preprocessor, stats["action"])
        self.optimizer = torch.optim.AdamW([p for p in self.policy.parameters() if p.requires_grad], lr=lr)
        self.episodes_root = Path(episodes_root) if episodes_root else None

    def training_forward(self, episode: Episode):
        return forward_heads(self.policy, self.backend, self.device, self.episodes_root, episode)

    def loss_terms(self, episode: Episode, heads) -> dict[str, Tensor]:
        if heads.pointer.xy.shape[-1] != POINTER_DIM:
            raise ValueError("the pointer head does not emit an xy pair")
        target = pointer_target(episode.actions).to(self.device)
        pointer = torch.nn.functional.mse_loss(heads.pointer.xy[0], target)
        gesture = torch.nn.functional.cross_entropy(
            heads.gesture,
            torch.tensor(
                [int(gesture_from_rows(episode.actions, held=episode.held))],
                device=self.device,
            ),
        )
        status = torch.nn.functional.cross_entropy(
            heads.status,
            torch.tensor([episode.status], device=self.device),
        )
        return {"pointer": pointer, "gesture": gesture, "status": status}

    def step(self, episode: Episode) -> dict[str, float]:
        heads = self.training_forward(episode)
        terms = self.loss_terms(episode, heads)
        loss = terms["pointer"] + terms["gesture"] + terms["status"]
        self.optimizer.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_([p for p in self.policy.parameters() if p.requires_grad], GRAD_CLIP)
        self.optimizer.step()
        parts = {name: float(value.detach()) for name, value in terms.items()}
        parts["loss"] = float(loss.detach())
        log.info(
            "episode %s: loss %.4f pointer %.4f gesture %.4f status %.4f",
            episode.source or episode.task[:40],
            parts["loss"],
            parts["pointer"],
            parts["gesture"],
            parts["status"],
        )
        return parts

    def save(self, out_dir: Path) -> Path:
        out_dir = Path(out_dir)
        shutil.copytree(self.base_dir, out_dir, dirs_exist_ok=True)
        self.policy.save_pretrained(out_dir / PRETRAINED_DIR)
        log.info("saved fine-tuned checkpoint to %s", out_dir)
        return out_dir


def train(
    checkpoint_dir: Path,
    episodes_root: Path,
    out_dir: Path,
    *,
    steps: int = 100,
    lr: float = 1e-5,
    device: str = "cpu",
    seed: int = 0,
    log_every: int = 10,
) -> dict[str, float]:
    torch.manual_seed(seed)
    episodes = load_episodes(episodes_root)
    trainer = Trainer(checkpoint_dir, device=device, lr=lr, episodes_root=episodes_root)
    history = []
    for step in range(steps):
        episode = episodes[step % len(episodes)]
        history.append(trainer.step(episode))
        if (step + 1) % log_every == 0 or step == steps - 1:
            recent = history[-log_every:]
            means = {key: sum(part[key] for part in recent) / len(recent) for key in recent[0]}
            log.info(
                "step %d/%d mean loss %.4f (pointer %.4f gesture %.4f status %.4f)",
                step + 1,
                steps,
                means["loss"],
                means["pointer"],
                means["gesture"],
                means["status"],
            )
    trainer.save(out_dir)
    final = history[-1]
    log.info("training done: final loss %.4f", final["loss"])
    return final
