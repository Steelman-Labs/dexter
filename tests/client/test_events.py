import dataclasses

from dexter_client.actions import Step, Type
from dexter_client.events import (
    BatchResult,
    BatchStatus,
    Ended,
    Event,
    Refusal,
    RefusalReason,
    Report,
    StepResult,
    StepsNotPlayed,
    StepStatus,
)
from vla_client.session import Phase, SessionState


def test_events_are_plain_data_with_no_text():
    for cls in (Ended, StepsNotPlayed, Refusal, StepResult, Report, BatchResult):
        assert dataclasses.is_dataclass(cls)
        assert not hasattr(cls, "shown")
    assert issubclass(Ended, Event)
    assert issubclass(StepsNotPlayed, Event)


def test_a_refusal_names_the_kind_the_id_and_the_reason():
    refusal = Refusal("set", "s1", RefusalReason.ENDED)
    assert (refusal.kind, refusal.id, refusal.reason) == ("set", "s1", RefusalReason.ENDED)
    assert {reason.name for reason in RefusalReason} == {"PLAYING", "ENDED"}


def test_a_step_result_carries_the_step_status_value_and_error():
    step = Step("s1", Type("a"))
    error = RuntimeError("boom")
    result = StepResult(step, StepStatus.FAILED, None, error, 1)
    assert result.id == "s1"
    assert result.error is error
    assert {status.name for status in StepStatus} == {"DONE", "FAILED", "STOPPED"}


def test_a_batch_result_status_names_every_way_a_batch_ends():
    assert {status.name for status in BatchStatus} == {"RUNNING", "HELD", "COMPLETE", "STOPPED", "ENDED"}
    result = BatchResult(BatchStatus.COMPLETE, (), None, (), None, None)
    assert result.status is BatchStatus.COMPLETE
    assert SessionState(Phase.READY).phase is Phase.READY
