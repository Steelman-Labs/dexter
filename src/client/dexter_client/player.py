import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from dexter_client.actions import Action, Change, Controls, Key, OpenUrl, Pointer, Step, Wait
from dexter_client.config import MAX_WAIT_S, PLAYER_POLL_S, UI_SETTLE_S
from dexter_client.errors import BatchEnded, BatchHeld, PointerFailed, SessionBusy
from dexter_client.events import (
    ActiveStep,
    BatchResult,
    BatchStatus,
    CaptureRestarted,
    EditResult,
    Ended,
    Event,
    Refusal,
    RefusalReason,
    Report,
    StateChanged,
    StepEnded,
    StepResult,
    StepsNotPlayed,
    StepStatus,
)
from dexter_client.navigation import require_navigation
from dexter_client.permissions import PermissionMissing
from vla_client.session import ENDED_PHASES, Phase, PointerEnd, PointerHow, SessionState

log = logging.getLogger(__name__)

OPENING_PHASES = (Phase.OPENING, Phase.RECONNECTING)
TRACE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")

ErrorFor = Callable[[SessionState], Exception]
EndedHandler = Callable[[Exception], None]


def can_begin(step: Step, state: SessionState) -> bool:
    if state.phase in (Phase.READY, Phase.LOCAL):
        return True
    return not isinstance(step.action, Pointer)


def require_reason(reason: object) -> None:
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError(f"a pause reason must be a non-empty string, got {reason!r}")


def require_wait(wait_s: float) -> None:
    if not 0 <= wait_s <= MAX_WAIT_S:
        raise ValueError(f"wait_s must be between 0 and {MAX_WAIT_S:g}")


@dataclass(frozen=True)
class Lineup:
    queued: tuple[Step, ...]
    playing: Step | None
    ended: tuple[Step, ...]

    def ids(self) -> set[str]:
        known = {step.id for step in (*self.queued, *self.ended)}
        return known if self.playing is None else known | {self.playing.id}

    def started(self) -> set[str]:
        started = {step.id for step in self.ended} | ({self.playing.id} if self.playing else set())
        return started - {step.id for step in self.queued}

    def why_started(self, step_id: str) -> RefusalReason:
        playing = self.playing is not None and step_id == self.playing.id
        return RefusalReason.PLAYING if playing else RefusalReason.ENDED


def require_change(change: Change, known: set[str]) -> None:
    for step_id in change.remove:
        if step_id not in known:
            raise ValueError(f"remove names {step_id!r}, which is not an action of this session")


def refusals(lineup: Lineup, change: Change) -> list[Refusal]:
    started = lineup.started()
    found = [Refusal("remove", i, lineup.why_started(i)) for i in change.remove if i in started]
    found += [Refusal("set", a.id, lineup.why_started(a.id)) for a in change.set if a.id in started]
    return found


def merge(lineup: Lineup, change: Change, known: set[str] | None = None) -> tuple[list[Step], list[Refusal]]:
    require_change(change, lineup.ids() if known is None else known)
    started = lineup.started()
    placed = [step for step in change.steps() if step.id not in started]
    removed = {i for i in change.remove if i not in started}
    return placed_steps(lineup.queued, removed, placed), refusals(lineup, change)


def placed_steps(queued: tuple[Step, ...], removed: set[str], placed: list[Step]) -> list[Step]:
    placed_ids = {step.id for step in placed}
    kept: list[Step] = []
    waiting = placed
    for step in queued:
        if step.id in placed_ids:
            kept, waiting = kept + waiting, []
        elif step.id not in removed:
            kept.append(step)
    return kept + waiting


class Batch:

    def __init__(self, player: "Player", ids: tuple[str, ...]) -> None:
        self.player = player
        self.ids = set(ids)
        self.cancelled = False
        self.halted_by: Exception | None = None
        self.discarded: tuple[Step, ...] = ()
        self.final: BatchResult | None = None

    def edit(self, change: Change, *, stop: bool = False, keep_hold: bool = False) -> EditResult:
        return self.player.edit(self, change, stop=stop, keep_hold=keep_hold)

    def wait(self) -> BatchResult:
        return self.player.wait_batch(self)

    def progress(self) -> BatchResult:
        return self.player.progress(self)


class Player:

    def __init__(
        self,
        controls: Controls,
        error_for: ErrorFor,
        on_ended: EndedHandler,
        *,
        settle_s: float = UI_SETTLE_S,
        trace_dir: Path | None = None,
    ) -> None:
        self.controls = controls
        self.trace_dir = trace_dir
        self.settle_s = settle_s
        self.session = controls.session
        self.error_for = error_for
        self.on_ended = on_ended
        self.cond = threading.Condition()
        self.report_lock = threading.Lock()
        self.queue: list[Step] = []
        self.results: list[StepResult] = []
        self.used: set[str] = set()
        self.events: list[Event] = []
        self.counter = 0
        self.pointers = 0
        self.playing: Step | None = None
        self.started = 0.0
        self.stopped = threading.Event()
        self.held: StepResult | None = None
        self.failures: dict[str, int] = {}
        self.pauses: set[str] = set()
        self.halt_error: Exception | None = None
        self.ended_pending: Exception | None = None
        self.quit = False
        self.batch: Batch | None = None
        self.seen = self.session.state()
        self.restarts_seen = len(self.session.capture_restarts())
        self.thread = threading.Thread(target=self.run, name="dexter-player", daemon=True)
        self.thread.start()

    def submit(self, actions: Sequence[Action]) -> Batch:
        if not actions:
            raise ValueError("submit needs at least one action")
        for action in actions:
            if not isinstance(action, Action):
                raise TypeError(f"submit takes Action objects, got {action!r}")
        given = [action.id for action in actions if action.id is not None]
        if len(given) != len(set(given)):
            raise ValueError("two actions of one batch have the same id")
        self.require_supported_actions(actions)
        self.require_trace_ids(given)
        with self.cond:
            if self.halt_error is not None:
                raise self.halt_error
            taken = sorted(set(given) & self.used)
            if taken:
                raise ValueError(f"id {taken[0]!r} is already used in this session. Give the action a new id")
            if self.is_busy():
                raise SessionBusy
            steps = self.label(actions, set(given))
            self.queue.extend(steps)
            self.used |= {step.id for step in steps}
            batch = Batch(self, tuple(step.id for step in steps))
            self.batch = batch
            self.cond.notify_all()
            return batch

    def label(self, actions: Sequence[Action], given: set[str]) -> list[Step]:
        steps = []
        for action in actions:
            self.counter += 1
            if action.id is None:
                while f"s{self.counter}" in self.used or f"s{self.counter}" in given:
                    self.counter += 1
                steps.append(Step(f"s{self.counter}", action))
            else:
                steps.append(Step(action.id, action))
        return steps

    def is_busy(self) -> bool:
        return self.batch is not None and self.snapshot(self.batch).status in (BatchStatus.RUNNING, BatchStatus.HELD)

    def require_trace_ids(self, ids: Sequence[str | None]) -> None:
        if self.trace_dir is None:
            return
        for step_id in ids:
            if step_id is not None and not TRACE_ID.fullmatch(step_id):
                raise ValueError(
                    f"id {step_id!r} cannot name a trace folder. Use letters, digits, '_', '-' and '.', starting with a letter or digit"
                )

    def require_supported_actions(self, actions: Sequence[Action]) -> None:
        for action in actions:
            if isinstance(action, OpenUrl):
                require_navigation(self.controls.surface)
            elif isinstance(action, Key):
                self.controls.surface.require_keys(action.keys)

    def edit(self, batch: Batch, change: Change, *, stop: bool, keep_hold: bool = False) -> EditResult:
        self.require_supported_actions(change.set)
        self.require_trace_ids([action.id for action in change.set])
        with self.cond:
            if self.halt_error is not None:
                raise self.halt_error
            if self.snapshot(batch).status not in (BatchStatus.RUNNING, BatchStatus.HELD):
                raise BatchEnded
            if keep_hold and self.held is not None:
                raise BatchHeld(self.held.step.id)
            queued = () if stop else tuple(self.queue)
            lineup = Lineup(queued, self.playing, tuple(result.step for result in self.results))
            merged, refused = merge(lineup, change, self.used | lineup.ids())
            if stop:
                self.discard(batch, cancelled=True)
            self.queue[:] = merged
            self.events += refused
            placed = {step.id for step in change.steps()} - lineup.started()
            batch.ids |= placed
            self.used |= placed
            if stop or change:
                self.held = None
            self.cond.notify_all()
            return EditResult(tuple(self.queue), tuple(refused))

    def pause(self, reason: str) -> None:
        require_reason(reason)
        with self.cond:
            self.pauses.add(reason)
            self.cond.notify_all()

    def resume(self, reason: str) -> None:
        require_reason(reason)
        with self.cond:
            self.pauses.discard(reason)
            self.cond.notify_all()

    def cancel(self, within_s: float) -> None:
        with self.cond:
            if self.batch is not None and self.snapshot(self.batch).status in (BatchStatus.RUNNING, BatchStatus.HELD):
                self.discard(self.batch, cancelled=True)
                self.held = None
            self.stopped.set()
            self.cond.notify_all()
            deadline = time.monotonic() + within_s
            while self.playing is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise RuntimeError(f"the playing action did not end within {within_s:g} s")
                self.cond.wait(left)

    def discard(self, batch: Batch, *, cancelled: bool) -> None:
        batch.discarded += tuple(self.queue)
        batch.cancelled = batch.cancelled or cancelled
        self.queue.clear()
        self.stopped.set()

    def halt(self, error: Exception) -> None:
        with self.cond:
            self.halt_locked(error)

    def halt_locked(self, error: Exception) -> None:
        if self.halt_error is not None:
            return
        if self.batch is not None and self.snapshot(self.batch).status in (BatchStatus.RUNNING, BatchStatus.HELD):
            self.batch.halted_by = error
            self.batch.discarded += tuple(self.queue)
        dropped = tuple(step.id for step in self.queue)
        self.halt_error = error
        self.queue.clear()
        self.held = None
        self.stopped.set()
        if dropped:
            self.events.append(StepsNotPlayed(dropped))
        self.events.append(Ended(error))
        self.cond.notify_all()

    def progress(self, batch: Batch) -> BatchResult:
        with self.cond:
            return self.snapshot(batch)

    def wait_batch(self, batch: Batch) -> BatchResult:
        with self.cond:
            while True:
                self.observe_state()
                snapshot = self.snapshot(batch)
                if snapshot.status is not BatchStatus.RUNNING:
                    return snapshot
                self.cond.wait(PLAYER_POLL_S)

    def snapshot(self, batch: Batch) -> BatchResult:
        if batch.final is not None:
            return batch.final
        own = batch.ids
        results = tuple(result for result in self.results if result.id in own)
        queued = tuple(step for step in self.queue if step.id in own)
        held = self.held if self.held is not None and self.held.id in own else None
        playing = self.playing if self.playing is not None and self.playing.id in own else None
        active = None if playing is None else ActiveStep(playing, time.monotonic() - self.started)
        if held is not None:
            pending = tuple(step for step in queued if step.id != held.id)
            return BatchResult(BatchStatus.HELD, results, held, pending, None, None)
        if playing is not None or queued:
            return BatchResult(BatchStatus.RUNNING, results, None, queued, active, None)
        if batch.halted_by is not None:
            status, error = BatchStatus.ENDED, batch.halted_by
        elif batch.cancelled:
            status, error = BatchStatus.STOPPED, None
        else:
            status, error = BatchStatus.COMPLETE, None
        batch.final = BatchResult(status, results, None, batch.discarded, None, error)
        return batch.final

    def wait_events(self, wait_s: float, *, until_idle: bool = False) -> None:
        require_wait(wait_s)
        deadline = time.monotonic() + wait_s
        with self.cond:
            self.observe_state()
            while (until_idle or not self.events) and not self.quit and self.news_can_come():
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self.cond.wait(min(left, PLAYER_POLL_S))
                self.observe_state()

    def take_report(self, state: SessionState) -> Report:
        with self.report_lock, self.cond:
            self.observe_state()
            events = tuple(self.events)
            del self.events[: len(events)]
            pending = tuple(step.id for step in self.queue)
            return Report(state, events, self.active_now(), pending, self.held, tuple(sorted(self.pauses)))

    def pointers_played(self) -> int:
        with self.cond:
            return self.pointers

    def shutdown(self, within_s: float) -> bool:
        with self.cond:
            self.quit = True
            self.stopped.set()
            self.cond.notify_all()
        if threading.current_thread() is not self.thread:
            self.thread.join(within_s)
        return not self.thread.is_alive()

    def news_can_come(self) -> bool:
        return self.seen.phase in OPENING_PHASES or self.active_locked()

    def active(self) -> bool:
        with self.cond:
            return self.active_locked()

    def active_locked(self) -> bool:
        if self.playing is not None:
            return True
        return self.may_begin()

    def may_begin(self) -> bool:
        if not self.queue or self.held is not None or self.pauses or self.halt_error is not None:
            return False
        return can_begin(self.queue[0], self.seen)

    def active_now(self) -> ActiveStep | None:
        if self.playing is None:
            return None
        return ActiveStep(self.playing, time.monotonic() - self.started)

    def observe_state(self) -> None:
        if self.halt_error is not None or self.quit:
            return
        restarts = self.session.capture_restarts()
        if len(restarts) > self.restarts_seen:
            self.events += [CaptureRestarted(restart) for restart in restarts[self.restarts_seen :]]
            self.restarts_seen = len(restarts)
            self.cond.notify_all()
        state = self.session.state()
        if state == self.seen:
            return
        self.seen = state
        self.events.append(StateChanged(state))
        if state.phase in ENDED_PHASES:
            error = self.error_for(state)
            self.halt_locked(error)
            self.ended_pending = error
        self.cond.notify_all()

    def run(self) -> None:
        while (item := self.next_item()) is not None:
            if isinstance(item, Exception):
                self.on_ended(item)
            else:
                self.play(*item)

    def next_item(self) -> tuple[Step, threading.Event] | Exception | None:
        with self.cond:
            while not self.quit:
                self.observe_state()
                if self.ended_pending is not None:
                    error, self.ended_pending = self.ended_pending, None
                    return error
                if self.may_begin():
                    return self.begin(self.queue.pop(0))
                self.cond.wait(PLAYER_POLL_S)
        return None

    def begin(self, step: Step) -> tuple[Step, threading.Event]:
        log.info("step %s starts: %s", step.id, step.action)
        self.playing = step
        self.started = time.monotonic()
        self.stopped = threading.Event()
        return step, self.stopped

    def play(self, step: Step, stopped: threading.Event) -> None:
        try:
            self.session.keepalive()
            value = step.action.run(self.controls_for(step), stopped)
        except PermissionMissing as lost:
            self.finish(step, None, lost, fatal=True, stopped=stopped.is_set())
        except Exception as error:
            log.exception("step %s failed", step.id)
            self.finish(step, None, error, fatal=False, stopped=stopped.is_set())
        else:
            ran_whole = not stopped.is_set()
            if ran_whole and needs_settle(step.action, value):
                stopped.wait(self.settle_s)
            self.finish(step, value, None, fatal=False, stopped=not ran_whole)

    def controls_for(self, step: Step) -> Controls:
        if self.trace_dir is None:
            return self.controls
        return replace(self.controls, trace_dir=self.trace_dir / step.id)

    def finish(self, step: Step, value: object, error: Exception | None, *, fatal: bool, stopped: bool) -> None:
        with self.cond:
            if isinstance(step.action, Pointer) and (error is None or isinstance(error, PointerFailed)):
                self.pointers += 1
            if error is None:
                status = StepStatus.STOPPED if stopped else StepStatus.DONE
            elif stopped and not fatal:
                status = StepStatus.STOPPED
            else:
                status = StepStatus.FAILED
            if status is StepStatus.FAILED:
                self.failures[step.id] = self.failures.get(step.id, 0) + 1
            result = StepResult(step, status, value, error, self.failures.get(step.id, 0))
            self.results.append(result)
            if fatal:
                self.halt_locked(error)
                self.ended_pending = error
            else:
                self.observe_state()
                if status is StepStatus.FAILED and self.halt_error is None:
                    self.queue.insert(0, step)
                    self.held = result
            self.events.append(StepEnded(result, held=self.held is result))
            self.playing = None
            log.info("step %s ends: %s", step.id, status.value)
            self.cond.notify_all()


def needs_settle(action: Action, value: object) -> bool:
    if isinstance(action, Wait):
        return False
    return not (isinstance(value, PointerEnd) and value.how is PointerHow.COMPLETE)
