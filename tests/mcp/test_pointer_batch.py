import anyio
import pytest

from dexter_client import BatchStatus
from tests.client.fake_helpers import wait_until
from tests.mcp.support import text_of
from vla_client.session import PointerHow


def act(tools, **arguments):
    return text_of(anyio.run(tools.call, "act", {"wait_s": 0, **arguments}))


@pytest.mark.parametrize(
    ("how", "end", "retry_end"),
    [
        (PointerHow.IMPOSSIBLE, "status", PointerHow.COMPLETE),
        (PointerHow.TIMED_OUT, "release", PointerHow.RELEASED),
    ],
)
def test_failed_pointer_holds_input_until_a_successful_retry(tools, thin_factory, how, end, retry_end):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    thin.ends_with = how
    focus = {"id": "focus", "tool": "pointer", "instruction": "Click Search", "end": end}
    actions = [
        focus,
        {"id": "query", "tool": "type", "text": "bread"},
        {"id": "submit", "tool": "key", "keys": ["enter"]},
    ]
    act(tools, actions=actions)

    batch = tools.run.batch
    assert wait_until(lambda: batch.progress().status is not BatchStatus.RUNNING)
    assert batch.progress().status is BatchStatus.HELD
    assert f"held: focus failed: {how.value}" in act(tools)
    assert not any(call.startswith(("type:", "keys:")) for call in thin.calls)

    thin.ends_with = retry_end
    act(tools, actions=[focus])
    assert wait_until(lambda: batch.progress().status is BatchStatus.COMPLETE)
    assert thin.calls[-2:] == ["type:bread", "keys:enter"]
