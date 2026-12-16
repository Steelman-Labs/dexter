import functools
import inspect
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import coremltools as ct
import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch
from coremltools.converters.mil import Builder as mb
from Quartz import CoreVideo

from dexter_mlx.ane import (
    NeuralEngineCall,
    as_f32,
    build_programs_parallel,
    metal_kernel,
    mlx_fp16_parts,
    run_calls,
    surface_fp16_buffer,
    surface_fp16_parts,
)
from dexter_mlx.config import LAYER_NORM_EPS, ROTARY_THETA, SIMD_WIDTH

VISION_PART = 992
VISION_PARTS = 2
VISION_KEYS = 16
VISION_WM, VISION_TQ = 4, 2
VISION_QUERIES = VISION_WM * VISION_TQ * 8
SIMDGROUP_HEADER = "#include <metal_simdgroup_matrix>\nusing namespace metal;\n"

VISION_FILL_SOURCE = """
    uint lid = thread_position_in_threadgroup.x;
    uint t0 = threadgroup_position_in_grid.x * 32;
    uint c0 = threadgroup_position_in_grid.y * 64;
    threadgroup half tile[64][32 + 4];
    for (uint j = 0; j < 2; ++j) {
        uint idx = lid + 256 * j;
        uint tt = idx / 16, c4 = (idx % 16) * 4;
        uint t = t0 + tt;
        float4 x = t < SR ? *(const device float4*)(patches + t * P + c0 + c4) : float4(0.0f);
        tile[c4][tt] = static_cast<half>(x.x); tile[c4 + 1][tt] = static_cast<half>(x.y);
        tile[c4 + 2][tt] = static_cast<half>(x.z); tile[c4 + 3][tt] = static_cast<half>(x.w);
    }
    threadgroup_barrier(mem_flags::mem_threadgroup);
    device half* out = const_cast<device half*>(t0 / SH == 0 ? buf0 : buf1) + c0 * SH + t0 % SH;
    for (uint j = 0; j < 2; ++j) {
        uint idx = lid + 256 * j;
        uint c = idx / 8, tq = (idx % 8) * 4;
        *(device half4*)(out + c * SH + tq) = half4(tile[c][tq], tile[c][tq + 1], tile[c][tq + 2], tile[c][tq + 3]);
    }
    if (lid == 0 && t0 == 0 && c0 == 0) done[0] = 1;
"""

VISION_KROT_SOURCE = """
    uint t = thread_position_in_grid.x * 4;
    uint g = thread_position_in_grid.y;
    if (t >= SRP) return;
    uint h = g / (D / 2), dp = g % (D / 2);
    device half* dst = kr + (h * D + dp) * SRP + t;
    if (t >= SR) {
        *(device half4*)dst = half4(0.0h);
        *(device half4*)(dst + (D / 2) * SRP) = half4(0.0h);
        return;
    }
    const device half* src = (t / SH == 0 ? qkv0 : qkv1) + (NH * D + h * D + dp) * SH + t % SH;
    float4 a = float4(*(const device half4*)src);
    float4 b = float4(*(const device half4*)(src + (D / 2) * SH));
    float4 c = *(const device float4*)(cos_t + dp * SR + t);
    float4 s = *(const device float4*)(sin_t + dp * SR + t);
    float4 rot_a = -b;
    *(device half4*)dst = half4(a * c + rot_a * s);
    *(device half4*)(dst + (D / 2) * SRP) = half4(b * c + a * s);
"""

VISION_ATTN_SOURCE = """
    #define UNROLL _Pragma("clang loop unroll(full)")
    constexpr int BQ = WM * TQ * 8;
    constexpr int NT = WM * 32;
    constexpr int LDQ = D + 8;
    constexpr int LDK = BK + 8;
    constexpr int LDV = D + 8;
    constexpr int C = NH * D;
    constexpr int TD = D / 8;
    constexpr int TK = BK / 8;
    const int lane = int(thread_index_in_simdgroup);
    const int sg = int(simdgroup_index_in_threadgroup);
    const int lid = int(thread_position_in_threadgroup.x);
    const int h = int(threadgroup_position_in_grid.y);
    const int q0 = Q0 + int(threadgroup_position_in_grid.x) * BQ;
    device half* out0 = const_cast<device half*>(buf0);
    device half* out1 = const_cast<device half*>(buf1);
    if (lid == 0 && q0 == Q0 && h == 0) done[0] = 1;
    if (q0 >= SR) {
        for (int idx = lid; idx < D * (BQ / 4); idx += NT) {
            int d = idx / (BQ / 4), t = q0 + (idx % (BQ / 4)) * 4;
            *(device half4*)((t / SH == 0 ? out0 : out1) + (h * D + d) * SH + t % SH) = half4(0.0h);
        }
        return;
    }
    constexpr int KV_HALVES = D * LDK + BK * LDV;
    constexpr int Q_HALVES = BQ * LDQ;
    threadgroup half smem[KV_HALVES > Q_HALVES ? KV_HALVES : Q_HALVES];
    threadgroup half* Qs = smem;
    threadgroup half* Ks = smem;
    threadgroup half* Vs = smem + D * LDK;
    for (int idx = lid; idx < BQ * (D / 2); idx += NT) {
        int tt = idx % BQ, dp = idx / BQ;
        int t = metal::min(q0 + tt, SR - 1);
        const device half* src = (t / SH == 0 ? qkv0 : qkv1) + (h * D + dp) * SH + t % SH;
        float a = float(src[0]);
        float b = float(src[(D / 2) * SH]);
        float c = cos_t[dp * SR + t];
        float s = sin_t[dp * SR + t];
        float rot_a = -b;
        Qs[tt * LDQ + dp] = half(a * c + rot_a * s);
        Qs[tt * LDQ + dp + D / 2] = half(b * c + a * s);
    }
    const int qid = lane / 4;
    const int fm = (qid & 4) + ((lane / 2) % 4);
    const int fn = (qid & 2) * 2 + (lane % 2) * 2;
    threadgroup_barrier(mem_flags::mem_threadgroup);
    typedef vec<float, 2> frag;
    frag Qf[TQ][TD];
    UNROLL for (int i = 0; i < TQ; ++i) {
        UNROLL for (int dd = 0; dd < TD; ++dd) {
            Qf[i][dd] = frag(*(const threadgroup half2*)(Qs + (sg * TQ * 8 + i * 8 + fm) * LDQ + dd * 8 + fn));
        }
    }
    frag O[TQ][TD];
    float max_score[TQ], sum_score[TQ];
    UNROLL for (int i = 0; i < TQ; ++i) {
        max_score[i] = -FLT_MAX;
        sum_score[i] = 0.0f;
        UNROLL for (int dd = 0; dd < TD; ++dd) O[i][dd] = frag(0.0f);
    }
    const float scale = __SCALE__ * M_LOG2E_F;
    const int NKB = (SR + BK - 1) / BK;
    constexpr int KL = D * (BK / 4) / NT;
    half4 kreg[KL], vreg[KL];
    UNROLL for (int l = 0; l < KL; ++l) {
        int idx = lid + l * NT, d = idx / (BK / 4), c4 = (idx % (BK / 4)) * 4;
        kreg[l] = *(const device half4*)(kr + (h * D + d) * SRP + c4);
        half4 v = *(const device half4*)(qkv0 + (2 * C + h * D + d) * SH + c4);
        if (c4 + 4 > SR) {
            UNROLL for (int e = 0; e < 4; ++e) { if (c4 + e >= SR) v[e] = 0.0h; }
        }
        vreg[l] = v;
    }
    for (int kb = 0; kb < NKB; ++kb) {
        const int k0 = kb * BK;
        threadgroup_barrier(mem_flags::mem_threadgroup);
        UNROLL for (int l = 0; l < KL; ++l) {
            int idx = lid + l * NT, d = idx / (BK / 4), c4 = (idx % (BK / 4)) * 4;
            *(threadgroup half4*)(Ks + d * LDK + c4) = kreg[l];
            Vs[(c4 + 0) * LDV + d] = vreg[l][0];
            Vs[(c4 + 1) * LDV + d] = vreg[l][1];
            Vs[(c4 + 2) * LDV + d] = vreg[l][2];
            Vs[(c4 + 3) * LDV + d] = vreg[l][3];
        }
        threadgroup_barrier(mem_flags::mem_threadgroup);
        if (kb + 1 < NKB) {
            const int k1 = k0 + BK;
            UNROLL for (int l = 0; l < KL; ++l) {
                int idx = lid + l * NT, d = idx / (BK / 4), c4 = (idx % (BK / 4)) * 4;
                kreg[l] = *(const device half4*)(kr + (h * D + d) * SRP + k1 + c4);
                half4 v = *(const device half4*)((k1 / SH == 0 ? qkv0 : qkv1) + (2 * C + h * D + d) * SH + k1 % SH + c4);
                if (k1 + c4 + 4 > SR) {
                    UNROLL for (int e = 0; e < 4; ++e) { if (k1 + c4 + e >= SR) v[e] = 0.0h; }
                }
                vreg[l] = v;
            }
        }
        frag S[TQ][TK];
        UNROLL for (int i = 0; i < TQ; ++i) {
            UNROLL for (int j = 0; j < TK; ++j) S[i][j] = frag(0.0f);
        }
        UNROLL for (int dd = 0; dd < TD; ++dd) {
            simdgroup_matrix<float, 8, 8> qm[TQ];
            UNROLL for (int i = 0; i < TQ; ++i) reinterpret_cast<thread frag&>(qm[i].thread_elements()) = Qf[i][dd];
            UNROLL for (int j = 0; j < TK; ++j) {
                simdgroup_matrix<float, 8, 8> km;
                reinterpret_cast<thread frag&>(km.thread_elements()) = frag(*(const threadgroup half2*)(Ks + (dd * 8 + fm) * LDK + j * 8 + fn));
                UNROLL for (int i = 0; i < TQ; ++i) {
                    simdgroup_matrix<float, 8, 8> sm;
                    reinterpret_cast<thread frag&>(sm.thread_elements()) = S[i][j];
                    simdgroup_multiply_accumulate(sm, qm[i], km, sm);
                    S[i][j] = reinterpret_cast<thread frag&>(sm.thread_elements());
                }
            }
        }
        UNROLL for (int i = 0; i < TQ; ++i) {
            UNROLL for (int j = 0; j < TK; ++j) {
                S[i][j] *= scale;
                if (k0 + BK > SR) {
                    if (k0 + j * 8 + fn >= SR) S[i][j][0] = -FLT_MAX;
                    if (k0 + j * 8 + fn + 1 >= SR) S[i][j][1] = -FLT_MAX;
                }
            }
            float new_max = max_score[i];
            UNROLL for (int j = 0; j < TK; ++j) {
                float thr = metal::max(S[i][j][0], S[i][j][1]);
                float qgr = metal::max(thr, simd_shuffle_xor(thr, ushort(1)));
                float sgr = metal::max(qgr, simd_shuffle_xor(qgr, ushort(8)));
                new_max = metal::max(new_max, sgr);
            }
            UNROLL for (int j = 0; j < TK; ++j) {
                S[i][j][0] = fast::exp2(S[i][j][0] - new_max);
                S[i][j][1] = fast::exp2(S[i][j][1] - new_max);
            }
            float factor = fast::exp2(max_score[i] - new_max);
            max_score[i] = new_max;
            float sum_tmp = 0.0f;
            UNROLL for (int j = 0; j < TK; ++j) {
                float thr = S[i][j][0] + S[i][j][1];
                float qgr = thr + simd_shuffle_xor(thr, ushort(1));
                float sgr = qgr + simd_shuffle_xor(qgr, ushort(8));
                sum_tmp = sum_tmp + sgr;
            }
            sum_score[i] = sum_score[i] * factor + sum_tmp;
            UNROLL for (int dd = 0; dd < TD; ++dd) O[i][dd] *= factor;
        }
        UNROLL for (int dd = 0; dd < TD; ++dd) {
            simdgroup_matrix<float, 8, 8> om[TQ];
            UNROLL for (int i = 0; i < TQ; ++i) reinterpret_cast<thread frag&>(om[i].thread_elements()) = O[i][dd];
            UNROLL for (int j = 0; j < TK; ++j) {
                simdgroup_matrix<float, 8, 8> vm;
                reinterpret_cast<thread frag&>(vm.thread_elements()) = frag(*(const threadgroup half2*)(Vs + (j * 8 + fm) * LDV + dd * 8 + fn));
                UNROLL for (int i = 0; i < TQ; ++i) {
                    simdgroup_matrix<float, 8, 8> pm;
                    reinterpret_cast<thread frag&>(pm.thread_elements()) = S[i][j];
                    simdgroup_multiply_accumulate(om[i], pm, vm, om[i]);
                }
            }
            UNROLL for (int i = 0; i < TQ; ++i) O[i][dd] = reinterpret_cast<thread frag&>(om[i].thread_elements());
        }
    }
    UNROLL for (int i = 0; i < TQ; ++i) {
        const int t = q0 + sg * TQ * 8 + i * 8 + fm;
        const bool dead = t >= SR;
        device half* dst = (t / SH == 0 ? out0 : out1) + (h * D + fn) * SH + t % SH;
        UNROLL for (int dd = 0; dd < TD; ++dd) {
            float o0 = O[i][dd][0] / sum_score[i];
            float o1 = O[i][dd][1] / sum_score[i];
            dst[(dd * 8) * SH] = dead ? 0.0h : half(o0);
            dst[(dd * 8 + 1) * SH] = dead ? 0.0h : half(o1);
        }
    }
"""


@functools.cache
def build_vision_kernels(scale: float):
    return (
        metal_kernel(
            "dexter_vision_fill", VISION_FILL_SOURCE, ["patches", "buf0", "buf1"], ["done"]
        ),
        metal_kernel(
            "dexter_vision_krot",
            VISION_KROT_SOURCE,
            ["qkv0", "qkv1", "cos_t", "sin_t"],
            ["kr"],
        ),
        metal_kernel(
            "dexter_vision_attn",
            VISION_ATTN_SOURCE,
            ["qkv0", "qkv1", "kr", "cos_t", "sin_t", "buf0", "buf1"],
            ["done"],
            header=SIMDGROUP_HEADER,
            scale=scale,
        ),
    )


@dataclass(frozen=True)
class VisionShape:
    depth: int
    hidden: int
    intermediate: int
    heads: int
    patch: int
    temporal_patch: int
    merge: int
    out_hidden: int
    position_side: int
    in_channels: int

    @classmethod
    def read(cls, vision_config) -> "VisionShape":
        side = int(vision_config.num_position_embeddings**0.5)
        return cls(
            depth=vision_config.depth,
            hidden=vision_config.hidden_size,
            intermediate=vision_config.intermediate_size,
            heads=vision_config.num_heads,
            patch=vision_config.patch_size,
            temporal_patch=vision_config.temporal_patch_size,
            merge=vision_config.spatial_merge_size,
            out_hidden=vision_config.out_hidden_size,
            position_side=side,
            in_channels=vision_config.in_channels,
        )


@dataclass(frozen=True)
class GridTables:
    indices: mx.array
    weights: mx.array
    cos: mx.array
    sin: mx.array


def interpolation_table(
    shape: VisionShape, height: int, width: int
) -> tuple[np.ndarray, np.ndarray]:
    side = shape.position_side
    rows = torch.linspace(0, side - 1, height)
    cols = torch.linspace(0, side - 1, width)
    rows_floor, cols_floor = rows.int(), cols.int()
    rows_ceil = (rows_floor + 1).clip(max=side - 1)
    cols_ceil = (cols_floor + 1).clip(max=side - 1)
    dh, dw = rows - rows_floor, cols - cols_floor
    base, base_ceil = rows_floor * side, rows_ceil * side
    indices = [
        (base[:, None] + cols_floor[None]).flatten(),
        (base[:, None] + cols_ceil[None]).flatten(),
        (base_ceil[:, None] + cols_floor[None]).flatten(),
        (base_ceil[:, None] + cols_ceil[None]).flatten(),
    ]
    weights = [
        ((1 - dh)[:, None] * (1 - dw)[None]).flatten(),
        ((1 - dh)[:, None] * dw[None]).flatten(),
        (dh[:, None] * (1 - dw)[None]).flatten(),
        (dh[:, None] * dw[None]).flatten(),
    ]
    return torch.stack(indices).numpy(), torch.stack(weights).numpy()


def merge_order(
    shape: VisionShape, height: int, width: int, values: np.ndarray
) -> np.ndarray:
    m = shape.merge
    grid = values.reshape(*values.shape[:-1], height // m, m, width // m, m)
    axes = tuple(range(values.ndim - 1))
    return grid.transpose(*axes, -4, -2, -3, -1).reshape(*values.shape[:-1], -1)


def rotary_positions(shape: VisionShape, height: int, width: int) -> np.ndarray:
    rows = np.repeat(np.arange(height)[:, None], width, axis=1)
    cols = np.repeat(np.arange(width)[None], height, axis=0)
    coords = np.stack([rows, cols]).reshape(2, -1)
    return merge_order(shape, height, width, coords).T


def build_grid_tables(shape: VisionShape, height: int, width: int) -> GridTables:
    indices, weights = interpolation_table(shape, height, width)
    head_dim = shape.hidden // shape.heads
    rotary_dim = head_dim // 2
    inverse = 1.0 / (
        ROTARY_THETA ** (np.arange(0, rotary_dim, 2, dtype=np.float32) / rotary_dim)
    )
    table = np.outer(
        np.arange(max(height, width), dtype=np.float32), inverse.astype(np.float32)
    )
    positions = rotary_positions(shape, height, width)
    rotary = table[positions].reshape(len(positions), -1)
    emb = np.concatenate([rotary, rotary], axis=-1).astype(np.float32)
    return GridTables(
        indices=mx.array(merge_order(shape, height, width, indices)),
        weights=mx.array(merge_order(shape, height, width, weights)),
        cos=mx.array(np.cos(emb)),
        sin=mx.array(np.sin(emb)),
    )


def rotate_half(x: mx.array) -> mx.array:
    half = x.shape[-1] // 2
    return mx.concatenate([-x[..., half:], x[..., :half]], axis=-1)


class VisionAttention(nn.Module):
    def __init__(self, shape: VisionShape):
        super().__init__()
        self.heads = shape.heads
        self.qkv = nn.Linear(shape.hidden, 3 * shape.hidden)
        self.proj = nn.Linear(shape.hidden, shape.hidden)

    def __call__(self, x: mx.array, tables: GridTables) -> mx.array:
        length = x.shape[0]
        qkv = self.qkv(x).reshape(length, 3, self.heads, -1)
        query, key, value = qkv[:, 0], qkv[:, 1], qkv[:, 2]
        cos, sin = tables.cos[:, None], tables.sin[:, None]
        query = (
            query.astype(mx.float32) * cos + rotate_half(query.astype(mx.float32)) * sin
        ).astype(x.dtype)
        key = (
            key.astype(mx.float32) * cos + rotate_half(key.astype(mx.float32)) * sin
        ).astype(x.dtype)
        query, key, value = (
            state.transpose(1, 0, 2)[None] for state in (query, key, value)
        )
        out = mx.fast.scaled_dot_product_attention(
            query, key, value, scale=query.shape[-1] ** -0.5
        )
        return self.proj(out[0].transpose(1, 0, 2).reshape(length, -1))


class VisionMlp(nn.Module):
    def __init__(self, shape: VisionShape):
        super().__init__()
        self.linear_fc1 = nn.Linear(shape.hidden, shape.intermediate)
        self.linear_fc2 = nn.Linear(shape.intermediate, shape.hidden)

    def __call__(self, x: mx.array) -> mx.array:
        return self.linear_fc2(nn.gelu_approx(self.linear_fc1(x)))


class VisionBlock(nn.Module):
    def __init__(self, shape: VisionShape):
        super().__init__()
        self.norm1 = nn.LayerNorm(shape.hidden, eps=LAYER_NORM_EPS)
        self.norm2 = nn.LayerNorm(shape.hidden, eps=LAYER_NORM_EPS)
        self.attn = VisionAttention(shape)
        self.mlp = VisionMlp(shape)

    def __call__(self, x: mx.array, tables: GridTables) -> mx.array:
        x = x + self.attn(self.norm1(x), tables)
        return x + self.mlp(self.norm2(x))


class PatchMerger(nn.Module):
    def __init__(self, shape: VisionShape):
        super().__init__()
        merged = shape.hidden * shape.merge**2
        self.norm = nn.LayerNorm(shape.hidden, eps=LAYER_NORM_EPS)
        self.linear_fc1 = nn.Linear(merged, merged)
        self.linear_fc2 = nn.Linear(merged, shape.out_hidden)
        self.merged = merged

    def __call__(self, x: mx.array) -> mx.array:
        x = self.norm(x).reshape(-1, self.merged)
        return self.linear_fc2(nn.gelu(self.linear_fc1(x)))


class VisionTower(nn.Module):
    def __init__(self, shape: VisionShape):
        super().__init__()
        self.shape = shape
        patch_values = shape.in_channels * shape.temporal_patch * shape.patch**2
        self.patch_embed = nn.Linear(patch_values, shape.hidden)
        self.pos_embed = nn.Embedding(shape.position_side**2, shape.hidden)
        self.blocks = [VisionBlock(shape) for _ in range(shape.depth)]
        self.merger = PatchMerger(shape)
        self.tables: dict[tuple[int, int], GridTables] = {}

    def __call__(self, flat_patches: mx.array, height: int, width: int) -> mx.array:
        if flat_patches.shape[0] != height * width:
            raise ValueError(
                f"{flat_patches.shape[0]} patches do not fill a {height}x{width} grid"
            )
        tables = self.grid_tables(height, width)
        hidden = self.patch_embed(flat_patches.astype(self.patch_embed.weight.dtype))
        table = self.pos_embed.weight
        positions = (
            table[tables.indices] * tables.weights[..., None].astype(table.dtype)
        ).sum(axis=0)
        hidden = hidden + positions
        for block in self.blocks:
            hidden = block(hidden, tables)
        return self.merger(hidden)

    def grid_tables(self, height: int, width: int) -> GridTables:
        if (height, width) not in self.tables:
            self.tables[(height, width)] = build_grid_tables(self.shape, height, width)
        return self.tables[(height, width)]


def vision_linear(x, linear: nn.Linear):
    return mb.conv(
        x=x,
        weight=as_f32(linear.weight).astype(np.float16)[:, :, None, None],
        bias=as_f32(linear.bias).astype(np.float16),
    )


def vision_layer_norm(x, norm: nn.LayerNorm):
    return mb.layer_norm(
        x=x,
        axes=[1],
        gamma=as_f32(norm.weight).astype(np.float16),
        beta=as_f32(norm.bias).astype(np.float16),
        epsilon=np.float16(LAYER_NORM_EPS),
    )


def vision_gelu(x):
    return mb.gelu(x=x, mode="TANH_APPROXIMATION")


def vision_merger(x, merger: PatchMerger, merge: int):
    C = merger.norm.weight.shape[0]
    fc1 = as_f32(merger.linear_fc1.weight)
    weight = (
        fc1.reshape(fc1.shape[0], merge, C)
        .transpose(0, 2, 1)[:, :, None, :]
        .astype(np.float16)
    )
    h = mb.conv(
        x=vision_layer_norm(x, merger.norm),
        weight=weight,
        bias=as_f32(merger.linear_fc1.bias).astype(np.float16),
        strides=[1, merge],
        pad_type="valid",
    )
    return vision_linear(mb.gelu(x=h, mode="EXACT"), merger.linear_fc2)


def vision_cache_spec() -> str:
    """Signature of the MIL graph and constants baked into compiled vision programs."""
    sources = "".join(
        inspect.getsource(fn)
        for fn in (
            vision_linear,
            vision_layer_norm,
            vision_gelu,
            vision_merger,
            VisionPrograms.__init__,
        )
    )
    return f"part={VISION_PART}|eps={LAYER_NORM_EPS}|{sources}"


def vision_program_names(depth: int) -> list[str]:
    return ["vision_pre", *(f"vision_post{i}" for i in range(depth))]


class VisionPrograms:
    """Neural Engine programs over VISION_PART tokens shared by both frame and fovea streams."""

    def __init__(self, vt: VisionTower, directory: Path):
        fp16 = ct.converters.mil.mil.types.fp16
        C, P, S = vt.shape.hidden, vt.patch_embed.weight.shape[1], VISION_PART
        blocks = vt.blocks
        hidden, qkv = (1, C, 1, S), (1, 3 * C, 1, S)
        merge = vt.shape.merge**2
        if S % merge:
            raise ValueError("a vision part must hold whole merge windows")
        merged = (1, vt.merger.linear_fc2.weight.shape[0], 1, S // merge)
        self.merged = merged

        def build_pre():
            @mb.program(
                input_specs=[
                    mb.TensorSpec(shape=(1, P, 1, S), dtype=fp16),
                    mb.TensorSpec(shape=hidden, dtype=fp16),
                ],
                opset_version=ct.target.macOS15,
            )
            def pre(patches, pos):
                x = mb.add(x=vision_linear(patches, vt.patch_embed), y=pos)
                return mb.identity(x=x, name="x_out"), mb.identity(
                    x=vision_linear(
                        vision_layer_norm(x, blocks[0].norm1), blocks[0].attn.qkv
                    ),
                    name="qkv",
                )

            return pre

        specs = [
            (
                "pre",
                "vision_pre",
                build_pre,
                {"patches": (1, P, 1, S), "pos": hidden},
                {"x_out": hidden, "qkv": qkv},
                False,
            )
        ]
        for index, block in enumerate(blocks):
            following = blocks[index + 1] if index + 1 < len(blocks) else None

            def make_post(blk=block, nxt=following):
                @mb.program(
                    input_specs=[
                        mb.TensorSpec(shape=hidden, dtype=fp16),
                        mb.TensorSpec(shape=hidden, dtype=fp16),
                    ],
                    opset_version=ct.target.macOS15,
                )
                def post(x, a):
                    x = mb.add(x=x, y=vision_linear(a, blk.attn.proj))
                    h = vision_gelu(
                        vision_linear(vision_layer_norm(x, blk.norm2), blk.mlp.linear_fc1)
                    )
                    x = mb.add(x=x, y=vision_linear(h, blk.mlp.linear_fc2))
                    if nxt is None:
                        return mb.identity(
                            x=vision_merger(x, vt.merger, merge), name="merged"
                        )
                    return (
                        mb.identity(x=x, name="x_out"),
                        mb.identity(
                            x=vision_linear(
                                vision_layer_norm(x, nxt.norm1), nxt.attn.qkv
                            ),
                            name="qkv",
                        ),
                    )

                return post

            outputs = (
                {"x_out": hidden, "qkv": qkv}
                if following is not None
                else {"merged": merged}
            )
            specs.append(
                (
                    index,
                    f"vision_post{index}",
                    make_post,
                    {"x": hidden, "a": hidden},
                    outputs,
                    False,
                )
            )
        built = build_programs_parallel(specs, directory)
        self.pre = built["pre"]
        self.posts = [built[i] for i in range(len(blocks))]


class VisionStream:
    """One image's IOSurface buffers (VISION_PARTS parts) and the shared programs bound to each part."""

    def __init__(self, programs: VisionPrograms, vt: VisionTower, *, warmup: bool = True):
        C, P, S, n = (
            vt.shape.hidden,
            vt.patch_embed.weight.shape[1],
            VISION_PART,
            VISION_PARTS,
        )
        self.programs = programs
        self.length = n * S
        if n != VISION_PARTS:
            raise ValueError("the vision kernels take two parts per image")
        patches, self.patches = surface_fp16_parts(n, (1, P, 1, S))
        qkv, qkv_arrays = surface_fp16_parts(n, (1, 3 * C, 1, S))
        qkv_next, qkv_next_arrays = surface_fp16_parts(n, (1, 3 * C, 1, S))
        self.qkvs = (qkv_arrays, qkv_next_arrays)
        a, self.a = surface_fp16_parts(n, (1, C, 1, S))
        even, _ = surface_fp16_parts(n, (1, C, 1, S))
        odd, _ = surface_fp16_parts(n, (1, C, 1, S))
        merged, self.merged = mlx_fp16_parts(n, programs.merged)
        self.parts = [
            {
                "patches": patches[p],
                "qkv": qkv[p],
                "qkv_next": qkv_next[p],
                "a": a[p],
                "even": even[p],
                "odd": odd[p],
                "merged": merged[p],
            }
            for p in range(n)
        ]
        self.calls = []
        for index, program in enumerate(programs.posts):
            row = []
            for part in self.parts:
                source, target = (
                    (part["even"], part["odd"])
                    if index % 2 == 0
                    else (part["odd"], part["even"])
                )
                writes = part["qkv_next"] if index % 2 == 0 else part["qkv"]
                last = index == len(programs.posts) - 1
                outputs = (
                    {"merged": part["merged"]}
                    if last
                    else {"qkv": writes, "x_out": target}
                )
                row.append(
                    NeuralEngineCall(
                        program, {"a": part["a"], "x": source, **outputs}
                    )
                )
            self.calls.append(row)
        self.pre_calls: dict[tuple[int, int], list[NeuralEngineCall]] = {}
        if warmup:
            for row in self.calls:
                row[0].run()

    def pre_call(
        self, vt: VisionTower, height: int, width: int
    ) -> list[NeuralEngineCall]:
        if (height, width) not in self.pre_calls:
            tables = vt.grid_tables(height, width)
            table = vt.pos_embed.weight.astype(mx.float32)
            pos = np.asarray(
                (table[tables.indices] * tables.weights[..., None].astype(mx.float32))
                .sum(axis=0)
                .astype(mx.float16)
            )
            padded = np.zeros((self.length, pos.shape[1]), np.float16)
            padded[: pos.shape[0]] = pos
            calls = []
            for p, part in enumerate(self.parts):
                buffer = surface_fp16_buffer((1, pos.shape[1], 1, VISION_PART))
                CoreVideo.CVPixelBufferLockBaseAddress(buffer[3], 0)
                try:
                    buffer[1][0, :, 0, :] = padded[
                        p * VISION_PART : (p + 1) * VISION_PART
                    ].T
                finally:
                    CoreVideo.CVPixelBufferUnlockBaseAddress(buffer[3], 0)
                call = NeuralEngineCall(
                    self.programs.pre,
                    {
                        "patches": part["patches"],
                        "qkv": part["qkv"],
                        "pos": buffer,
                        "x_out": part["even"],
                    },
                )
                call.run()
                calls.append(call)
            self.pre_calls[(height, width)] = calls
        return self.pre_calls[(height, width)]


def drain_futures(futures: list) -> None:
    pending = list(futures)
    futures.clear()
    errors = [exc for future in pending if (exc := future.exception()) is not None]
    if errors:
        raise errors[0]


def wait_jobs(jobs: list) -> None:
    for job in jobs:
        for future in job[3]:
            future.exception()


class NeuralEngineVision:
    def __init__(
        self,
        vt: VisionTower,
        cache_dir: Path | None = None,
    ):
        head_dim = vt.shape.hidden // vt.shape.heads
        if (
            VISION_PART % VISION_KEYS
            or VISION_PART * VISION_PARTS % VISION_QUERIES
            or vt.patch_embed.weight.shape[1] % 64
            or head_dim % 8
            or head_dim * VISION_KEYS // 4 % (VISION_WM * SIMD_WIDTH)
        ):
            raise ValueError(
                "the vision kernels' tiles do not divide the Neural Engine buffers"
            )
        self.vt = vt
        if cache_dir is None:
            self.scratch = tempfile.TemporaryDirectory(prefix="dexter_ane_vision_")
            directory = Path(self.scratch.name)
        else:
            self.scratch = None
            directory = cache_dir
        programs = VisionPrograms(vt, directory)
        self.streams = [
            VisionStream(programs, vt, warmup=True),
            VisionStream(programs, vt, warmup=False),
        ]
        self.pools = [
            ThreadPoolExecutor(
                max_workers=1, thread_name_prefix=f"dexter-ane-vision{s}"
            )
            for s in range(len(self.streams))
        ]
        self.last: list[tuple[object, mx.array]] = []
        self.rope: dict[tuple[int, int], tuple[mx.array, mx.array]] = {}
        self.failed = False

    def rope_tables(self, height: int, width: int) -> tuple[mx.array, mx.array]:
        if (height, width) not in self.rope:
            tables = self.vt.grid_tables(height, width)
            half = tables.cos.shape[1] // 2
            pair = tuple(
                mx.array(np.ascontiguousarray(np.asarray(t)[:, :half].T))
                for t in (tables.cos, tables.sin)
            )
            mx.eval(pair)
            self.rope[(height, width)] = pair
        return self.rope[(height, width)]

    def __call__(self, images: list) -> list[mx.array] | None:
        if len(images) > len(self.streams) or any(
            i.height * i.width > s.length or i.height * i.width % 4
            for i, s in zip(images, self.streams, strict=False)
        ):
            return None
        outputs: list = [
            self.last[slot][1] if self.same_as_last(slot, image) else None
            for slot, image in enumerate(images)
        ]
        slots = [slot for slot, output in enumerate(outputs) if output is None]
        if slots:
            computed = self.compute([images[slot] for slot in slots], slots)
            for slot, output in zip(slots, computed, strict=True):
                outputs[slot] = output
        self.last = list(zip(images, outputs, strict=True))
        return outputs

    def same_as_last(self, slot: int, image) -> bool:
        if slot >= len(self.last):
            return False
        if self.last[slot][0] is image:
            return True
        last = self.last[slot][0].patches
        now = image.patches
        if (self.last[slot][0].height, self.last[slot][0].width) != (
            image.height,
            image.width,
        ):
            return False
        if (
            last.shape != now.shape
            or last.dtype != now.dtype
            or not (last.flags.c_contiguous and now.flags.c_contiguous)
        ):
            return False
        word = np.uint32 if last.dtype.itemsize == np.dtype(np.uint32).itemsize else np.uint8
        return bool(np.array_equal(last.view(word), now.view(word)))

    def queue_block_attention(
        self, job: list, index: int, rotate_keys, attend
    ) -> list[tuple]:
        vt = self.vt
        heads, C = vt.shape.heads, vt.shape.hidden
        D, SH = C // heads, VISION_PART
        split = -(-SH // VISION_QUERIES)
        stream, SR, (cos_t, sin_t), futures, _pool = job
        drain_futures(futures)
        SP, SRP = stream.length, -(-SR // VISION_KEYS) * VISION_KEYS
        tiles = SP // VISION_QUERIES
        if len(stream.calls[index]) != VISION_PARTS or not 0 < split < tiles:
            raise ValueError("the split attention passes expect two parts per image")
        qkv = stream.qkvs[index % 2]
        [kr] = rotate_keys(
            inputs=[*qkv, cos_t, sin_t],
            template=[
                ("SR", SR),
                ("SRP", SRP),
                ("SH", SH),
                ("NH", heads),
                ("D", D),
            ],
            grid=(SRP // 4, heads * (D // 2), 1),
            threadgroup=(SIMD_WIDTH, 1, 1),
            output_shapes=[(heads, D, SRP)],
            output_dtypes=[mx.float16],
        )
        passes = []
        for part, (t0, t1) in enumerate(((0, split), (split, tiles))):
            [done] = attend(
                inputs=[*qkv, kr, cos_t, sin_t, *stream.a],
                template=[
                    ("SR", SR),
                    ("SRP", SRP),
                    ("SH", SH),
                    ("NH", heads),
                    ("D", D),
                    ("WM", VISION_WM),
                    ("TQ", VISION_TQ),
                    ("BK", VISION_KEYS),
                    ("Q0", t0 * VISION_QUERIES),
                ],
                grid=((t1 - t0) * VISION_WM * SIMD_WIDTH, heads, 1),
                threadgroup=(VISION_WM * SIMD_WIDTH, 1, 1),
                output_shapes=[(1,)],
                output_dtypes=[mx.int32],
            )
            mx.async_eval(done)
            passes.append((job, done, index, part))
        return passes

    def compute(self, images: list, slots: list[int]) -> list[mx.array]:
        vt = self.vt
        D, SH = vt.shape.hidden // vt.shape.heads, VISION_PART
        fill, rotate_keys, attend = build_vision_kernels(D**-0.5)
        jobs = []
        try:
            for image, stream, pool in zip(
                images,
                [self.streams[s] for s in slots],
                [self.pools[s] for s in slots],
                strict=True,
            ):
                SR, SP = image.height * image.width, stream.length
                calls = stream.pre_call(vt, image.height, image.width)
                patches = mx.array(image.patches)
                P = patches.shape[1]
                [done] = fill(
                    inputs=[patches, *stream.patches],
                    template=[("SR", SR), ("SH", SH), ("P", P)],
                    grid=(SP // 32 * 256, P // 64, 1),
                    threadgroup=(256, 1, 1),
                    output_shapes=[(1,)],
                    output_dtypes=[mx.int32],
                )
                mx.eval(done)
                jobs.append(
                    [
                        stream,
                        SR,
                        self.rope_tables(image.height, image.width),
                        [pool.submit(run_calls, calls)],
                        pool,
                    ]
                )
            queued: list[tuple] = []

            def hand_over(job, done, index, part):
                mx.eval(done)
                job[3].append(job[4].submit(run_calls, [job[0].calls[index][part]]))

            for index in range(len(vt.blocks)):
                for job in jobs:
                    while any(q[0] is job for q in queued):
                        hand_over(*queued.pop(0))
                    mine = self.queue_block_attention(job, index, rotate_keys, attend)
                    while queued:
                        hand_over(*queued.pop(0))
                    queued = mine
            while queued:
                hand_over(*queued.pop(0))
            outputs = []
            for stream, SR, _tables, futures, _pool in jobs:
                drain_futures(futures)
                _, out, _, per_part = stream.programs.merged
                merged = (
                    stream.merged.reshape(VISION_PARTS, out, per_part)
                    .transpose(0, 2, 1)
                    .reshape(VISION_PARTS * per_part, out)
                )
                outputs.append(
                    merged[: SR // (SH // per_part)].astype(
                        self.vt.patch_embed.weight.dtype
                    )
                )
            mx.eval(outputs)
            return outputs
        finally:
            wait_jobs(jobs)
