ROTARY_THETA = 10000.0
LAYER_NORM_EPS = 1e-6

FULL_ATTENTION = "full_attention"
LINEAR_ATTENTION = "linear_attention"
MROPE_ROWS = 3
POSITION_AXES = 3
DEFAULT_MROPE_SECTION = (11, 11, 10)
MROPE_OFFSETS = (1, 2)

VLM_PREFIX = "model.vlm_with_expert.vlm.model."
TORCH_HEAD_PREFIXES = (
    "model.pointer_head.",
    "model.task_status_head.",
    "model.step_expert.",
    "model.vlm_with_expert.vlm.lm_head.",
)
RENAMED = {
    "model.state_proj.weight": "state_proj.weight",
    "model.state_proj.bias": "state_proj.bias",
    "model.head_tokens.weight": "head_tokens.weight",
    VLM_PREFIX + "language_model.embed_tokens.weight": "embed_tokens.weight",
    VLM_PREFIX + "visual.patch_embed.proj.weight": "visual.patch_embed.weight",
    VLM_PREFIX + "visual.patch_embed.proj.bias": "visual.patch_embed.bias",
}
FP32_SUFFIXES = (
    "A_log",
    "dt_bias",
    "layernorm.weight",
    "q_norm.weight",
    "k_norm.weight",
    "language.norm.weight",
    "linear_attn.norm.weight",
)

SIMD_WIDTH = 32
L2_EPS = 1e-6
