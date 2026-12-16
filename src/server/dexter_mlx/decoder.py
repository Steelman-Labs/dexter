import functools
import inspect
import math
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import coremltools as ct
import mlx.core as mx
import mlx.nn as nn
import numpy as np
from coremltools.converters.mil import Builder as mb

from dexter_mlx.ane import (
    NeuralEngineCall,
    as_f32,
    build_programs_parallel,
    gpu_then_call,
    metal_kernel,
    surface_fp16_buffer,
)
from dexter_mlx.config import (
    DEFAULT_MROPE_SECTION,
    FULL_ATTENTION,
    L2_EPS,
    LINEAR_ATTENTION,
    MROPE_OFFSETS,
    MROPE_ROWS,
    POSITION_AXES,
    SIMD_WIDTH,
)
from dexter_mlx.gated_delta import (
    ROWS_PER_SIMDGROUP,
    build_rowgroups_kernel,
    gated_delta_rule,
)

ANE_CHUNK = 384
ANE_CHUNKS = 3
ANE_INT8_WEIGHTS = True
PROJECTION_SHIFT = 8
MLP_GATE_SHIFT = 8
MLP_UP_SHIFT = 6
MLP_DOWN_SHIFT = 4
MLP_OUT_SCALE = 2.0 ** -(MLP_UP_SHIFT + MLP_DOWN_SHIFT)

DECODER_FILL_SOURCE = """
    uint t = thread_position_in_grid.x;
    uint c = thread_position_in_grid.y;
    if (t >= S) return;
    device half* out = const_cast<device half*>(buf);
    out[c * S + t] = static_cast<half>(src[t * C + c]);
    if (t == 0 && c == 0) done[0] = 1;
"""

GATED_PRE_SOURCE = """
    uint lx = thread_position_in_threadgroup.x;
    uint ly = thread_position_in_threadgroup.y;
    uint t0 = threadgroup_position_in_grid.x * 32;
    uint g = threadgroup_position_in_grid.y;
    uint kind = g / H;
    uint h = g % H;
    uint c0 = kind * H * D + h * D;
    threadgroup float act_t[D][33];
    threadgroup float inv_t[32];
    uint t = t0 + lx;
    if (t < S) {
        for (uint d = ly; d < D; d += 8) {
            uint c = c0 + d;
            float s = 0.0f;
            for (uint j = 0; j < KW; ++j) {
                int src = int(t) + int(j) - int(KW - 1);
                float xv = src >= 0 ? static_cast<float>(raw[c * S + uint(src)]) : tail[c * (KW - 1) + uint(src + int(KW - 1))];
                s += conv_w[c * KW + j] * xv;
            }
            act_t[d][lx] = s / (1.0f + metal::exp(-s));
        }
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (ly == 0 && t < S) {
        float ss = 0.0f;
        for (uint d = 0; d < D; ++d) {
            float act = act_t[d][lx];
            ss += act * act;
        }
        inv_t[lx] = kind < 2 ? metal::rsqrt(ss + __L2_EPS__) * (kind == 0 ? __QUERY_SCALE__ : 1.0f) : 1.0f;
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    device half* out = kind == 0 ? q : (kind == 1 ? k : v);
    for (uint e = ly * 32 + lx; e < 32 * D; e += 256) {
        uint i = e / D;
        uint d = e % D;
        uint tt = t0 + i;
        if (tt >= S) break;
        out[(tt * H + h) * D + d] = static_cast<half>(act_t[d][i] * inv_t[i]);
    }
    if (kind == 0 && ly == 1 && t < S) {
        float av = static_cast<float>(a[h * S + t]) + dt_bias[h];
        float sp = av > 20.0f ? av : metal::log(1.0f + metal::exp(av));
        decay[t * H + h] = metal::exp(neg_a[h] * sp);
        float bv = static_cast<float>(b[h * S + t]);
        beta[t * H + h] = 1.0f / (1.0f + metal::exp(-bv));
    }
"""

GATED_POST_SOURCE = """
    uint lx = thread_position_in_threadgroup.x;
    uint ly = thread_position_in_threadgroup.y;
    uint t0 = threadgroup_position_in_grid.x * 32;
    uint h = threadgroup_position_in_grid.y;
    threadgroup float y_t[32][D + 1];
    threadgroup float inv_t[32];
    for (uint e = ly * 32 + lx; e < 32 * D; e += 256) {
        uint i = e / D;
        uint d = e % D;
        uint tt = t0 + i;
        if (tt >= S) break;
        y_t[i][d] = static_cast<float>(y_in[(tt * H + h) * D + d]);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    uint t = t0 + lx;
    if (ly == 0 && t < S) {
        float ss = 0.0f;
        for (uint d = 0; d < D; ++d) {
            float v = y_t[lx][d];
            ss += v * v;
        }
        inv_t[lx] = metal::rsqrt(ss / float(D) + __EPS__);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (t < S) {
        device half* out = const_cast<device half*>(buf);
        float inv = inv_t[lx];
        for (uint d = ly; d < D; d += 8) {
            uint c = h * D + d;
            float zv = static_cast<float>(z[c * S + t]);
            float v = y_t[lx][d] * inv * norm_w[d];
            out[c * S + t] = static_cast<half>(v * zv / (1.0f + metal::exp(-zv)));
        }
    }
    if (t0 == 0 && h == 0 && lx == 0 && ly == 0) done[0] = 1;
"""

FULL_PRE_SOURCE = """
    uint lx = thread_position_in_threadgroup.x;
    uint ly = thread_position_in_threadgroup.y;
    uint t0 = threadgroup_position_in_grid.x * 32;
    uint g = threadgroup_position_in_grid.y;
    threadgroup half tile[D][34];
    threadgroup float inv_t[32];
    bool is_v = g >= HQ + HKV;
    bool is_q = g < HQ;
    uint h = is_q ? g : (is_v ? g - HQ - HKV : g - HQ);
    const device half* src = is_q ? q_raw + h * 2 * D * S : (is_v ? v_raw + h * D * S : k_raw + h * D * S);
    uint t = t0 + lx;
    if (t < S) {
        for (uint d = ly; d < D; d += 8) tile[d][lx] = src[d * S + t];
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    if (is_v) {
        for (uint e = ly * 32 + lx; e < 32 * D; e += 256) {
            uint i = e / D;
            uint d = e % D;
            if (t0 + i >= S) break;
            v_out[(h * S + t0 + i) * D + d] = tile[d][i];
        }
        return;
    }
    const device float* w = is_q ? q_w : k_w;
    if (ly == 0 && t < S) {
        float ss = 0.0f;
        for (uint d = 0; d < D; ++d) {
            float v = static_cast<float>(tile[d][lx]);
            ss += v * v;
        }
        inv_t[lx] = metal::rsqrt(ss / float(D) + __EPS__);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    device half* out = is_q ? q_out : k_out;
    constexpr uint HALF = R / 2;
    for (uint e = ly * 32 + lx; e < 32 * D; e += 256) {
        uint i = e / D;
        uint d = e % D;
        uint tt = t0 + i;
        if (tt >= S) break;
        float inv = inv_t[i];
        float a = static_cast<float>(tile[d][i]) * inv * (1.0f + w[d]);
        if (d < R) {
            uint p = d < HALF ? d + HALF : d - HALF;
            float ap = static_cast<float>(tile[p][i]) * inv * (1.0f + w[p]);
            float rot = d < HALF ? -ap : ap;
            out[(h * S + tt) * D + d] = static_cast<half>(a * cos_t[tt * R + d] + rot * sin_t[tt * R + d]);
        } else {
            out[(h * S + tt) * D + d] = static_cast<half>(a);
        }
    }
"""

FULL_POST_SOURCE = """
    uint lx = thread_position_in_threadgroup.x;
    uint ly = thread_position_in_threadgroup.y;
    uint t0 = threadgroup_position_in_grid.x * 32;
    uint h = threadgroup_position_in_grid.y;
    threadgroup half tile[32][D + 2];
    for (uint e = ly * 32 + lx; e < 32 * D; e += 256) {
        uint i = e / D;
        uint d = e % D;
        if (t0 + i >= S) break;
        tile[i][d] = attn[(h * S + t0 + i) * D + d];
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    uint t = t0 + lx;
    if (t < S) {
        device half* y = const_cast<device half*>(buf);
        for (uint d = ly; d < D; d += 8) {
            float o = static_cast<float>(tile[lx][d]);
            float gv = static_cast<float>(q_raw[(h * 2 * D + D + d) * S + t]);
            y[(h * D + d) * S + t] = static_cast<half>(o / (1.0f + metal::exp(-gv)));
        }
    }
    if (t0 == 0 && h == 0 && lx == 0 && ly == 0) done[0] = 1;
"""


@functools.cache
def build_decoder_fill_kernel():
    return metal_kernel(
        "dexter_decoder_fill", DECODER_FILL_SOURCE, ["src", "buf"], ["done"]
    )


@functools.cache
def build_gated_pre_kernel(l2_eps: float, query_scale: float):
    return metal_kernel(
        "dexter_gated_pre",
        GATED_PRE_SOURCE,
        ["raw", "tail", "conv_w", "a", "b", "neg_a", "dt_bias"],
        ["q", "k", "v", "decay", "beta"],
        l2_eps=l2_eps,
        query_scale=query_scale,
    )


@functools.cache
def build_gated_post_kernel(eps: float):
    return metal_kernel(
        "dexter_gated_post",
        GATED_POST_SOURCE,
        ["y_in", "z", "norm_w", "buf"],
        ["done"],
        eps=eps,
    )


@functools.cache
def build_full_pre_kernel(eps: float):
    return metal_kernel(
        "dexter_full_pre",
        FULL_PRE_SOURCE,
        ["q_raw", "k_raw", "v_raw", "cos_t", "sin_t", "q_w", "k_w"],
        ["q_out", "k_out", "v_out"],
        eps=eps,
    )


@functools.cache
def build_full_post_kernel():
    return metal_kernel(
        "dexter_full_post", FULL_POST_SOURCE, ["attn", "q_raw", "buf"], ["done"]
    )


@dataclass(frozen=True)
class TextShape:
    hidden: int
    intermediate: int
    layer_types: tuple[str, ...]
    heads: int
    kv_heads: int
    head_dim: int
    rotary_dim: int
    rope_theta: float
    mrope_section: tuple[int, int, int]
    linear_key_heads: int
    linear_value_heads: int
    linear_key_dim: int
    linear_value_dim: int
    conv_kernel: int
    eps: float

    @classmethod
    def read(cls, text_config, num_layers: int) -> "TextShape":
        rope = text_config.rope_parameters
        return cls(
            hidden=text_config.hidden_size,
            intermediate=text_config.intermediate_size,
            layer_types=tuple(text_config.layer_types)[
                : num_layers if num_layers > 0 else None
            ],
            heads=text_config.num_attention_heads,
            kv_heads=text_config.num_key_value_heads,
            head_dim=text_config.head_dim,
            rotary_dim=int(
                text_config.head_dim * rope.get("partial_rotary_factor", 1.0)
            ),
            rope_theta=float(rope["rope_theta"]),
            mrope_section=tuple(rope.get("mrope_section", DEFAULT_MROPE_SECTION)),
            linear_key_heads=text_config.linear_num_key_heads,
            linear_value_heads=text_config.linear_num_value_heads,
            linear_key_dim=text_config.linear_key_head_dim,
            linear_value_dim=text_config.linear_value_head_dim,
            conv_kernel=text_config.linear_conv_kernel_dim,
            eps=text_config.rms_norm_eps,
        )


def centred_rms_norm(x: mx.array, weight: mx.array, eps: float) -> mx.array:
    return mx.fast.rms_norm(
        x.astype(mx.float32), 1.0 + weight.astype(mx.float32), eps
    ).astype(x.dtype)


def rotate_half(x: mx.array) -> mx.array:
    half = x.shape[-1] // 2
    return mx.concatenate([-x[..., half:], x[..., :half]], axis=-1)


def text_rotary_tables(
    shape: TextShape, positions: np.ndarray
) -> tuple[mx.array, mx.array]:
    if positions.ndim != POSITION_AXES or positions.shape[0] != MROPE_ROWS:
        raise ValueError(f"m-RoPE positions are (3, B, L), got {positions.shape}")
    exponents = (
        np.arange(0, shape.rotary_dim, 2, dtype=np.int64).astype(np.float32)
        / shape.rotary_dim
    )
    inverse = (1.0 / (np.float32(shape.rope_theta) ** exponents)).astype(np.float32)
    freqs = positions.astype(np.float32)[..., None] * inverse
    interleaved = freqs[0].copy()
    for row, offset in enumerate(MROPE_OFFSETS, start=1):
        span = slice(offset, shape.mrope_section[row] * 3, 3)
        interleaved[..., span] = freqs[row][..., span]
    emb = np.concatenate([interleaved, interleaved], axis=-1)
    return mx.array(np.cos(emb)), mx.array(np.sin(emb))


class FullAttention(nn.Module):
    def __init__(self, shape: TextShape):
        super().__init__()
        self.shape = shape
        self.q_proj = nn.Linear(shape.hidden, shape.heads * shape.head_dim * 2, bias=False)
        self.k_proj = nn.Linear(shape.hidden, shape.kv_heads * shape.head_dim, bias=False)
        self.v_proj = nn.Linear(shape.hidden, shape.kv_heads * shape.head_dim, bias=False)
        self.o_proj = nn.Linear(shape.heads * shape.head_dim, shape.hidden, bias=False)
        self.q_norm = nn.RMSNorm(shape.head_dim)
        self.k_norm = nn.RMSNorm(shape.head_dim)

    def __call__(self, x: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
        shape = self.shape
        batch, length, _ = x.shape
        projected = self.q_proj(x).reshape(batch, length, shape.heads, 2 * shape.head_dim)
        query, gate = projected[..., : shape.head_dim], projected[..., shape.head_dim :]
        query = centred_rms_norm(query, self.q_norm.weight, shape.eps).transpose(0, 2, 1, 3)
        key = self.k_proj(x).reshape(batch, length, shape.kv_heads, shape.head_dim)
        key = centred_rms_norm(key, self.k_norm.weight, shape.eps).transpose(0, 2, 1, 3)
        value = (
            self.v_proj(x)
            .reshape(batch, length, shape.kv_heads, shape.head_dim)
            .transpose(0, 2, 1, 3)
        )
        query, key = self.rotate(query, cos, sin), self.rotate(key, cos, sin)
        out = mx.fast.scaled_dot_product_attention(
            query, key, value, scale=shape.head_dim**-0.5, mask="causal"
        )
        out = out.transpose(0, 2, 1, 3).reshape(batch, length, -1)
        return self.o_proj(out * mx.sigmoid(gate.reshape(batch, length, -1)))

    def rotate(self, states: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
        rotary = self.shape.rotary_dim
        turned, kept = states[..., :rotary], states[..., rotary:]
        cos, sin = cos[:, None].astype(states.dtype), sin[:, None].astype(states.dtype)
        return mx.concatenate(
            [turned * cos + rotate_half(turned) * sin, kept], axis=-1
        )


class GatedNorm(nn.Module):
    def __init__(self, dim: int, eps: float):
        super().__init__()
        self.weight = mx.ones((dim,))
        self.eps = eps

    def __call__(self, x: mx.array, gate: mx.array) -> mx.array:
        normed = mx.fast.rms_norm(x.astype(mx.float32), None, self.eps).astype(x.dtype)
        scaled = self.weight.astype(mx.float32) * normed.astype(mx.float32)
        return (scaled * nn.silu(gate.astype(mx.float32))).astype(x.dtype)


class GatedDeltaNet(nn.Module):
    def __init__(self, shape: TextShape):
        super().__init__()
        self.shape = shape
        self.key_width = shape.linear_key_heads * shape.linear_key_dim
        self.value_width = shape.linear_value_heads * shape.linear_value_dim
        conv_width = 2 * self.key_width + self.value_width
        self.in_proj_qkv = nn.Linear(shape.hidden, conv_width, bias=False)
        self.in_proj_z = nn.Linear(shape.hidden, self.value_width, bias=False)
        self.in_proj_b = nn.Linear(shape.hidden, shape.linear_value_heads, bias=False)
        self.in_proj_a = nn.Linear(shape.hidden, shape.linear_value_heads, bias=False)
        self.conv_weight = mx.zeros((conv_width, shape.conv_kernel, 1))
        self.A_log = mx.zeros((shape.linear_value_heads,))
        self.dt_bias = mx.ones((shape.linear_value_heads,))
        self.norm = GatedNorm(shape.linear_value_dim, shape.eps)
        self.out_proj = nn.Linear(self.value_width, shape.hidden, bias=False)

    def __call__(self, x: mx.array) -> mx.array:
        shape = self.shape
        batch, length, _ = x.shape
        mixed = self.in_proj_qkv(x)
        padded = mx.pad(mixed, [(0, 0), (shape.conv_kernel - 1, 0), (0, 0)])
        mixed = nn.silu(
            mx.conv1d(padded, self.conv_weight.astype(mixed.dtype), groups=mixed.shape[-1])
        )
        query = mixed[..., : self.key_width].reshape(
            batch, length, shape.linear_key_heads, shape.linear_key_dim
        )
        key = mixed[..., self.key_width : 2 * self.key_width].reshape(
            batch, length, shape.linear_key_heads, shape.linear_key_dim
        )
        value = mixed[..., 2 * self.key_width :].reshape(
            batch, length, shape.linear_value_heads, shape.linear_value_dim
        )
        beta = mx.sigmoid(self.in_proj_b(x).astype(mx.float32))
        softplus = nn.softplus(
            self.in_proj_a(x).astype(mx.float32) + self.dt_bias.astype(mx.float32)
        )
        log_decay = -mx.exp(self.A_log.astype(mx.float32)) * softplus
        state = mx.zeros(
            (batch, shape.linear_value_heads, shape.linear_value_dim, shape.linear_key_dim)
        )
        out, _ = gated_delta_rule(query, key, value, log_decay, beta, state)
        z = self.in_proj_z(x).reshape(
            batch, length, shape.linear_value_heads, shape.linear_value_dim
        )
        out = self.norm(out.astype(x.dtype), z).reshape(batch, length, self.value_width)
        return self.out_proj(out)


class Mlp(nn.Module):
    def __init__(self, hidden: int, intermediate: int):
        super().__init__()
        self.gate_proj = nn.Linear(hidden, intermediate, bias=False)
        self.up_proj = nn.Linear(hidden, intermediate, bias=False)
        self.down_proj = nn.Linear(intermediate, hidden, bias=False)

    def __call__(self, x: mx.array) -> mx.array:
        return self.down_proj(nn.silu(self.gate_proj(x)) * self.up_proj(x))


class DecoderLayer(nn.Module):
    def __init__(self, shape: TextShape, layer_type: str):
        super().__init__()
        self.shape = shape
        self.layer_type = layer_type
        if layer_type == FULL_ATTENTION:
            self.self_attn = FullAttention(shape)
        elif layer_type == LINEAR_ATTENTION:
            self.linear_attn = GatedDeltaNet(shape)
        else:
            raise ValueError(f"unknown Qwen3.5 layer type {layer_type!r}")
        self.input_layernorm = nn.RMSNorm(shape.hidden)
        self.post_attention_layernorm = nn.RMSNorm(shape.hidden)
        self.mlp = Mlp(shape.hidden, shape.intermediate)

    def __call__(self, x: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
        normed = centred_rms_norm(x, self.input_layernorm.weight, self.shape.eps)
        if self.layer_type == FULL_ATTENTION:
            mixed = x + self.self_attn(normed, cos, sin)
        else:
            mixed = x + self.linear_attn(normed)
        return mixed + self.mlp(
            centred_rms_norm(mixed, self.post_attention_layernorm.weight, self.shape.eps)
        )


class TextDecoder(nn.Module):
    def __init__(self, shape: TextShape):
        super().__init__()
        self.shape = shape
        self.layers = [
            DecoderLayer(shape, layer_type) for layer_type in shape.layer_types
        ]
        self.norm = nn.RMSNorm(shape.hidden)

    def __call__(self, embeds: mx.array, positions: np.ndarray) -> mx.array:
        cos, sin = text_rotary_tables(self.shape, positions)
        hidden = embeds
        for layer in self.layers:
            hidden = layer(hidden, cos, sin)
        return centred_rms_norm(hidden, self.norm.weight, self.shape.eps)


def ane_weight(linear: nn.Linear, shift: int) -> np.ndarray:
    return (as_f32(linear.weight) * 2.0**shift).astype(np.float16)[:, :, None, None]


def ane_project(x, linear: nn.Linear, shift: int = PROJECTION_SHIFT):
    return mb.mul(
        x=mb.conv(x=x, weight=ane_weight(linear, shift)), y=np.float16(2.0**-shift)
    )


def ane_rms_norm(x, weight: mx.array, channels: int):
    # reduce_l2_norm accumulates wider than fp16 on the Neural Engine (verified without overflow past sum(x^2) = 3.7e6).
    norm = mb.reduce_l2_norm(x=x, axes=[1], keep_dims=True)
    return mb.mul(
        x=mb.real_div(x=x, y=norm),
        y=(np.sqrt(channels) * (1.0 + as_f32(weight))).astype(np.float16)[
            None, :, None, None
        ],
    )


def ane_mlp(u, mlp: Mlp):
    g = ane_project(u, mlp.gate_proj, MLP_GATE_SHIFT)
    h = mb.mul(
        x=mb.silu(x=g),
        y=mb.conv(x=u, weight=ane_weight(mlp.up_proj, MLP_UP_SHIFT)),
    )
    return mb.mul(
        x=mb.conv(x=h, weight=ane_weight(mlp.down_proj, MLP_DOWN_SHIFT)),
        y=np.float16(MLP_OUT_SCALE),
    )


def decoder_cache_spec() -> str:
    """Signature of the MIL graph and constants baked into compiled decoder programs."""
    sources = "".join(
        inspect.getsource(fn)
        for fn in (
            ane_weight,
            ane_project,
            ane_rms_norm,
            ane_mlp,
            layer_projections,
            out_projection,
            NeuralEngineDecoder.build_programs,
        )
    )
    return (
        f"chunk={ANE_CHUNK}|int8={int(ANE_INT8_WEIGHTS)}"
        f"|shifts={PROJECTION_SHIFT},{MLP_GATE_SHIFT},{MLP_UP_SHIFT},{MLP_DOWN_SHIFT}"
        f"|{sources}"
    )


def layer_projections(layer: DecoderLayer) -> dict[str, nn.Linear]:
    if layer.layer_type == LINEAR_ATTENTION:
        gd = layer.linear_attn
        return {
            "qkv": gd.in_proj_qkv,
            "z": gd.in_proj_z,
            "b": gd.in_proj_b,
            "a": gd.in_proj_a,
        }
    fa = layer.self_attn
    return {"q": fa.q_proj, "k": fa.k_proj, "v": fa.v_proj}


def out_projection(layer: DecoderLayer) -> nn.Linear:
    return (
        layer.linear_attn.out_proj
        if layer.layer_type == LINEAR_ATTENTION
        else layer.self_attn.o_proj
    )


def decoder_program_names(num_layers: int) -> list[str]:
    return ["pre", *(f"post{i}" for i in range(num_layers))]


@dataclass(frozen=True)
class DecoderMemo:
    x: mx.array
    cos: mx.array
    sin: mx.array
    out: mx.array
    boundary: list


class NeuralEngineDecoder:
    def __init__(
        self,
        decoder: TextDecoder,
        chunk: int = ANE_CHUNK,
        chunks: int = ANE_CHUNKS,
        cache_dir: Path | None = None,
    ):
        self.shape = decoder.shape
        self.final_norm = 1.0 + decoder.norm.weight.astype(mx.float32)
        mx.eval(self.final_norm)
        self.chunk, self.chunks = chunk, chunks
        if cache_dir is None:
            self.scratch = tempfile.TemporaryDirectory(prefix="dexter_ane_decoder_")
            directory = Path(self.scratch.name)
        else:
            self.scratch = None
            directory = cache_dir
        programs = self.build_programs(decoder.layers, directory)
        self.names = [tuple(layer_projections(layer)) for layer in decoder.layers]
        self.calls, self.shared = [], []
        for _ in range(chunks):
            shared = {}
            for program in programs.values():
                for name, shape in {**program.inputs, **program.outputs}.items():
                    if name not in ("x", "x_out") and name not in shared:
                        shared[name] = surface_fp16_buffer(shape)
                    elif name not in ("x", "x_out") and shared[name][1].shape != shape:
                        raise ValueError(
                            f"Neural Engine buffer {name} changes shape across layers"
                        )
            even = surface_fp16_buffer(programs["pre"].inputs["x"])
            odd = surface_fp16_buffer(programs["pre"].inputs["x"])
            self.shared.append(shared)
            calls = {"pre": NeuralEngineCall(programs["pre"], {**shared, "x": even})}
            for index in range(len(decoder.layers)):
                source, target = (even, odd) if index % 2 == 0 else (odd, even)
                calls[index] = NeuralEngineCall(
                    programs[index], {**shared, "x": source, "x_out": target}
                )
            self.calls.append(calls)
        self.pools = [
            ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"dexter-ane{c}")
            for c in range(chunks)
        ]
        self.memo: DecoderMemo | None = None
        self.failed = False
        self.mixers = [
            self.gated_mixer(layer.linear_attn)
            if layer.layer_type == LINEAR_ATTENTION
            else self.full_mixer(layer.self_attn)
            for layer in decoder.layers
        ]
        for call in self.calls[0].values():
            call.run()

    def build_programs(self, layers: list, directory: Path) -> dict:
        shape, S = self.shape, self.chunk
        hidden = shape.hidden
        fp16 = ct.converters.mil.mil.types.fp16

        def widths(layer) -> dict[str, tuple[int, ...]]:
            return {
                name: (1, linear.weight.shape[0], 1, S)
                for name, linear in layer_projections(layer).items()
            }

        def start(x, layer) -> list:
            normed = ane_rms_norm(x, layer.input_layernorm.weight, hidden)
            return [
                mb.identity(x=ane_project(normed, linear), name=name)
                for name, linear in layer_projections(layer).items()
            ]

        first = layers[0]

        def build_pre():
            @mb.program(
                input_specs=[mb.TensorSpec(shape=(1, hidden, 1, S), dtype=fp16)],
                opset_version=ct.target.macOS15,
            )
            def pre(x):
                return tuple(start(x, first))

            return pre

        specs = [
            (
                "pre",
                "pre",
                build_pre,
                {"x": (1, hidden, 1, S)},
                widths(first),
                ANE_INT8_WEIGHTS,
            )
        ]
        for index, layer in enumerate(layers):
            following = layers[index + 1] if index + 1 < len(layers) else None
            out_proj = out_projection(layer)
            y_shape = (1, out_proj.weight.shape[1], 1, S)

            def make_post(cur=layer, nxt=following, proj=out_proj, ys=y_shape):
                @mb.program(
                    input_specs=[
                        mb.TensorSpec(shape=(1, hidden, 1, S), dtype=fp16),
                        mb.TensorSpec(shape=ys, dtype=fp16),
                    ],
                    opset_version=ct.target.macOS15,
                )
                def post(x, y):
                    mixed = mb.add(x=x, y=ane_project(y, proj))
                    normed = ane_rms_norm(
                        mixed, cur.post_attention_layernorm.weight, hidden
                    )
                    x_out = mb.add(x=mixed, y=ane_mlp(normed, cur.mlp))
                    return tuple(
                        [mb.identity(x=x_out, name="x_out")]
                        + (start(x_out, nxt) if nxt is not None else [])
                    )

                return post

            outputs = {
                "x_out": (1, hidden, 1, S),
                **(widths(following) if following is not None else {}),
            }
            specs.append(
                (
                    index,
                    f"post{index}",
                    make_post,
                    {"x": (1, hidden, 1, S), "y": y_shape},
                    outputs,
                    ANE_INT8_WEIGHTS,
                )
            )
        return build_programs_parallel(specs, directory)

    def gated_mixer(self, gd: GatedDeltaNet):
        shape, S = gd.shape, self.chunk
        H, D, KW = shape.linear_value_heads, shape.linear_value_dim, shape.conv_kernel
        if (
            shape.linear_key_heads != H
            or shape.linear_key_dim != D
            or D % ROWS_PER_SIMDGROUP
            or D % (4 * SIMD_WIDTH // ROWS_PER_SIMDGROUP)
        ):
            raise ValueError(
                "the Neural Engine decoder's gated-delta kernels expect equal key and value heads"
            )
        conv_w = gd.conv_weight.astype(mx.float32)[:, :, 0]
        neg_a = -mx.exp(gd.A_log.astype(mx.float32))
        dt_bias = gd.dt_bias.astype(mx.float32)
        norm_w = gd.norm.weight.astype(mx.float32)
        mx.eval(conv_w, neg_a, dt_bias, norm_w)
        pre = build_gated_pre_kernel(L2_EPS, 1.0 / math.sqrt(D))
        post = build_gated_post_kernel(shape.eps)
        scan = build_rowgroups_kernel()
        conv_width = conv_w.shape[0]

        zero = (mx.zeros((conv_width, KW - 1)), mx.zeros((1, H, D, D)))
        mx.eval(zero)

        def initial():
            return zero

        def mix(proj: dict, carry, _cos, _sin, buf):
            tail, state = carry if carry is not None else initial()
            raw = proj["qkv"]
            q, k, v, decay, beta = pre(
                inputs=[raw, tail, conv_w, proj["a"], proj["b"], neg_a, dt_bias],
                template=[("S", S), ("H", H), ("D", D), ("KW", KW)],
                grid=(32 * ((S + 31) // 32), 8 * 3 * H, 1),
                threadgroup=(32, 8, 1),
                output_shapes=[(1, S, H, D)] * 3 + [(1, S, H)] * 2,
                output_dtypes=[mx.float16] * 3 + [mx.float32] * 2,
            )
            y, state = scan(
                inputs=[q, k, v, decay, beta, state, S],
                template=[
                    ("Hk", H),
                    ("Hv", H),
                    ("Dk", D),
                    ("Dv", D),
                    ("ROWS", ROWS_PER_SIMDGROUP),
                ],
                grid=(SIMD_WIDTH, D // ROWS_PER_SIMDGROUP, H),
                threadgroup=(SIMD_WIDTH, 4, 1),
                output_shapes=[(1, S, H, D), state.shape],
                output_dtypes=[mx.float16, mx.float32],
            )
            [done] = post(
                inputs=[y, proj["z"], norm_w, buf],
                template=[("S", S), ("H", H), ("D", D)],
                grid=(32 * ((S + 31) // 32), 8 * H, 1),
                threadgroup=(32, 8, 1),
                output_shapes=[(1,)],
                output_dtypes=[mx.int32],
            )
            return done, (raw[:, S - (KW - 1) :].astype(mx.float32), state)

        return mix

    def full_mixer(self, fa: FullAttention):
        shape, S = fa.shape, self.chunk
        HQ, HKV, D = shape.heads, shape.kv_heads, shape.head_dim
        q_w = fa.q_norm.weight.astype(mx.float32)
        k_w = fa.k_norm.weight.astype(mx.float32)
        mx.eval(q_w, k_w)
        pre = build_full_pre_kernel(shape.eps)
        post = build_full_post_kernel()

        def mix(proj: dict, carry, cos, sin, buf):
            query, key, value = pre(
                inputs=[proj["q"], proj["k"], proj["v"], cos, sin, q_w, k_w],
                template=[
                    ("S", S),
                    ("HQ", HQ),
                    ("HKV", HKV),
                    ("D", D),
                    ("R", cos.shape[-1]),
                ],
                grid=(32 * ((S + 31) // 32), 8 * (HQ + 2 * HKV), 1),
                threadgroup=(32, 8, 1),
                output_shapes=[(1, HQ, S, D), (1, HKV, S, D), (1, HKV, S, D)],
                output_dtypes=[mx.float16] * 3,
            )
            if carry is not None:
                key = mx.concatenate([carry[0], key], axis=2)
                value = mx.concatenate([carry[1], value], axis=2)
            attn = mx.fast.scaled_dot_product_attention(
                query, key, value, scale=D**-0.5, mask="causal"
            )
            [done] = post(
                inputs=[attn, proj["q"], buf],
                template=[("S", S), ("HQ", HQ), ("D", D)],
                grid=(32 * ((S + 31) // 32), 8 * HQ, 1),
                threadgroup=(32, 8, 1),
                output_shapes=[(1,)],
                output_dtypes=[mx.int32],
            )
            return done, (key, value)

        return mix

    def reused_chunks(
        self, memo: DecoderMemo | None, x: mx.array, cos: mx.array, sin: mx.array
    ) -> int:
        if memo is None:
            return 0
        S, n = self.chunk, self.chunks
        now = [np.asarray(a).view(np.uint16) for a in (x, cos, sin)]
        then = [np.asarray(a).view(np.uint16) for a in (memo.x, memo.cos, memo.sin)]
        kept = 0
        while kept < n and all(
            np.array_equal(
                a[kept * S : (kept + 1) * S], b[kept * S : (kept + 1) * S]
            )
            for a, b in zip(now, then, strict=True)
        ):
            kept += 1
        return kept

    def run_live_chunks(
        self,
        live: range,
        x: mx.array,
        cos: mx.array,
        sin: mx.array,
        carries: list,
    ) -> tuple[list, list[mx.array]]:
        S, n = self.chunk, self.chunks
        last = len(self.names) - 1
        fill = build_decoder_fill_kernel()
        pending = {}
        after = {c: [None] * len(self.names) for c in live if c < n - 1}
        try:
            for c in live:
                call = self.calls[c]["pre"]
                [done] = fill(
                    inputs=[x[c * S : (c + 1) * S], call.buffers["x"][2]],
                    template=[("S", S), ("C", self.shape.hidden)],
                    grid=(S, self.shape.hidden, 1),
                    threadgroup=(256, 1, 1),
                    output_shapes=[(1,)],
                    output_dtypes=[mx.int32],
                )
                mx.eval(done)
                pending[c] = self.pools[c].submit(call.run)
            for index, names in enumerate(self.names):
                for c in live:
                    pending[c].result()
                    call = self.calls[c][index]
                    shared = self.shared[c]
                    proj = {
                        name: shared[name][2].reshape(shared[name][2].shape[1], S)
                        for name in names
                    }
                    done, carry = self.mixers[index](
                        proj,
                        carries[index],
                        cos[c * S : (c + 1) * S],
                        sin[c * S : (c + 1) * S],
                        call.buffers["y"][2],
                    )
                    if c < n - 1:
                        carries[index] = after[c][index] = carry
                        mx.async_eval(done, carry)
                    else:
                        carries[index] = None
                        mx.async_eval(done)
                    del carry
                    pending[c] = self.pools[c].submit(gpu_then_call, done, call)
            for future in pending.values():
                future.result()
        finally:
            for future in pending.values():
                future.exception()
        new_boundary = [after[c] for c in live if c < n - 1]
        new_parts = [
            self.calls[c][last].buffers["x_out"][2].reshape(self.shape.hidden, S).T
            for c in live
        ]
        return new_boundary, new_parts

    def __call__(self, embeds: mx.array, positions: np.ndarray) -> mx.array | None:
        batch, total, _ = embeds.shape
        S, n = self.chunk, self.chunks
        if batch != 1 or total > n * S:
            return None
        cos, sin = text_rotary_tables(self.shape, positions)
        cos = mx.pad(cos[0], [(0, n * S - total), (0, 0)])
        sin = mx.pad(sin[0], [(0, n * S - total), (0, 0)])
        x = mx.concatenate(
            [
                embeds[0].astype(mx.float16),
                mx.ones((n * S - total, self.shape.hidden), mx.float16),
            ]
        )
        mx.eval(x, cos, sin)
        memo = self.memo
        self.memo = None
        kept = self.reused_chunks(memo, x, cos, sin)
        boundary = list(memo.boundary[:kept]) if kept else []
        if kept < n:
            carries = (
                list(memo.boundary[kept - 1]) if kept else [None] * len(self.names)
            )
            new_boundary, new_parts = self.run_live_chunks(
                range(kept, n), x, cos, sin, carries
            )
            boundary += new_boundary
            parts = ([memo.out[: kept * S]] if kept else []) + new_parts
            out = mx.concatenate(parts)
            mx.eval(out)
        else:
            out = memo.out
        self.memo = DecoderMemo(x, cos, sin, out, boundary)
        return mx.fast.rms_norm(
            out[:total].astype(mx.float32)[None], self.final_norm, self.shape.eps
        )
