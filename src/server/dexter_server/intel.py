"""Resolve the Windows plugin's Arc preference in the server's PyTorch environment."""

import torch


def select_arc() -> tuple[str, str]:
    # The Windows display adapter order is independent of the XPU device order.
    names = []
    for index in range(torch.xpu.device_count()):
        name = torch.xpu.get_device_name(index)
        names.append(name)
        folded = name.casefold()
        if "intel" in folded and "arc" in folded:
            return f"xpu:{index}", name
    found = ", ".join(names) or "none"
    raise RuntimeError(f"PyTorch could not find an Intel Arc GPU. Visible XPU devices: {found}.")


def check_arc() -> None:
    device, name = select_arc()
    torch.ones(1, device=device).cpu()
    print(f"Intel GPU {name} ({device}), torch {torch.__version__}")  # noqa: T201
