"""Small JSON state store: portal restore tokens and remembered consent choices.

Portal restore tokens die with the process unless they are written down, and *every*
session without one pops a KDE permission dialog in front of the user. Keeping the newest
token per purpose turns that dialog into a one-time event.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    path = Path(base) / "dshcu"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Store:
    def __init__(self, name: str = "state.json") -> None:
        self.path = state_dir() / name
        self.data: dict = {}
        if self.path.exists():
            try:
                self.data = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.data = {}

    def get(self, key: str, default=None):
        return self.data.get(key, default)

    def set(self, key: str, value) -> None:
        self.data[key] = value
        self._flush()

    def _flush(self) -> None:
        tmp = tempfile.NamedTemporaryFile(
            "w", delete=False, dir=str(self.path.parent), prefix=".state-", suffix=".json"
        )
        try:
            json.dump(self.data, tmp, indent=1, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
        finally:
            tmp.close()
        os.replace(tmp.name, self.path)
