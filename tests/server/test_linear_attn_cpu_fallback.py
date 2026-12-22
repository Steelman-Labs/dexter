import os

os.environ["HF_HUB_OFFLINE"] = "1"

import pytest
import torch
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5GatedDeltaNet,
    torch_causal_conv1d_update,
    torch_chunk_gated_delta_rule,
    torch_recurrent_gated_delta_rule,
)

from dexter_model.prefix import Qwen3_5Backbone
from tests.server.tiny_checkpoint import tiny_qwen_model_dir


def _tiny_cpu_backbone() -> Qwen3_5Backbone:
    model_dir = tiny_qwen_model_dir(("linear_attention", "full_attention"))
    backbone = Qwen3_5Backbone(model_dir, max_image_pixels=None)
    backbone.eval()
    backbone.to("cpu")
    return backbone


def _force_fla_binding(backbone: Qwen3_5Backbone) -> list[Qwen3_5GatedDeltaNet]:
    from fla.ops.gated_delta_rule import (  # noqa: PLC0415
        chunk_gated_delta_rule,
        fused_recurrent_gated_delta_rule,
    )

    gated = [
        module
        for module in backbone.language_model.modules()
        if isinstance(module, Qwen3_5GatedDeltaNet)
    ]
    assert gated, "tiny backbone must expose at least one Qwen3_5GatedDeltaNet"
    for module in gated:
        module.chunk_gated_delta_rule = chunk_gated_delta_rule
        module.recurrent_gated_delta_rule = fused_recurrent_gated_delta_rule
    return gated


def _forward_once(backbone: Qwen3_5Backbone) -> torch.Tensor:
    hidden = backbone.vlm.config.text_config.hidden_size
    seq_len = 6
    inputs_embeds = torch.randn(1, seq_len, hidden, dtype=torch.float32)
    position_ids = (
        torch.arange(seq_len, dtype=torch.long).view(1, seq_len).expand(3, 1, seq_len)
    )
    attention_mask = torch.ones(1, seq_len, seq_len, dtype=torch.float32)
    with torch.no_grad():
        return backbone(
            inputs_embeds=inputs_embeds,
            position_ids=position_ids,
            attention_mask=attention_mask,
        )


def test_fla_chunk_gated_delta_rule_crashes_on_cpu() -> None:
    from fla.ops.gated_delta_rule import chunk_gated_delta_rule  # noqa: PLC0415

    q = torch.zeros(1, 4, 2, 16, dtype=torch.float32)
    k = torch.zeros(1, 4, 2, 16, dtype=torch.float32)
    v = torch.zeros(1, 4, 2, 16, dtype=torch.float32)
    g = torch.zeros(1, 4, 2, dtype=torch.float32)
    beta = torch.zeros(1, 4, 2, dtype=torch.float32)
    with pytest.raises(RuntimeError, match="active drivers"):
        chunk_gated_delta_rule(q, k, v, g, beta)


def test_cpu_backbone_forward_crashes_without_fallback_rebind() -> None:
    backbone = _tiny_cpu_backbone()
    _force_fla_binding(backbone)
    with pytest.raises(RuntimeError, match="active drivers"):
        _forward_once(backbone)


def test_cpu_backbone_forward_finite_after_fallback_rebind() -> None:
    from dexter_model.prefix import bind_cpu_linear_attn_torch_fallback  # noqa: PLC0415

    backbone = _tiny_cpu_backbone()
    gated = _force_fla_binding(backbone)

    bind_cpu_linear_attn_torch_fallback(backbone.language_model)

    for module in gated:
        assert module.chunk_gated_delta_rule is torch_chunk_gated_delta_rule
        assert module.recurrent_gated_delta_rule is torch_recurrent_gated_delta_rule
        assert module.causal_conv1d_fn is None
        assert module.causal_conv1d_update is torch_causal_conv1d_update

    hidden = backbone.vlm.config.text_config.hidden_size
    out = _forward_once(backbone)
    assert out.shape == (1, 6, hidden)
    assert torch.isfinite(out).all()
