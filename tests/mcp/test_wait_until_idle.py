
import anyio

from tests.mcp.support import text_of


def act(tools, **args):
    return text_of(anyio.run(tools.call, "act", {"wait_s": 0, **args}))


def test_idle_stops_on_a_held_step(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    thin.pointer_error = RuntimeError("no target")
    report = act(
        tools,
        wait_until="idle",
        wait_s=3,
        actions=[
            {"tool": "pointer", "id": "select", "instruction": "Click it"},
            {"tool": "type", "id": "later", "text": "bread"},
        ],
    )
    assert "held: select" in report
    assert "type:bread" not in thin.calls


def test_idle_includes_both_results_in_order(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    report = act(tools, wait_until="idle", wait_s=4, actions=[
        {"id": "first", "tool": "type", "text": "bread"},
        {"id": "last", "tool": "key", "keys": ["enter"]},
    ])
    assert thin.calls[-2:] == ["type:bread", "keys:enter"]
    assert report.index("news: first") < report.index("news: last")
    assert "playing: nothing" in report


def test_zero_wait_still_returns_while_the_model_is_playing(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    thin.block_play = True
    act(tools, wait_until="idle", wait_s=0, actions=[
        {"tool": "pointer", "id": "p", "instruction": "Click Save"}
    ])
    assert thin.play_started.wait(2)
    assert "playing: p" in act(tools, wait_until="idle", wait_s=0)
    act(tools, stop=True, wait_s=2)


def test_idle_returns_while_the_queue_is_paused(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    session = tools.run.session
    session.pause("user")
    act(tools, wait_until="idle", wait_s=2, actions=[{"id": "t", "tool": "type", "text": "bread"}])
    assert "type:bread" not in thin.calls
    session.resume("user")
    assert "news: t" in act(tools, wait_until="idle", wait_s=2)
