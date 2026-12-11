"""Machine-local configuration for dshcu.

Everything has a sane default, so a fresh checkout works without a config file; the
file exists so that `dshcu setup` can record what this machine actually looks like
(app id, capture backend, scale, model endpoint) and so a user can pin it by hand.

Precedence: command line > environment (DSHCU_*) > config file > default.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

APP_ID = "io.dsh.ComputerUse"
DEFAULT_MODEL_URL = "ws://127.0.0.1:8765/ws"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "dshcu"


def config_path() -> Path:
    return config_dir() / "config.toml"


@dataclass
class LocalConfig:
    """What this machine looks like, as discovered by `dshcu setup`."""

    app_id: str = APP_ID
    model_url: str = DEFAULT_MODEL_URL
    capture: str = "auto"  # auto | x11 | screenshot | screencast
    input: str = "uinput"  # uinput | portal
    max_fps: float = 30.0
    scale: float = 0.0  # 0 = ask the compositor
    desktop_file: str = ""  # absolute path of the installed .desktop launcher
    extra: dict = field(default_factory=dict)

    def merged(self) -> LocalConfig:
        """Config file, then environment on top of it."""
        out = self
        for key, env in (("app_id", "DSHCU_APP_ID"), ("model_url", "DSHCU_MODEL_URL"),
                         ("capture", "DSHCU_CAPTURE"), ("input", "DSHCU_INPUT")):
            value = os.environ.get(env)
            if value:
                out = replace(out, **{key: value})
        fps = os.environ.get("DSHCU_MAX_FPS")
        if fps:
            out = replace(out, max_fps=float(fps))
        return out


def load() -> LocalConfig:
    path = config_path()
    if not path.exists():
        return LocalConfig().merged()
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    plain = {key: raw[key] for key in raw if key in LocalConfig.__dataclass_fields__ and key != "extra"}
    return LocalConfig(**plain).merged()


def save(config: LocalConfig) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# written by `dshcu setup` - safe to edit by hand", ""]
    for key in ("app_id", "model_url", "capture", "input", "scale", "desktop_file"):
        value = getattr(config, key)
        if isinstance(value, str):
            lines.append(f'{key} = "{value}"')
        else:
            lines.append(f"{key} = {value}")
    lines.append(f"max_fps = {config.max_fps}")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
