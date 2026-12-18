import logging
import os
import random
import select
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import IO, BinaryIO

import numpy as np

from dexter_adapter_mac.config import CHILD_MODULE
from vla_client.config import (
    HELD_FRAME_NUMBER,
    MIN_CHILD_LIFE_S,
    NO_FRAME_HELD,
    PIXEL_CHANNELS,
    RECORD_HEADER,
    REPLY_TIMEOUT_S,
    START_BUDGET_S,
    START_JITTER_S,
    START_TIMEOUT_S,
    START_WAITS_S,
    STOP_TIMEOUT_S,
    STREAM_FPS,
)
from vla_client.screen import (
    JPEG_QUALITY,
    CaptureLost,
    CaptureRestart,
    PixelFrameSource,
    ScreenRecordingOff,
    ScreenStream,
    StreamEndedBySystem,
    StreamFrame,
)
from vla_protocol import Rect

log = logging.getLogger(__name__)


class RecordKind(Enum):
    READY = b"R"
    FRAME = b"F"
    SAME = b"S"
    ERROR = b"E"
    ENDED_BY_SYSTEM = b"N"
    SCREEN_RECORDING_OFF = b"P"


@dataclass(frozen=True)
class Record:
    kind: RecordKind
    width: int = 0
    height: int = 0
    captured_at: float = 0.0
    number: int = 0
    body: bytes = b""


def write_record(replies: BinaryIO, record: Record) -> None:
    header = (record.kind.value, record.width, record.height, record.captured_at, record.number, len(record.body))
    replies.write(RECORD_HEADER.pack(*header))
    replies.write(record.body)
    replies.flush()


def build_frame_record(frame: StreamFrame) -> Record:
    height, width, _channels = frame.pixels.shape
    pixels = np.ascontiguousarray(frame.pixels).tobytes()
    return Record(RecordKind.FRAME, width, height, frame.captured_at, frame.number, pixels)


def error_kind(error: BaseException) -> RecordKind:
    for cause in (error, error.__cause__):
        if isinstance(cause, StreamEndedBySystem):
            return RecordKind.ENDED_BY_SYSTEM
        if isinstance(cause, ScreenRecordingOff):
            return RecordKind.SCREEN_RECORDING_OFF
    return RecordKind.ERROR


def build_error_record(error: BaseException) -> Record:
    return Record(error_kind(error), body=f"{type(error).__name__}: {error}".encode())


@dataclass(frozen=True)
class ChildArgs:
    display: Rect
    fps: float
    hidden_app_pid: int | None


def parse_child_args(args: Sequence[str]) -> ChildArgs:
    x, y, w, h, fps, *hidden = args
    if len(hidden) > 1:
        raise ValueError(f"the screen capture child takes at most one hidden app pid, got {hidden}")
    return ChildArgs(Rect(int(x), int(y), int(w), int(h)), float(fps), int(hidden[0]) if hidden else None)


def format_child_args(child_args: ChildArgs) -> list[str]:
    display = child_args.display
    hidden = [] if child_args.hidden_app_pid is None else [str(child_args.hidden_app_pid)]
    return [str(display.x), str(display.y), str(display.w), str(display.h), repr(child_args.fps), *hidden]


def run_child(args: Sequence[str], make_stream: Callable[[float, int | None], ScreenStream]) -> int:
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    child_args = parse_child_args(args)
    stream = make_stream(child_args.fps, child_args.hidden_app_pid)
    return serve(stream, child_args.display, sys.stdin.buffer, replies)


def serve(stream: ScreenStream, display: Rect, requests: BinaryIO, replies: BinaryIO) -> int:
    try:
        stream.start(display)
    except Exception as error:  # noqa: BLE001
        write_record(replies, build_error_record(error))
        return 1
    write_record(replies, Record(RecordKind.READY))
    try:
        return answer_requests(stream, requests, replies)
    finally:
        stream.stop()


def answer_requests(stream: ScreenStream, requests: BinaryIO, replies: BinaryIO) -> int:
    while len(request := requests.read(HELD_FRAME_NUMBER.size)) == HELD_FRAME_NUMBER.size:
        (held,) = HELD_FRAME_NUMBER.unpack(request)
        try:
            frame = stream.latest()
        except Exception as error:  # noqa: BLE001
            write_record(replies, build_error_record(error))
            return 1
        write_record(replies, Record(RecordKind.SAME) if frame.number == held else build_frame_record(frame))
    return 0


def read_exact(fd: int, size: int, deadline: float) -> bytes:
    chunks = bytearray()
    while len(chunks) < size:
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            raise TimeoutError
        chunk = os.read(fd, size - len(chunks))
        if not chunk:
            raise EOFError
        chunks += chunk
    return bytes(chunks)


def read_record(fd: int, timeout_s: float) -> Record:
    deadline = time.monotonic() + timeout_s
    kind, width, height, captured_at, number, length = RECORD_HEADER.unpack(
        read_exact(fd, RECORD_HEADER.size, deadline)
    )
    body = read_exact(fd, length, deadline) if length else b""
    return Record(RecordKind(kind), width, height, captured_at, number, body)


@dataclass(frozen=True)
class Child:
    process: subprocess.Popen
    requests: IO[bytes]
    replies: IO[bytes]
    display: Rect

    def end(self) -> None:
        self.process.kill()
        self.process.wait()
        self.requests.close()
        self.replies.close()


def launch_child(child_args: ChildArgs) -> Child:
    process = subprocess.Popen(
        [sys.executable, "-m", CHILD_MODULE, *format_child_args(child_args)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    if process.stdin is None or process.stdout is None:
        raise RuntimeError("the screen capture child has no pipes")
    return Child(process, process.stdin, process.stdout, child_args.display)


def read_start(child: Child, timeout_s: float) -> None:
    try:
        record = read_record(child.replies.fileno(), timeout_s)
    except TimeoutError:
        raise ChildFailed(f"the screen capture child did not answer within {timeout_s:.1f} s") from None
    except ValueError as error:
        raise ChildFailed(f"the screen capture child sent a broken reply: {error}") from None
    except EOFError:
        raise ChildFailed(f"the screen capture child ended {describe_exit(child)} before it started") from None
    if record.kind is not RecordKind.READY:
        raise ChildFailed(f"screen capture did not start: {record.body.decode()}", record.kind)


def describe_exit(child: Child) -> str:
    try:
        return f"with exit code {child.process.wait(STOP_TIMEOUT_S)}"
    except subprocess.TimeoutExpired:
        child.end()
        return f"its pipe and was killed after {STOP_TIMEOUT_S:g} s"


class ChildFailed(Exception):
    def __init__(self, problem: str, kind: RecordKind = RecordKind.ERROR) -> None:
        super().__init__(problem)
        self.kind = kind


class ChildCapture(ScreenStream):

    def __init__(self, fps: float = STREAM_FPS, hidden_app_pid: int | None = None) -> None:
        self.fps = fps
        self.hidden_app_pid = hidden_app_pid
        self.lock = threading.Lock()
        self.child: Child | None = None
        self.child_started_at = 0.0
        self.child_is_replacement = False
        self.restart_notes: list[CaptureRestart] = []
        self.forget_frames()

    def forget_frames(self) -> None:
        self.frame: StreamFrame | None = None
        self.held_number = NO_FRAME_HELD
        self.number_offset = 0
        self.failure: str | None = None

    def start(self, display: Rect) -> None:
        with self.lock:
            if self.child is not None:
                raise RuntimeError("screen capture is already started")
            self.forget_frames()
            self.frame = self.open_child(display, None)

    def latest(self) -> StreamFrame:
        with self.lock:
            if self.failure is not None:
                raise CaptureLost(f"screen capture lost: {self.failure}")
            if self.child is None:
                raise RuntimeError("screen capture is not started")
            try:
                self.frame = self.request(self.child)
            except ChildFailed as failed:
                self.frame = self.restart(self.child.display, failed)
            return self.frame

    def restarts(self) -> tuple[CaptureRestart, ...]:
        return tuple(self.restart_notes)

    def restart(self, display: Rect, failed: ChildFailed) -> StreamFrame:
        began = time.monotonic()
        lived_s = began - self.child_started_at
        young_replacement = self.child_is_replacement and lived_s < MIN_CHILD_LIFE_S
        self.end_child()
        if failed.kind is RecordKind.SCREEN_RECORDING_OFF:
            raise self.lose(str(failed))
        if young_replacement:
            raise self.lose(f"{failed}; the replacement child failed {lived_s:.1f} s after its start")
        log.warning("The screen capture child failed, so a new one starts: %s", failed)
        self.number_offset = 0 if self.frame is None else self.frame.number
        self.held_number = NO_FRAME_HELD
        frame = self.open_child(display, failed)
        note = CaptureRestart(str(failed), time.monotonic() - began, failed.kind is RecordKind.ENDED_BY_SYSTEM)
        self.restart_notes.append(note)
        log.warning("%s", note.shown())
        return frame

    def open_child(self, display: Rect, cause: ChildFailed | None) -> StreamFrame:
        failures: list[ChildFailed] = []
        replacement = cause is not None
        deadline = time.monotonic() + START_BUDGET_S
        for wait_s in START_WAITS_S:
            if wait_s > 0:
                time.sleep(wait_s + random.uniform(0, START_JITTER_S))
            left_s = deadline - time.monotonic()
            if left_s <= 0:
                break
            try:
                child_args = ChildArgs(display, self.fps, self.hidden_app_pid)
                self.child = start_child(child_args, min(START_TIMEOUT_S, left_s))
                frame = self.request(self.child)
                self.child_started_at = time.monotonic()
                self.child_is_replacement = replacement
                return frame
            except ChildFailed as failed:
                self.end_child()
                log.warning("A screen capture child did not start: %s", failed)
                if failed.kind is RecordKind.SCREEN_RECORDING_OFF:
                    raise self.lose(str(failed)) from None
                failures.append(failed)
            except Exception as error:
                self.end_child()
                raise self.lose(f"{type(error).__name__}: {error}") from error
        last = f", the last with: {failures[-1]}" if failures else ""
        problem = f"{len(failures)} capture children failed to start within {START_BUDGET_S:g} s{last}"
        raise self.lose(problem if cause is None else f"{problem}; the running child had failed with: {cause}")

    def lose(self, problem: str) -> CaptureLost:
        self.failure = problem
        log.error("Screen capture is lost: %s", problem)
        return CaptureLost(f"screen capture lost: {problem}")

    def end_child(self) -> None:
        child, self.child = self.child, None
        if child is not None:
            child.end()

    def request(self, child: Child) -> StreamFrame:
        try:
            child.requests.write(HELD_FRAME_NUMBER.pack(self.held_number))
            record = read_record(child.replies.fileno(), REPLY_TIMEOUT_S)
        except TimeoutError:
            raise ChildFailed(f"the screen capture child did not answer within {REPLY_TIMEOUT_S:g} s") from None
        except (EOFError, BrokenPipeError):
            raise ChildFailed(f"the screen capture child ended {describe_exit(child)}") from None
        except ValueError as error:
            raise ChildFailed(f"the screen capture child sent a broken reply: {error}") from None
        return self.take_record(record, child.display)

    def take_record(self, record: Record, display: Rect) -> StreamFrame:
        if record.kind in (RecordKind.ERROR, RecordKind.ENDED_BY_SYSTEM, RecordKind.SCREEN_RECORDING_OFF):
            raise ChildFailed(record.body.decode(), record.kind)
        if record.kind is RecordKind.SAME:
            if self.frame is None:
                raise ChildFailed("the screen capture child sent no frame")
            return self.frame
        if record.kind is not RecordKind.FRAME:
            raise ChildFailed(f"the screen capture child sent a {record.kind.name} record to a request")
        try:
            pixels = np.frombuffer(record.body, dtype=np.uint8).reshape(record.height, record.width, PIXEL_CHANNELS)
        except ValueError as error:
            raise ChildFailed(f"the screen capture child sent a broken frame: {error}") from None
        self.held_number = record.number
        return StreamFrame(pixels, record.captured_at, self.number_offset + record.number, display)

    def stop(self) -> None:
        with self.lock:
            child, self.child = self.child, None
            self.forget_frames()
        if child is None:
            return
        child.requests.close()
        try:
            code = child.process.wait(STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            child.end()
            raise RuntimeError(f"the screen capture child did not stop within {STOP_TIMEOUT_S:g} s") from None
        child.replies.close()
        if code != 0:
            raise RuntimeError(f"the screen capture child stopped with exit code {code}")


def start_child(child_args: ChildArgs, timeout_s: float) -> Child:
    child = launch_child(child_args)
    try:
        read_start(child, timeout_s)
    except BaseException:
        child.end()
        raise
    return child


class SckFrameSource(PixelFrameSource):

    def __init__(self, fps: float = STREAM_FPS, quality: int = JPEG_QUALITY, hidden_app_pid: int | None = None) -> None:
        super().__init__(ChildCapture(fps, hidden_app_pid), quality)
