import functools
import logging
import math
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import mlx.core as mx
import numpy as np
import torch
from dexter_mlx.ane import cache_ready, checkpoint_cache_dir
from dexter_mlx.backbone import (
    CheckpointRows,
    Image,
    MlxBackbone,
    PrefixInputs,
    is_decoder_linear,
    is_vision_program_weight,
    load_backbone_weights,
)
from dexter_mlx.config import VLM_PREFIX
from dexter_mlx.decoder import (
    ANE_CHUNK,
    ANE_INT8_WEIGHTS,
    NeuralEngineDecoder,
    TextShape,
    decoder_cache_spec,
    decoder_program_names,
)
from dexter_mlx.vision import (
    VISION_PART,
    NeuralEngineVision,
    VisionShape,
    vision_cache_spec,
    vision_program_names,
)
from safetensors import safe_open
from torchvision.io import ImageReadMode, decode_jpeg
from transformers import AutoConfig

from dexter_model.config import (
    HEATMAP_NEIGHBOURHOOD_PATCHES,
    IMAGE_KEY,
    VISION_TEMPORAL_PATCH_FRAMES,
)
from dexter_model.episode import (
    SOURCE_SCREEN_WH,
    PixelSize,
    find_stackable_input_frames,
    obs_frame_dt,
)
from dexter_model.inference import (
    HostCopy,
    decode_steps,
    load_checkpoint_stats,
    load_row_preparation,
    preprocess_sample,
    read_outputs,
    require_step_pointer,
    select_outputs,
    validate_pointer_normalization,
)
from dexter_model.policy import (
    GuiVLAConfig,
    HeadReadout,
    HeadsOnly,
    PointerReadout,
    fovea_pixels,
    frame_pixels,
    history_state,
)
from dexter_model.prefix import (
    PrefixLayout,
    Segment,
    build_batch_layout,
    flat_patchify_qwen_vision,
    require_layout_fits,
)
from dexter_server.config import (
    HEAD_MODULES,
    HEAD_PREFIX,
    MLX_CACHE_LIMIT_BYTES,
    PRETRAINED_DIR,
    SEGMENTS,
    WEIGHTS_FILE,
)
from dexter_server.runner import (
    Fire,
    FireResult,
    Runner,
    loadable_checkpoint,
    require_dexter_config,
    require_fire_shapes,
)

log = logging.getLogger(__name__)


def load_heads(config: GuiVLAConfig, hidden: int, weights_file: Path) -> HeadsOnly:
    with safe_open(str(weights_file), framework="pt") as weights:
        state = {
            key.removeprefix(HEAD_PREFIX): weights.get_tensor(key)
            for key in weights.keys()  # noqa: SIM118
            if key.removeprefix(HEAD_PREFIX).startswith(HEAD_MODULES)
        }
    heads = HeadsOnly(config, hidden)
    heads.load_state_dict(state, strict=True)
    heads.float().eval()
    heads.pointer_head.use_fp32()
    return heads


def require_causal_layout(layout: PrefixLayout) -> None:
    if not (layout.pad_masks.all() and layout.att_masks.all()):
        raise ValueError(
            "the MLX decoder runs a plain causal prefix; this layout pads or shares attention blocks"
        )


@dataclass(frozen=True)
class PointerLayout:
    """The pointer head's layout-only inputs for one fire, restricted to its image tokens."""

    image_rows: mx.array
    positions: mx.array
    sizes: mx.array
    crop: mx.array
    low: mx.array
    high: mx.array
    prompt_length: int
    total: int

    @classmethod
    def read(cls, layout: PrefixLayout) -> "PointerLayout":
        image_mask = layout.image_sizes.gt(0).all(-1) & layout.pad_masks
        crop_mask = image_mask & (layout.segment == Segment.FOVEA)
        positions = layout.image_positions.float().masked_fill(
            ~image_mask[..., None], 0
        )
        sizes = layout.image_sizes.float()
        half = sizes / 2
        low = (
            (positions - half)
            .masked_fill(~crop_mask[..., None], float("inf"))
            .amin(1)[0]
        )
        high = (
            (positions + half)
            .masked_fill(~crop_mask[..., None], float("-inf"))
            .amax(1)[0]
        )
        rows = image_mask[0].nonzero()[:, 0]
        prompt_length = int(layout.prompt_lengths[0])
        if (
            layout.pad_masks.shape[0] != 1
            or len(rows) == 0
            or prompt_length == 0
            or bool(crop_mask[0, rows].all())
        ):
            raise ValueError(
                "the pointer head needs one prefix with prompt tokens and full-frame image tokens"
            )
        return cls(
            image_rows=mx.array(rows.numpy().astype(np.int32)),
            positions=mx.array(positions[0, rows].numpy()),
            sizes=mx.array(sizes[0, rows].numpy()),
            crop=mx.array(crop_mask[0, rows].numpy()),
            low=mx.array(low.numpy()),
            high=mx.array(high.numpy()),
            prompt_length=prompt_length,
            total=int(layout.pad_masks.shape[1]),
        )


class GpuPointerHead:
    """PointerHead on the GPU in fp32, plus gathering the status and intent head rows."""

    def __init__(self, heads: HeadsOnly):
        head = heads.pointer_head

        def as_mx(tensor: torch.Tensor) -> mx.array:
            return mx.array(tensor.detach().float().numpy())

        self.query_t, self.query_b = as_mx(head.query.weight.T), as_mx(head.query.bias)
        self.key_t, self.key_b = as_mx(head.key.weight.T), as_mx(head.key.bias)
        self.prompt_t, self.prompt_b = (
            as_mx(head.prompt_query.weight.T),
            as_mx(head.prompt_query.bias),
        )
        mx.eval(
            self.query_t,
            self.query_b,
            self.key_t,
            self.key_b,
            self.prompt_t,
            self.prompt_b,
        )
        self.query_eps = float(head.query_norm.eps)
        self.image_eps = float(head.image_norm.eps)
        self.scale = 1.0 / math.sqrt(head.key.weight.shape[0])
        config = heads.config
        self.counts = {
            "pointer": config.action_token_count,
            "status": config.status_token_count,
            "intent": config.action_token_count,
        }
        self.from_end = {name: heads.head_token_offset[name] for name in self.counts}
        for name, count in self.counts.items():
            from_end = self.from_end[name]
            if count < 1 or from_end < count or from_end > config.head_token_count:
                raise ValueError(
                    f"requested head token {name!r} is absent from the prefix"
                )

    def head_rows(self, total: int) -> list[int]:
        return [
            total - self.from_end[name] + i
            for name, count in self.counts.items()
            for i in range(count)
        ]

    def __call__(
        self, hidden: mx.array, layout: PointerLayout
    ) -> tuple[np.ndarray, np.ndarray]:
        h = hidden[0]
        rows = mx.take(
            h, mx.array(self.head_rows(layout.total), dtype=mx.int32), axis=0
        ).astype(mx.float32)
        pointer = rows[: self.counts["pointer"]].reshape(1, -1)
        query = (
            mx.fast.layer_norm(pointer, None, None, self.query_eps) @ self.query_t
            + self.query_b
        )
        prompt = mx.fast.layer_norm(
            h[: layout.prompt_length].astype(mx.float32), None, None, self.image_eps
        )
        queries = mx.concatenate([query, prompt @ self.prompt_t + self.prompt_b], axis=0)
        images = mx.fast.layer_norm(
            mx.take(h, layout.image_rows, axis=0).astype(mx.float32),
            None,
            None,
            self.image_eps,
        )
        key = mx.concatenate([images, layout.positions], axis=1) @ self.key_t + self.key_b
        heat = mx.logsumexp((queries @ key.T) * self.scale, axis=0)
        xy = global_first_pointer(heat, layout)
        mx.eval(xy, rows)
        return np.array(xy), np.array(rows)


def global_first_pointer(heat: mx.array, layout: PointerLayout) -> mx.array:
    ninf = mx.array(float("-inf"), dtype=mx.float32)
    positions, sizes, crop = layout.positions, layout.sizes, layout.crop
    full = mx.logical_not(crop)
    best = mx.argmax(mx.where(full, heat, ninf))
    centre, size = positions[best], sizes[best]
    covered = mx.all((centre >= layout.low) & (centre < layout.high))
    nearby = crop & mx.all(
        mx.abs(positions - centre) <= HEATMAP_NEIGHBOURHOOD_PATCHES * size, axis=-1
    )
    mask = mx.where(covered & mx.any(nearby), nearby, full)
    local = mx.where(mask, heat, ninf)
    best = mx.argmax(local)
    centre, size = positions[best], sizes[best]
    near = mx.all(
        mx.abs(positions - centre) <= HEATMAP_NEIGHBOURHOOD_PATCHES * size, axis=-1
    )
    same_scale = mx.all(sizes == size, axis=-1)
    weights = mx.softmax(mx.where(near & same_scale & mask, local, ninf))
    return mx.sum(weights[:, None] * positions, axis=0)


def decode_jpeg_chw(data: bytes) -> torch.Tensor:
    try:
        return decode_jpeg(
            torch.frombuffer(bytearray(data), dtype=torch.uint8), mode=ImageReadMode.RGB
        )
    except RuntimeError as error:
        raise ValueError(f"a frame is no JPEG: {error}") from error


class ExactReuse:
    """Small LRU cache for deterministic preprocessing steps keyed on byte-identical inputs."""

    def __init__(self, size: int):
        self.size = size
        self.items: OrderedDict = OrderedDict()

    def __call__(self, key, make):
        if key in self.items:
            self.items.move_to_end(key)
            return self.items[key]
        value = self.items[key] = make()
        if len(self.items) > self.size:
            self.items.popitem(last=False)
        return value


def probe_ane_cache(
    weights_file: Path, tag: str, spec: str, names: list[str]
) -> tuple[Path | None, bool]:
    try:
        cache_dir = checkpoint_cache_dir(weights_file, tag, spec)
    except OSError:
        log.warning("could not initialize Core ML cache %s", tag, exc_info=True)
        return None, False
    return cache_dir, cache_ready(cache_dir, names)


def attach_ane_engines(
    runner: "MlxRunner",
    weights_file: Path,
    vision_cache: Path | None,
    decoder_cache: Path | None,
    *,
    decoder_cached: bool,
) -> None:
    backbone = runner.backbone
    if vision_cache is not None:
        try:
            runner.vision = NeuralEngineVision(backbone.visual, vision_cache)
        except Exception:
            log.warning(
                "Neural Engine vision setup failed; falling back to GPU vision",
                exc_info=True,
            )
            runner.vision = None
            backbone.gpu_vision()
    if decoder_cache is not None:
        try:
            runner.ane_decoder = NeuralEngineDecoder(
                backbone.language, cache_dir=decoder_cache
            )
            if not decoder_cached:
                backbone.release_decoder_linears(weights_file)
        except Exception:
            log.warning(
                "Neural Engine decoder setup failed; falling back to GPU decoder",
                exc_info=True,
            )
            runner.ane_decoder = None
            backbone.gpu_decoder()
    mx.clear_cache()
    if runner.vision is not None or runner.ane_decoder is not None:
        log.info(
            "enabled Apple Neural Engine acceleration (vision=%s, decoder=%s)",
            runner.vision is not None,
            runner.ane_decoder is not None,
        )


@dataclass(frozen=True)
class PreparedFire:
    batch: dict
    layout: PrefixLayout
    inputs: PrefixInputs
    state: torch.Tensor
    pointer: PointerLayout


class MlxRunner(Runner):
    def __init__(
        self,
        preparation,
        backbone: MlxBackbone,
        heads: HeadsOnly,
        config: GuiVLAConfig,
        vision_config,
        action_stats: dict,
        capture_sizes: tuple[PixelSize, ...],
    ):
        super().__init__(
            config,
            preparation.rows.image_pipeline,
            capture_sizes,
            ThreadPoolExecutor(max_workers=1),
        )
        self.rows = preparation.rows
        self.layout_spec = preparation.layout_spec
        self.backbone = backbone
        self.heads = heads
        self.gpu_pointer = GpuPointerHead(heads)
        self.stats = self.rows.stats
        self.vision_config = vision_config
        self.action_stats = action_stats
        self.max_image_pixels = config.effective_max_image_pixels
        self.vision: NeuralEngineVision | None = None
        self.ane_decoder: NeuralEngineDecoder | None = None
        self.decoded = ExactReuse(4)
        self.resized = ExactReuse(4)
        self.foveas = ExactReuse(2)
        self.frame_images = ExactReuse(2)
        self.fovea_images = ExactReuse(2)

    @classmethod
    def load(
        cls, model_dir: Path, dtype: mx.Dtype, capture_sizes: tuple[PixelSize, ...]
    ) -> "MlxRunner":
        weights_file = (model_dir / PRETRAINED_DIR / WEIGHTS_FILE).resolve()
        with loadable_checkpoint(model_dir) as checkpoint_dir:
            pretrained = checkpoint_dir / PRETRAINED_DIR
            config = GuiVLAConfig.from_pretrained(pretrained)
            require_dexter_config(config)
            mx.set_cache_limit(MLX_CACHE_LIMIT_BYTES)
            preparation = load_row_preparation(checkpoint_dir)
            vlm = AutoConfig.from_pretrained(config.vlm_model_name)
            action_stats = load_checkpoint_stats(pretrained)["action"]
            validate_pointer_normalization(config, action_stats)
            text_shape = TextShape.read(vlm.text_config, config.num_vlm_layers)
            vision_shape = VisionShape.read(vlm.vision_config)
            backbone = MlxBackbone(
                text_shape,
                vision_shape,
                config.action_dim,
                config.head_token_count,
            )
            vision_cache = decoder_cache = None
            vision_cached = decoder_cached = False
            mmap_rows = None
            if dtype != mx.float32:
                try:
                    mmap_rows = CheckpointRows(
                        weights_file, VLM_PREFIX + "language_model.embed_tokens.weight"
                    )
                except Exception:
                    log.warning(
                        "could not memory-map embed_tokens; keeping embedding table in GPU memory",
                        exc_info=True,
                    )
                vision_cache, vision_cached = probe_ane_cache(
                    weights_file,
                    f"vision_p{VISION_PART}",
                    vision_cache_spec(),
                    vision_program_names(vision_shape.depth),
                )
                decoder_cache, decoder_cached = probe_ane_cache(
                    weights_file,
                    f"decoder_c{ANE_CHUNK}_i{int(ANE_INT8_WEIGHTS)}",
                    decoder_cache_spec(),
                    decoder_program_names(len(text_shape.layer_types)),
                )
            skip = (
                (
                    lambda name: (mmap_rows is not None and name == "embed_tokens.weight")
                    or (vision_cached and is_vision_program_weight(name))
                    or (decoder_cached and is_decoder_linear(name))
                )
                if dtype != mx.float32
                and (mmap_rows is not None or vision_cached or decoder_cached)
                else None
            )
            load_backbone_weights(backbone, pretrained / WEIGHTS_FILE, dtype, skip=skip)
            if mmap_rows is not None:
                backbone.text_rows = mmap_rows
            if vision_cached:
                backbone.visual.patch_embed.weight = mx.zeros(
                    backbone.visual.patch_embed.weight.shape, dtype=dtype
                )
                backbone.reload_visual_from = weights_file
            if decoder_cached:
                backbone.reload_from = weights_file
            heads = load_heads(
                config, vlm.text_config.hidden_size, pretrained / WEIGHTS_FILE
            )
        log.info("loaded the MLX backbone in %s", dtype)
        runner = cls(
            preparation,
            backbone,
            heads,
            config,
            vlm.vision_config,
            action_stats,
            capture_sizes,
        )
        if dtype != mx.float32:
            attach_ane_engines(
                runner,
                weights_file,
                vision_cache,
                decoder_cache,
                decoder_cached=decoder_cached,
            )
        return runner

    def run(self, fire: Fire) -> FireResult:
        prepared = self.prepare(fire)
        outputs = self.backbone.encode_prefix(
            prepared.inputs, self.vision, self.ane_decoder
        )
        actions, raw, pointer, status = self.read_heads(
            prepared, outputs.embeds, outputs.hidden
        )
        if not np.isfinite(raw).all():
            raise ValueError("the model returned a non-finite chunk")
        return FireResult(
            actions[0], tuple(pointer[0].tolist()), tuple(status[0].tolist())
        )

    def read_fire(self, fire: Fire) -> tuple[list[torch.Tensor], list[torch.Tensor]]:
        require_fire_shapes(fire, self.model_config)
        frames = [
            self.decoded(jpeg, functools.partial(decode_jpeg_chw, jpeg))
            for jpeg in fire.jpegs
        ]
        for frame in frames:
            self.sizes.require(PixelSize(width=frame.shape[2], height=frame.shape[1]))
        return frames, [
            torch.tensor(state, dtype=torch.float32) for state in fire.states
        ]

    def prepare_rows(
        self, fire: Fire, frames: list[torch.Tensor], states: list[torch.Tensor]
    ):
        if len(frames) != VISION_TEMPORAL_PATCH_FRAMES:
            raise ValueError(
                f"a row has {VISION_TEMPORAL_PATCH_FRAMES} input frames, got {len(frames)}"
            )
        order = find_stackable_input_frames(frames)
        jpegs = tuple(fire.jpegs[i] for i in order)
        source = [frames[i] for i in order]
        state = torch.stack(states)
        pipeline = self.rows.image_pipeline
        fovea_key = (jpegs[-1], state[-1, :2].numpy().tobytes())
        resized = [
            self.resized(jpeg, functools.partial(pipeline.resize_uint8, frame[None]))
            for jpeg, frame in zip(jpegs, source, strict=True)
        ]
        inputs = {
            IMAGE_KEY: torch.cat(resized),
            SOURCE_SCREEN_WH: torch.tensor(
                [source[0].shape[-1], source[0].shape[-2]], dtype=torch.float32
            ),
        }
        fovea = self.foveas(
            fovea_key, functools.partial(pipeline.prepare_fovea, source, state)
        )
        if fovea is not None:
            inputs.update(fovea.build_sample())
        sample = {**inputs, "observation.state": state, "task": fire.task}
        batch = preprocess_sample(
            sample, self.rows.preprocessor, self.rows.config.n_history_cursor_states
        )
        return batch, jpegs, fovea_key

    def prepare(self, fire: Fire) -> PreparedFire:
        frames, states = self.read_fire(fire)
        batch, frame_key, fovea_key = self.prepare_rows(fire, frames, states)
        obs_dt = torch.from_numpy(obs_frame_dt([fire.times]))
        layout = build_batch_layout(self.layout_spec, self.stats, batch, obs_dt)
        require_causal_layout(layout)
        state = history_state(self.model_config, batch)
        frame = self.frame_images(
            frame_key,
            lambda: self.patchify(
                *frame_pixels(
                    self.model_config, batch, self.stats, self.max_image_pixels
                )
            ),
        )
        fovea = self.fovea_images(
            fovea_key,
            lambda: self.patchify(*fovea_pixels(self.model_config, batch, self.stats)),
        )
        merge = self.vision_config.spatial_merge_size
        require_layout_fits(
            layout,
            [(frame.height // merge, frame.width // merge)],
            n_states=state.shape[1],
            fovea_grids=[(fovea.height // merge, fovea.width // merge)],
            head_tokens=self.model_config.head_token_count,
        )
        projection = self.model_config.action_coordinates.encode(
            state, batch.get(SOURCE_SCREEN_WH)
        )
        inputs = PrefixInputs(
            token_ids=layout.token_ids.numpy(),
            projection_state=projection.float().numpy(),
            frame=frame,
            fovea=fovea,
            segment=layout.segment.numpy(),
            index=layout.index.numpy(),
            pad_masks=layout.pad_masks.numpy(),
            positions=layout.positions.permute(2, 0, 1).numpy(),
            segments=SEGMENTS,
        )
        return PreparedFire(batch, layout, inputs, state, PointerLayout.read(layout))

    def predict_heads(self, pointer: PointerLayout, hidden: mx.array) -> HeadReadout:
        if hidden.shape[1] != pointer.total:
            raise ValueError("the hidden states do not match the prepared prefix")
        xy, rows = self.gpu_pointer(hidden, pointer)
        rows = torch.from_numpy(rows)
        counts = self.gpu_pointer.counts
        start = counts["pointer"]
        status = self.heads.task_status_head.project(
            rows[start : start + counts["status"]].reshape(1, -1)
        )
        gesture = self.heads.step_expert.project(
            rows[start + counts["status"] :].reshape(1, -1)
        )
        return HeadReadout(PointerReadout(torch.from_numpy(xy)[None]), status, gesture)

    def patchify(self, pixels: torch.Tensor) -> Image:
        vision = self.vision_config
        flat, grid = flat_patchify_qwen_vision(
            pixels.unsqueeze(0),
            vision.patch_size,
            vision.temporal_patch_size,
            vision.spatial_merge_size,
        )
        return Image(flat.float().numpy(), int(grid[0, 1]), int(grid[0, 2]))

    def read_heads(
        self, prepared: PreparedFire, embeds: mx.array, hidden: mx.array
    ):
        batch = prepared.batch
        with torch.inference_mode():
            auxiliary = self.predict_heads(prepared.pointer, hidden)
            require_step_pointer(auxiliary)
            x_t = decode_steps(
                self.heads, auxiliary, prepared.state, batch.get(SOURCE_SCREEN_WH)
            )
            outputs = select_outputs(
                self.model_config, x_t, batch, self.action_stats, auxiliary
            )
        return read_outputs(HostCopy.start(outputs).wait())
