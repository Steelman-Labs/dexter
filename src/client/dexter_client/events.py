from dataclasses import dataclass
from enum import Enum
from typing import Literal

from dexter_client.actions import Step
from vla_client.screen import CaptureRestart
from vla_client.session import SessionState


class StepStatus(Enum):
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


class RefusalReason(Enum):
    PLAYING = "playing"
    ENDED = "ended"


class BatchStatus(Enum):
    RUNNING = "running"
    HELD = "held"
    COMPLETE = "complete"
    STOPPED = "stopped"
    ENDED = "ended"


@dataclass(frozen=True)
class StepResult:
    step: Step
    status: StepStatus
    value: object
    error: Exception | None
    failures: int

    @property
    def id(self) -> str:
        return self.step.id


@dataclass(frozen=True)
class Event:
    pass


@dataclass(frozen=True)
class StateChanged(Event):
    state: SessionState


@dataclass(frozen=True)
class CaptureRestarted(Event):
    restart: CaptureRestart


@dataclass(frozen=True)
class StepEnded(Event):
    result: StepResult
    held: bool


@dataclass(frozen=True)
class Refusal(Event):
    kind: Literal["set", "remove"]
    id: str
    reason: RefusalReason


@dataclass(frozen=True)
class StepsNotPlayed(Event):
    ids: tuple[str, ...]


@dataclass(frozen=True)
class Ended(Event):
    error: Exception


@dataclass(frozen=True)
class EditResult:
    queue: tuple[Step, ...]
    refused: tuple[Refusal, ...]


@dataclass(frozen=True)
class ActiveStep:
    step: Step
    seconds: float


@dataclass(frozen=True)
class BatchResult:
    status: BatchStatus
    results: tuple[StepResult, ...]
    held: StepResult | None
    pending: tuple[Step, ...]
    active: ActiveStep | None
    error: Exception | None


@dataclass(frozen=True)
class Report:
    state: SessionState
    events: tuple[Event, ...]
    active: ActiveStep | None
    pending: tuple[str, ...]
    held: StepResult | None
    paused_for: tuple[str, ...]
