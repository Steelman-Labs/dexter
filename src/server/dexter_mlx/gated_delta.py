import functools
import math

import mlx.core as mx

from dexter_mlx.config import L2_EPS, SIMD_WIDTH

ROWS_PER_SIMDGROUP = 4
SIMDGROUPS_PER_GROUP = 2

GATED_DELTA_SOURCE = """
    auto n = thread_position_in_grid.z;
    auto b_idx = n / Hv;
    auto hv_idx = n % Hv;
    auto hk_idx = hv_idx / (Hv / Hk);
    auto lane = thread_position_in_threadgroup.x;
    auto row0 = thread_position_in_grid.y * ROWS;

    auto q_ = q + (b_idx * T * Hk + hk_idx) * Dk;
    auto k_ = k + (b_idx * T * Hk + hk_idx) * Dk;
    auto v_ = v + (b_idx * T * Hv + hv_idx) * Dv + row0;
    auto decay_ = decay + b_idx * T * Hv + hv_idx;
    auto beta_ = beta + b_idx * T * Hv + hv_idx;
    auto y_ = y + (b_idx * T * Hv + hv_idx) * Dv + row0;

    float state[ROWS][PER_LANE];
    for (int r = 0; r < ROWS; ++r) {
        auto row_in = state_in + (n * Dv + row0 + r) * Dk;
        for (int i = 0; i < PER_LANE; ++i) {
            int d = PER_LANE * lane + i;
            state[r][i] = (FILLS_LANES || d < Dk) ? static_cast<float>(row_in[d]) : 0.0f;
        }
    }
    for (int t = 0; t < T; ++t) {
        float gate = static_cast<float>(decay_[t * Hv]);
        float b = static_cast<float>(beta_[t * Hv]);
        float kk[PER_LANE];
        float qq[PER_LANE];
        for (int i = 0; i < PER_LANE; ++i) {
            int d = PER_LANE * lane + i;
            kk[i] = (FILLS_LANES || d < Dk) ? static_cast<float>(k_[t * Hk * Dk + d]) : 0.0f;
            qq[i] = (FILLS_LANES || d < Dk) ? static_cast<float>(q_[t * Hk * Dk + d]) : 0.0f;
        }
        for (int r = 0; r < ROWS; ++r) {
            float memory = 0.0f;
            for (int i = 0; i < PER_LANE; ++i) {
                int d = PER_LANE * lane + i;
                state[r][i] *= gate;
                if (FILLS_LANES || d < Dk) {
                    memory += state[r][i] * kk[i];
                }
            }
            memory = simd_sum(memory);
            float delta = (static_cast<float>(v_[t * Hv * Dv + r]) - memory) * b;
            float out = 0.0f;
            for (int i = 0; i < PER_LANE; ++i) {
                int d = PER_LANE * lane + i;
                if (FILLS_LANES || d < Dk) {
                    state[r][i] += kk[i] * delta;
                    out += state[r][i] * qq[i];
                }
            }
            out = simd_sum(out);
            if (lane == r) {
                y_[t * Hv * Dv + r] = out;
            }
        }
    }
    for (int r = 0; r < ROWS; ++r) {
        auto row_out = state_out + (n * Dv + row0 + r) * Dk;
        for (int i = 0; i < PER_LANE; ++i) {
            int d = PER_LANE * lane + i;
            if (FILLS_LANES || d < Dk) {
                row_out[d] = state[r][i];
            }
        }
    }
"""

GATED_DELTA_ROWGROUPS_SOURCE = """
    auto n = thread_position_in_grid.z;
    auto b_idx = n / Hv;
    auto hv_idx = n % Hv;
    auto hk_idx = hv_idx / (Hv / Hk);
    uint lane = thread_position_in_threadgroup.x;
    constexpr int LPR = 32 / ROWS;
    constexpr int KPL = Dk / LPR;
    constexpr int K4 = KPL / 4;
    uint r = lane / LPR;
    uint kp = lane % LPR;
    auto row = thread_position_in_grid.y * ROWS + r;
    auto q_ = q + (b_idx * T * Hk + hk_idx) * Dk + kp * KPL;
    auto k_ = k + (b_idx * T * Hk + hk_idx) * Dk + kp * KPL;
    auto v_ = v + (b_idx * T * Hv + hv_idx) * Dv + row;
    auto decay_ = decay + b_idx * T * Hv + hv_idx;
    auto beta_ = beta + b_idx * T * Hv + hv_idx;
    auto y_ = y + (b_idx * T * Hv + hv_idx) * Dv + row;
    float st[KPL];
    auto row_in = state_in + (n * Dv + row) * Dk + kp * KPL;
    for (int i = 0; i < KPL; ++i) st[i] = row_in[i];
    half4 k4[K4], q4[K4];
    float vv = 0.0f, gate = 0.0f, bb = 0.0f;
    if (T > 0) {
        for (int j = 0; j < K4; ++j) {
            k4[j] = *(const device half4*)(k_ + 4 * j);
            q4[j] = *(const device half4*)(q_ + 4 * j);
        }
        vv = static_cast<float>(v_[0]);
        gate = decay_[0];
        bb = beta_[0];
    }
    for (int t = 0; t < T; ++t) {
        int tn = (t + 1 < T) ? t + 1 : t;
        half4 nk4[K4], nq4[K4];
        for (int j = 0; j < K4; ++j) {
            nk4[j] = *(const device half4*)(k_ + tn * Hk * Dk + 4 * j);
            nq4[j] = *(const device half4*)(q_ + tn * Hk * Dk + 4 * j);
        }
        float nv = static_cast<float>(v_[tn * Hv * Dv]);
        float ng = decay_[tn * Hv];
        float nb = beta_[tn * Hv];
        float mem = 0.0f;
        for (int j = 0; j < K4; ++j) {
            float4 kf = float4(k4[j]);
            for (int e = 0; e < 4; ++e) {
                st[4 * j + e] *= gate;
                mem += st[4 * j + e] * kf[e];
            }
        }
        for (int s = LPR / 2; s > 0; s /= 2) mem += simd_shuffle_xor(mem, ushort(s));
        float delta = (vv - mem) * bb;
        float out = 0.0f;
        for (int j = 0; j < K4; ++j) {
            float4 kf = float4(k4[j]), qf = float4(q4[j]);
            for (int e = 0; e < 4; ++e) {
                st[4 * j + e] += kf[e] * delta;
                out += st[4 * j + e] * qf[e];
            }
        }
        for (int s = LPR / 2; s > 0; s /= 2) out += simd_shuffle_xor(out, ushort(s));
        if (kp == 0) y_[t * Hv * Dv] = out;
        for (int j = 0; j < K4; ++j) {
            k4[j] = nk4[j];
            q4[j] = nq4[j];
        }
        vv = nv;
        gate = ng;
        bb = nb;
    }
    auto row_out = state_out + (n * Dv + row) * Dk + kp * KPL;
    for (int i = 0; i < KPL; ++i) row_out[i] = st[i];
"""


@functools.cache
def build_kernel():
    return mx.fast.metal_kernel(
        name="dexter_gated_delta_rows",
        input_names=["q", "k", "v", "decay", "beta", "state_in", "T"],
        output_names=["y", "state_out"],
        source=GATED_DELTA_SOURCE,
    )


@functools.cache
def build_rowgroups_kernel():
    return mx.fast.metal_kernel(
        name="dexter_gated_delta_rowgroups",
        input_names=["q", "k", "v", "decay", "beta", "state_in", "T"],
        output_names=["y", "state_out"],
        source=GATED_DELTA_ROWGROUPS_SOURCE,
    )


def l2_normalize(x: mx.array) -> mx.array:
    x = x.astype(mx.float32)
    return x * mx.rsqrt((x * x).sum(axis=-1, keepdims=True) + L2_EPS)


def gated_delta_rule(
    query: mx.array,
    key: mx.array,
    value: mx.array,
    log_decay: mx.array,
    beta: mx.array,
    state: mx.array,
) -> tuple[mx.array, mx.array]:
    batch, length, key_heads, key_dim = query.shape
    value_heads, value_dim = value.shape[-2:]
    if value_heads % key_heads:
        raise ValueError(
            f"{value_heads} value heads do not group over {key_heads} key heads"
        )
    rows = math.gcd(value_dim, ROWS_PER_SIMDGROUP)
    per_group = math.gcd(value_dim // rows, SIMDGROUPS_PER_GROUP)
    query = l2_normalize(query) * (1.0 / math.sqrt(key_dim))
    key = l2_normalize(key)
    return build_kernel()(
        inputs=[
            query,
            key,
            value.astype(mx.float32),
            mx.exp(log_decay.astype(mx.float32)),
            beta.astype(mx.float32),
            state.astype(mx.float32),
            length,
        ],
        template=[
            ("Hk", key_heads),
            ("Hv", value_heads),
            ("Dk", key_dim),
            ("Dv", value_dim),
            ("PER_LANE", -(-key_dim // SIMD_WIDTH)),
            ("FILLS_LANES", key_dim % SIMD_WIDTH == 0),
            ("ROWS", rows),
        ],
        grid=(SIMD_WIDTH, value_dim // rows, batch * value_heads),
        threadgroup=(SIMD_WIDTH, per_group, 1),
        output_shapes=[(batch, length, value_heads, value_dim), state.shape],
        output_dtypes=[mx.float32, mx.float32],
    )
