import json
import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import numpy as np
from mlx.utils import tree_flatten, tree_unflatten
from safetensors import safe_open

from dexter_mlx.config import FP32_SUFFIXES, RENAMED, TORCH_HEAD_PREFIXES, VLM_PREFIX
from dexter_mlx.decoder import (
    NeuralEngineDecoder,
    TextDecoder,
    TextShape,
    layer_projections,
    out_projection,
)
from dexter_mlx.vision import NeuralEngineVision, VisionShape, VisionTower

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Image:
    patches: np.ndarray
    height: int
    width: int


@dataclass(frozen=True)
class PrefixInputs:
    token_ids: np.ndarray
    projection_state: np.ndarray
    frame: Image
    fovea: Image | None
    segment: np.ndarray
    index: np.ndarray
    pad_masks: np.ndarray
    positions: np.ndarray
    segments: dict[str, int]


@dataclass(frozen=True)
class PrefixOutputs:
    embeds: mx.array
    hidden: mx.array


class CheckpointRows:
    """Rows of one fp32 safetensors checkpoint tensor through a memory map."""

    def __init__(self, weights_file: Path, key: str):
        with open(weights_file, "rb") as f:
            header_size = struct.unpack("<Q", f.read(8))[0]
            entry = json.loads(f.read(header_size))[key]
        if entry["dtype"] != "F32":
            raise ValueError(f"{key} is {entry['dtype']}, expected F32")
        start, _ = entry["data_offsets"]
        self.table = np.memmap(
            weights_file,
            np.float32,
            "r",
            offset=8 + header_size + start,
            shape=tuple(entry["shape"]),
        )

    def __call__(self, ids: np.ndarray, dtype: mx.Dtype) -> mx.array:
        return mx.array(np.asarray(self.table[ids])).astype(dtype)


class MlxBackbone(nn.Module):
    def __init__(
        self, text: TextShape, vision: VisionShape, state_dim: int, head_tokens: int
    ):
        super().__init__()
        self.embed_tokens = nn.Embedding(1, text.hidden)
        self.state_proj = nn.Linear(state_dim, text.hidden)
        self.head_tokens = nn.Embedding(head_tokens, text.hidden)
        self.visual = VisionTower(vision)
        self.language = TextDecoder(text)

    def encode_prefix(
        self,
        inputs: PrefixInputs,
        vision: NeuralEngineVision | None = None,
        ane_decoder: NeuralEngineDecoder | None = None,
    ) -> PrefixOutputs:
        dtype = self.embed_tokens.weight.dtype
        images = [inputs.frame] + ([inputs.fovea] if inputs.fovea is not None else [])
        towers = None
        if vision is not None and not vision.failed:
            try:
                towers = vision(images)
            except Exception:
                vision.failed = True
                log.warning(
                    "Neural Engine vision failed; disabling it and recomputing on the GPU",
                    exc_info=True,
                )
                towers = None
        if towers is not None and not all(
            mx.isfinite(tower).all().item() for tower in towers
        ):
            log.warning(
                "non-finite Neural Engine vision output; recomputing the towers on the GPU"
            )
            towers = None
        if towers is None:
            towers = [self.encode_image(image) for image in images]
        mx.eval(towers)
        text_rows = getattr(self, "text_rows", None)
        sources = {
            inputs.segments["TEXT"]: text_rows(inputs.token_ids, dtype)
            if text_rows is not None
            else self.embed_tokens(mx.array(inputs.token_ids)),
            inputs.segments["STATE"]: self.state_proj(
                mx.array(inputs.projection_state).astype(dtype)
            ),
        }
        if inputs.fovea is not None:
            sources[inputs.segments["FOVEA"]] = towers[1][None]
        sources[inputs.segments["HEAD"]] = self.head_tokens.weight[None]
        sources[inputs.segments["FRAME"]] = towers[0][None]
        embeds = gather_slots(inputs, sources)
        mx.eval(embeds)
        hidden = None
        if ane_decoder is not None and not ane_decoder.failed:
            try:
                hidden = ane_decoder(embeds, inputs.positions)
            except Exception:
                ane_decoder.failed = True
                log.warning(
                    "Neural Engine decoder failed; disabling it and recomputing on the GPU",
                    exc_info=True,
                )
                hidden = None
            if hidden is not None and not mx.isfinite(hidden).all().item():
                log.warning(
                    "non-finite Neural Engine decoder output; recomputing the decoder on the GPU"
                )
                hidden = None
        if hidden is None:
            hidden = self.gpu_decoder()(embeds, inputs.positions)
        mx.eval(hidden)
        return PrefixOutputs(embeds=embeds, hidden=hidden)

    def release_decoder_linears(self, weights_file: Path) -> None:
        """Drop the GPU copy of decoder linear weights once Core ML holds them; reloaded on fallback."""
        for layer in self.language.layers:
            for linear in (
                *layer_projections(layer).values(),
                out_projection(layer),
                layer.mlp.gate_proj,
                layer.mlp.up_proj,
                layer.mlp.down_proj,
            ):
                linear.weight = mx.zeros((0,), dtype=linear.weight.dtype)
        self.reload_from = weights_file

    def gpu_decoder(self) -> TextDecoder:
        weights_file = getattr(self, "reload_from", None)
        if weights_file is not None:
            log.warning("reloading the GPU decoder's weights for a fallback")
            dtype = self.embed_tokens.weight.dtype
            loaded = {}
            for key, value in mx.load(str(weights_file), format="safetensors").items():
                name = map_checkpoint_key(key)
                if name is not None and name.startswith("language."):
                    loaded[name.removeprefix("language.")] = convert_tensor(
                        name, value, dtype
                    )
            self.language.update(tree_unflatten(list(loaded.items())))
            mx.eval(self.language.parameters())
            self.reload_from = None
        return self.language

    def encode_image(self, image: Image) -> mx.array:
        dtype = self.embed_tokens.weight.dtype
        return self.gpu_vision()(
            mx.array(image.patches).astype(dtype), image.height, image.width
        )

    def gpu_vision(self) -> VisionTower:
        weights_file = getattr(self, "reload_visual_from", None)
        if weights_file is not None:
            log.warning("reloading the GPU vision tower's weights for a fallback")
            dtype = self.embed_tokens.weight.dtype
            loaded = {}
            for key, value in mx.load(str(weights_file), format="safetensors").items():
                name = map_checkpoint_key(key)
                if name is not None and name.startswith("visual."):
                    loaded[name.removeprefix("visual.")] = convert_tensor(
                        name, value, dtype
                    )
            self.visual.update(tree_unflatten(list(loaded.items())))
            mx.eval(self.visual.parameters())
            self.reload_visual_from = None
        return self.visual


def gather_slots(inputs: PrefixInputs, sources: dict[int, mx.array]) -> mx.array:
    starts = np.zeros(max(sources) + 1, dtype=np.int64)
    total = 0
    for segment, source in sources.items():
        starts[segment] = total
        total += source.shape[1]
    dtype = sources[inputs.segments["TEXT"]].dtype
    bank = mx.concatenate([source.astype(dtype) for source in sources.values()], axis=1)
    slots = mx.array(starts[inputs.segment] + inputs.index)
    gathered = mx.take_along_axis(bank, slots[..., None], axis=1)
    return mx.where(
        mx.array(inputs.pad_masks)[..., None], gathered, mx.zeros_like(gathered)
    )


def map_checkpoint_key(key: str) -> str | None:
    if key.startswith(TORCH_HEAD_PREFIXES):
        return None
    if key in RENAMED:
        return RENAMED[key]
    if key.startswith(VLM_PREFIX + "language_model."):
        name = "language." + key.removeprefix(VLM_PREFIX + "language_model.")
        return name.replace("linear_attn.conv1d.weight", "linear_attn.conv_weight")
    if key.startswith(VLM_PREFIX + "visual."):
        return "visual." + key.removeprefix(VLM_PREFIX + "visual.")
    raise ValueError(f"checkpoint tensor {key} has no place in the MLX backbone")


def convert_tensor(name: str, value: mx.array, dtype: mx.Dtype) -> mx.array:
    if name == "visual.patch_embed.weight":
        value = value.reshape(value.shape[0], -1)
    if name.endswith("linear_attn.conv_weight"):
        value = value.transpose(0, 2, 1)
    return value.astype(mx.float32 if name.endswith(FP32_SUFFIXES) else dtype)


def is_decoder_linear(name: str) -> bool:
    return name.startswith("language.layers.") and name.endswith(
        (
            ".in_proj_qkv.weight",
            ".in_proj_z.weight",
            ".in_proj_b.weight",
            ".in_proj_a.weight",
            ".out_proj.weight",
            ".q_proj.weight",
            ".k_proj.weight",
            ".v_proj.weight",
            ".o_proj.weight",
            ".mlp.gate_proj.weight",
            ".mlp.up_proj.weight",
            ".mlp.down_proj.weight",
        )
    )


def is_vision_program_weight(name: str) -> bool:
    return name.startswith(("visual.blocks.", "visual.merger.")) or name in (
        "visual.patch_embed.weight",
        "visual.patch_embed.bias",
    )


def read_backbone_tensors(
    weights_file: Path,
    dtype: mx.Dtype,
    skip: Callable[[str], bool] | None,
) -> dict[str, mx.array]:
    loaded: dict[str, mx.array] = {}
    if skip is None:
        for key, value in mx.load(str(weights_file)).items():
            name = map_checkpoint_key(key)
            if name is not None:
                loaded[name] = convert_tensor(name, value, dtype)
        return loaded
    with safe_open(str(weights_file), framework="pt") as weights:
        for key in weights.keys():  # noqa: SIM118
            name = map_checkpoint_key(key)
            if name is None or skip(name):
                continue
            tensor = weights.get_tensor(key)
            arr = mx.array(
                tensor.float().numpy()
                if tensor.dtype.is_floating_point
                else tensor.numpy()
            )
            loaded[name] = convert_tensor(name, arr, dtype)
    return loaded


def load_backbone_weights(
    model: MlxBackbone,
    weights_file: Path,
    dtype: mx.Dtype,
    *,
    skip: Callable[[str], bool] | None = None,
) -> None:
    expected = {name: value.shape for name, value in tree_flatten(model.parameters())}
    loaded = read_backbone_tensors(weights_file, dtype, skip)
    if "embed_tokens.weight" in loaded:
        expected["embed_tokens.weight"] = loaded["embed_tokens.weight"].shape
    elif skip is not None and skip("embed_tokens.weight"):
        loaded["embed_tokens.weight"] = mx.zeros(
            (0, model.embed_tokens.weight.shape[1]), dtype=dtype
        )
        expected["embed_tokens.weight"] = loaded["embed_tokens.weight"].shape
    if skip is not None:
        expected = {
            name: shape
            for name, shape in expected.items()
            if not skip(name) or name == "embed_tokens.weight"
        }
    missing, unknown = (
        expected.keys() - loaded.keys(),
        loaded.keys() - expected.keys(),
    )
    if missing or unknown:
        raise ValueError(
            f"MLX backbone weights: missing {sorted(missing)}, unknown {sorted(unknown)}"
        )
    wrong = {
        name: (loaded[name].shape, shape)
        for name, shape in expected.items()
        if loaded[name].shape != tuple(shape)
    }
    if wrong:
        raise ValueError(
            f"MLX backbone weights of the wrong shape, loaded vs expected: {wrong}"
        )
    model.update(tree_unflatten(list(loaded.items())))
    mx.eval(model.parameters())
