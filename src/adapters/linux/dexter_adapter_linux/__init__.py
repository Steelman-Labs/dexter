import importlib

BACKENDS = {
    "KdeWaylandAdapter": "dexter_adapter_linux.kde",
    "KdeX11Adapter": "dexter_adapter_linux.kde",
    "X11Adapter": "dexter_adapter_linux.x11",
    "WaylandAdapter": "dexter_adapter_linux.wayland",
}

__all__ = sorted(BACKENDS)


def __getattr__(name: str):
    if name not in BACKENDS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(BACKENDS[name]), name)
