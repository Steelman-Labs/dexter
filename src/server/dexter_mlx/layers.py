import mlx.core as mx
import mlx.nn as nn


def compiled_calls(owner: nn.Module, layers: list[nn.Module]) -> list:
    if "_compiled" not in owner.__dict__:
        object.__setattr__(owner, "_compiled", [mx.compile(layer.__call__) for layer in layers])
    return owner.__dict__["_compiled"]
