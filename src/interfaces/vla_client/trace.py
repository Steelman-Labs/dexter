import json
import time
from dataclasses import asdict
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from vla_protocol import Rect

if TYPE_CHECKING:
    from vla_client.session import PointerEnd, Press, WheelTurn

TRACE_FILE = "pointer.jsonl"


class TraceKind(str, Enum):
    POINTER_START = "pointer_start"
    TRY_START = "try_start"
    CAPTURE = "capture"
    FRAME = "frame"
    PRESS = "press"
    SCROLL = "scroll"
    POINTER_END = "pointer_end"
    POINTER_FAILED = "pointer_failed"


class PointerTrace:
    def __init__(self, directory: Path):
        self.directory = directory
        self.rows_path = directory / TRACE_FILE
        self.started = time.monotonic()
        self.current_try = len(list(directory.glob("try_*")))
        self.frame_offset = 0
        self.next_file_index = 0

    def pointer_start(
        self,
        instruction: str,
        view: Rect,
        timeout_s: float,
        idle_s: float | None,
        timeout_retries: int,
        idle_replays: int,
    ) -> None:
        self.started = time.monotonic()
        self.write(
            TraceKind.POINTER_START,
            instruction=instruction,
            view=asdict(view),
            timeout_s=timeout_s,
            idle_s=idle_s,
            timeout_retries=timeout_retries,
            idle_replays=idle_replays,
        )

    def begin_try(self) -> None:
        self.current_try += 1
        self.try_directory().mkdir(parents=True, exist_ok=True)
        self.frame_offset = 0
        self.next_file_index = 0
        self.write(TraceKind.TRY_START)

    def capture(self, rect: Rect) -> None:
        self.frame_offset = self.next_file_index
        self.write(TraceKind.CAPTURE, rect=asdict(rect))

    def frame(self, index: int, jpeg: bytes) -> None:
        file_index = self.frame_offset + index
        self.next_file_index = file_index + 1
        name = f"{file_index:05d}.jpg"
        (self.try_directory() / name).write_bytes(jpeg)
        self.write(TraceKind.FRAME, file=f"{self.try_directory().name}/{name}", index=index)

    def press(self, press: "Press") -> None:
        self.write(TraceKind.PRESS, x=press.point.x, y=press.point.y, button=press.button.value)

    def scroll(self, turn: "WheelTurn") -> None:
        self.write(TraceKind.SCROLL, x=turn.point.x, y=turn.point.y, ticks=turn.ticks)

    def pointer_end(self, end: "PointerEnd") -> None:
        self.write(TraceKind.POINTER_END, how=end.how.value, seconds=end.seconds, acted=end.acted, tries=end.tries)

    def pointer_failed(self, error: Exception) -> None:
        self.write(TraceKind.POINTER_FAILED, error=str(error) or type(error).__name__)

    def try_directory(self) -> Path:
        return self.directory / f"try_{self.current_try}"

    def write(self, kind: TraceKind, **fields: object) -> None:
        row = {"t": round(time.monotonic() - self.started, 3), "wall_t": time.time(), "try": self.current_try}
        row["kind"] = kind.value
        row.update(fields)
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.rows_path.open("a", encoding="utf-8") as rows:
            rows.write(json.dumps(row) + "\n")
