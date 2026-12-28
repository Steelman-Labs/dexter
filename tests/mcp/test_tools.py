import base64
import io
import os
import re
import socket
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path

import anyio
import pytest
from mcp.client.stdio import stdio_client
from PIL import Image

from dexter_client import Ended, KeyRefused, OpenUrl, Report, StepResult, StepStatus, TakeoverLost, UserTookControl
from dexter_client.actions import Click, Step
from dexter_mcp.config import INSTRUCTIONS, NAMED_KEYS
from dexter_mcp.render import build_content, result_line, shown_action
from dexter_mcp.tools import (
    TOOL_DEFINITIONS,
    ActArgs,
    KeyRefusedError,
    NoArgs,
    Pixels,
    PointerSpec,
    SessionTools,
    WaitSpec,
)
from dexter_setup.settings import Settings
from mcp import ClientSession, StdioServerParameters
from tests.adapters.chrome.test_chrome import Site
from tests.client.fake_helpers import wait_until
from tests.interfaces.protocol_fakes import FakeSessionServer
from tests.mcp.conftest import play_act
from vla_client.screen import CaptureRestart, ScreenPoint
from vla_client.session import ActionFailed, EndRule, Phase, Refused, SessionState
from vla_protocol import Rect

from .support import DISPLAY, NOTES, images_of, text_of

if sys.platform == "darwin":
    from dexter_adapter_mac.desktop import resolve_key
elif sys.platform == "win32":
    from dexter_adapter_windows.keyboard import resolve_key
else:
    from dexter_adapter_linux.keysyms import keysym_for_key as resolve_key

SKILL = Path(__file__).parents[2] / "plugins" / "dexter" / "skills" / "plan-with-the-vla" / "SKILL.md"


def call(tools: SessionTools, name: str, arguments: dict | None = None):
    if name == "close":
        NoArgs.model_validate(arguments or {})
        return anyio.run(tools.close_session)
    return anyio.run(play_act, tools, ActArgs.model_validate(arguments or {}))


def act(tools: SessionTools, **arguments):
    return call(tools, "act", {"wait_s": 0, **arguments})


def ready_session(tools: SessionTools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    act(tools)
    return thin


def played(thin, prefix: str) -> list[str]:
    return [entry for entry in thin.calls if entry.startswith(prefix)]


def test_the_instructions_name_the_tool_surface():
    text = " ".join(INSTRUCTIONS.split())
    assert "0.8b" not in INSTRUCTIONS.lower()
    assert "browser" not in INSTRUCTIONS.lower()
    assert "vla_" not in INSTRUCTIONS
    assert 'The news "session ready" names the model' in text
    assert "Give every action an id that is new in the session." in text
    assert "Use the pointer first." in text
    assert "took control" in text
    assert [tool.name for tool in TOOL_DEFINITIONS] == ["act", "close"]


def test_the_first_act_opens_a_session_and_lists_the_targets_once(tools, thin_factory):
    blocks = act(tools)
    text = text_of(blocks)
    assert "session opening: waiting for a worker" in text
    assert "display 0: 1512x982 at (0, 0)" in text
    assert "window 7: Notes 600x400 at (10, 20)" in text
    assert "frame: 1512x982 pixels showing 1512x982 at (0, 0) in screen points" in text
    assert len(images_of(blocks)) == 1
    assert "window 7" not in text_of(act(tools))
    assert len(thin_factory.made) == 1


@pytest.mark.parametrize(
    "action",
    [{"id": "s1", "tool": "pointer", "instruction": "Click Save"}, {"id": "s1", "tool": "click", "x": 1, "y": 1}],
)
def test_the_opening_act_refuses_actions_and_opens_nothing(tools, thin_factory, action):
    with pytest.raises(Refused, match="takes no actions"):
        act(tools, actions=[action])
    assert thin_factory.made == []


def test_a_pointer_action_sent_while_opening_plays_at_ready(tools, thin_factory):
    act(tools)
    text = text_of(act(tools, actions=[{"id": "s1", "tool": "pointer", "instruction": "Click Save"}]))
    assert "queued: s1 pointer instruction='Click Save'" in text
    thin = thin_factory.made[0]
    assert played(thin, "pointer:") == []
    threading.Timer(0.2, thin.ready).start()
    assert "news: session ready, model default-model" in text_of(call(tools, "act", {"wait_s": 5}))
    assert wait_until(lambda: played(thin, "pointer:Click Save"))


def test_a_session_that_fails_while_opening_lists_the_steps_that_did_not_play(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Click Save"}, {"id": "s2", "tool": "type", "text": "hi"}]
    threading.Timer(0.2, lambda: thin.set_state(SessionState(Phase.FAILED, "no worker"))).start()
    text = text_of(call(tools, "act", {"actions": actions, "wait_s": 5}))
    assert "news: queued steps did not play: s1, s2" in text
    assert text.count("session failed: no worker") == 2
    assert not played(thin, "pointer:") + played(thin, "type:")


def test_typing_and_a_shortcut_play_back_to_back(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    actions = [{"id": "s1", "tool": "type", "text": "hello"}, {"id": "s2", "tool": "key", "keys": ["cmd", "a"]}]
    act(tools, actions=actions)
    assert wait_until(lambda: "keys:cmd+a" in thin.calls)
    assert thin.calls.index("type:hello") < thin.calls.index("keys:cmd+a")


def test_raw_actions_take_pixels_of_the_last_frame(tools, thin_factory, desktop):
    ready_session(tools, thin_factory)
    act(tools, watch=7)
    actions = [
        {"id": "s1", "tool": "click", "x": 0, "y": 0, "count": 2},
        {"id": "s2", "tool": "drag", "x": 640, "y": 426, "to_x": 1279, "to_y": 852},
        {"id": "s3", "tool": "move", "x": 640, "y": 0},
    ]
    act(tools, actions=actions)
    assert wait_until(lambda: ("move", ScreenPoint(310, 20)) in desktop.events)
    events = desktop.events
    assert events[:5] == [
        ("move", ScreenPoint(10, 20)),
        ("down", "left", 1),
        ("up", "left", 1),
        ("down", "left", 2),
        ("up", "left", 2),
    ]
    assert ("move", ScreenPoint(310, 220)) in events
    assert ("up", "left", ScreenPoint(609, 419)) in events


def test_a_large_display_is_shrunk_and_its_pixels_still_land_on_the_right_point(tools, thin_factory, desktop):
    desktop.display = Rect(0, 0, 3008, 1692)
    ready_session(tools, thin_factory)
    text = text_of(act(tools))
    assert "frame: 2576x1449 pixels showing 3008x1692 at (0, 0)" in text
    act(tools, actions=[{"id": "s1", "tool": "click", "x": 1288, "y": 724}])
    assert wait_until(lambda: ("move", ScreenPoint(1504, 845)) in desktop.events)


def test_save_frame_writes_the_frame_file_and_attaches_no_image(tools, thin_factory, tmp_path):
    ready_session(tools, thin_factory)
    target = tmp_path / "frames" / "shot.jpg"
    blocks = act(tools, save_frame=str(target))
    assert images_of(blocks) == []
    text = text_of(blocks)
    assert "frame: 1512x982 pixels showing 1512x982 at (0, 0)" in text
    assert f"The frame JPEG is saved at {target}" in text
    assert target.read_bytes()[:2] == b"\xff\xd8"
    assert "frame is saved" not in text_of(act(tools))


def test_save_frame_into_a_directory_names_the_file_by_time(tools, thin_factory, tmp_path):
    ready_session(tools, thin_factory)
    blocks = act(tools, save_frame=str(tmp_path))
    assert images_of(blocks) == []
    saved = list(tmp_path.glob("frame-*.jpg"))
    assert len(saved) == 1
    assert f"The frame JPEG is saved at {saved[0]}" in text_of(blocks)


def test_a_saved_frame_keeps_the_full_display_size(tools, thin_factory, tmp_path, desktop):
    desktop.display = Rect(0, 0, 3008, 1692)
    ready_session(tools, thin_factory)
    target = tmp_path / "shot.jpg"
    text = text_of(act(tools, save_frame=str(target)))
    assert "frame: 3008x1692 pixels showing 3008x1692 at (0, 0)" in text
    with Image.open(target) as image:
        assert image.size == (3008, 1692)


def test_an_unwritable_save_frame_reports_the_error_and_keeps_the_frame(tools, thin_factory, tmp_path):
    ready_session(tools, thin_factory)
    target = tmp_path / "shot.jpg"
    target.mkdir()
    (target / "blocked").write_text("x")
    blocks = act(tools, save_frame=str(target / "blocked" / "shot.jpg"))
    text = text_of(blocks)
    assert "could not save the frame" in text
    assert len(images_of(blocks)) == 1
    assert "frame is saved" not in text


def test_a_pixel_outside_the_last_frame_is_refused_and_changes_nothing(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    actions = [{"id": "s1", "tool": "type", "text": "x"}, {"id": "s2", "tool": "click", "x": DISPLAY.w, "y": 1}]
    with pytest.raises(ValueError, match="1512x982"):
        act(tools, actions=actions)
    assert "type:x" not in thin.calls


def test_a_queued_raw_action_shows_its_screen_point(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    thin.block_play = True
    actions = [
        {"id": "s1", "tool": "pointer", "instruction": "Drag it"},
        {"id": "s2", "tool": "click", "x": 100, "y": 50, "button": "right"},
    ]
    assert "queued: s2 click right at screen point (100, 50)" in text_of(act(tools, actions=actions))
    act(tools, stop=True)


def test_a_failed_action_holds_until_an_act_with_a_change(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    thin.pointer_error = RuntimeError("no answer")
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Click"}, {"id": "s2", "tool": "type", "text": "later"}]
    act(tools, actions=actions)
    assert wait_until(lambda: "held: s1 failed: no answer" in text_of(act(tools)))
    assert "The next act with actions or remove plays on from the head of the queue." in text_of(act(tools))
    assert "type:later" not in thin.calls
    act(tools, remove=["s1"])
    assert wait_until(lambda: "type:later" in thin.calls)


def test_stop_empties_the_queue_and_stops_the_playing_action(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    thin.block_play = True
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Drag it"}, {"id": "s2", "tool": "type", "text": "b"}]
    act(tools, actions=actions)
    assert thin.play_started.wait(5)
    act(tools, stop=True)
    assert wait_until(lambda: "playing: nothing" in text_of(act(tools)))
    assert "type:b" not in thin.calls


def test_bad_arguments_are_refused(tools, thin_factory):
    ready_session(tools, thin_factory)
    with pytest.raises(ValueError, match="wait_s"):
        call(tools, "act", {"wait_s": 21})
    with pytest.raises(ValueError, match="id"):
        act(tools, actions=[{"tool": "type", "text": "x"}])
    with pytest.raises(ValueError, match="count"):
        act(tools, actions=[{"id": "s1", "tool": "click", "x": 1, "y": 1, "count": 4}])


def test_an_unknown_key_name_refuses_the_whole_act_and_nothing_plays(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    with pytest.raises(ValueError, match="unknown key"):
        act(tools, actions=[{"id": "s1", "tool": "type", "text": "a"}, {"id": "s2", "tool": "key", "keys": ["notakey"]}])
    assert wait_until(lambda: False, 0.2) is False
    assert "type:a" not in thin.calls


def test_an_id_that_ended_is_refused_in_the_news_and_the_new_actions_still_play(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    act(tools, actions=[{"id": "s1", "tool": "type", "text": "a"}])
    assert wait_until(lambda: "type:a" in thin.calls)
    assert wait_until(lambda: "playing: nothing" in text_of(act(tools)))
    text = text_of(act(tools, actions=[{"id": "s1", "tool": "type", "text": "b"}, {"id": "s2", "tool": "type", "text": "c"}]))
    assert "news: refused: set s1: it already ended. Give it a new id to play it again" in text
    assert wait_until(lambda: "type:c" in thin.calls)
    assert "type:b" not in thin.calls
    with pytest.raises(ValueError, match="'nope', which is not an action of this session"):
        act(tools, remove=["nope"])


def test_close_frees_and_a_later_act_opens_a_new_session(tools, thin_factory, adapter):
    act(tools)
    assert text_of(call(tools, "close")) == "session closed"
    assert not adapter.lock_state.held
    assert text_of(call(tools, "close")) == "no session was open"
    act(tools)
    assert len(thin_factory.made) == 2


def test_close_counts_only_the_pointer_actions_that_played(tools, thin_factory, closed_counts):
    thin = ready_session(tools, thin_factory)
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Click Save"}, {"id": "s2", "tool": "type", "text": "hi"}]
    act(tools, actions=actions)
    assert wait_until(lambda: "type:hi" in thin.calls)
    thin.pointer_error = RuntimeError("no answer")
    act(tools, actions=[{"id": "s3", "tool": "pointer", "instruction": "Click Open"}])
    assert wait_until(lambda: played(thin, "pointer:Click Open"))
    call(tools, "close")
    call(tools, "close")
    assert closed_counts == [1]


def test_an_ended_session_is_refused_until_close(tools, thin_factory, adapter):
    act(tools)
    thin_factory.made[0].set_state(SessionState(Phase.FAILED, "idle time passed"))
    assert wait_until(lambda: not adapter.lock_state.held)
    with pytest.raises(Refused, match="idle time passed.*Call close, then act"):
        act(tools)
    assert text_of(call(tools, "close")) == "session closed (session failed: idle time passed)"
    act(tools)
    assert len(thin_factory.made) == 2


def test_a_refused_key_fails_act_and_close_still_frees(tools, thin_factory, holder, adapter):
    act(tools)
    holder.current().note_refusal(KeyRefused("wrong key", 401))
    thin_factory.made[0].set_state(SessionState(Phase.FAILED, "the key was refused"))
    with pytest.raises(KeyRefusedError, match="Call setup"):
        act(tools)
    assert text_of(call(tools, "close")).startswith("session closed")
    assert wait_until(lambda: not adapter.lock_state.held)


def test_every_act_keeps_the_session_alive_and_close_does_not(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    before = thin.keepalives
    act(tools)
    assert before + 1 == thin.keepalives
    call(tools, "close")
    assert before + 1 == thin.keepalives


def test_act_shows_the_area_it_watches_enlarged(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    blocks = act(tools, watch={"x": 10, "y": 20, "w": 120, "h": 40})
    assert Rect(10, 20, 120, 40) == thin.frame_views[-1]
    (image,) = images_of(blocks)
    assert 1280 == Image.open(io.BytesIO(base64.b64decode(image.data))).size[0]
    assert "frame: 1280x427 pixels showing 120x40 at (10, 20)" in text_of(blocks)
    act(tools, watch=7)
    assert NOTES.rect == thin.frame_views[-1]


def test_a_window_that_is_not_visible_falls_back_to_the_main_display(tools, thin_factory):
    ready_session(tools, thin_factory)
    text = text_of(act(tools, watch=99))
    assert "no frame: no frame of 99, so this is the main display: window 99 is not visible" in text
    assert "frame: 1512x982 pixels" in text


def test_a_pointer_spec_ends_by_gesture_unless_it_names_an_end():
    spec = {"id": "s1", "tool": "pointer", "instruction": "Click Save"}
    default = PointerSpec(**spec).action(Pixels(None), DISPLAY)
    assert default.end is None
    assert "end=" not in shown_action(default, DISPLAY)
    release = PointerSpec(**spec, end="release").action(Pixels(None), DISPLAY)
    assert release.end is EndRule.RELEASE
    assert "end='release'" in shown_action(release, DISPLAY)
    assert EndRule.STATUS is PointerSpec(**spec, end="status").action(Pixels(None), DISPLAY).end
    with pytest.raises(ValueError, match="end"):
        PointerSpec(**spec, end="manual")


def test_a_pointer_spec_with_no_view_sees_the_first_display():
    spec = {"id": "s1", "tool": "pointer", "instruction": "Click Save"}
    assert PointerSpec(**spec).action(Pixels(None), DISPLAY).view == DISPLAY
    assert PointerSpec(**spec, view=7).action(Pixels(None), DISPLAY).view == 7


def test_every_key_name_the_texts_give_is_one_the_keyboard_takes():
    quoted = re.findall(r'\["([^\]]+)"\]', INSTRUCTIONS + SKILL.read_text())
    names = {name for group in quoted for name in re.split(r'",\s*"', group)}
    assert names
    for name in names | set(NAMED_KEYS):
        resolve_key(name)


INITIALIZE_WITHIN_S = 10.0
START_FAILS_WITHIN_S = 30.0
TOOLS = ["act", "close", "setup"]


def home_env(home) -> dict[str, str]:
    paths = {"HOME": str(home)}
    if sys.platform == "win32":
        paths |= {"USERPROFILE": str(home), "LOCALAPPDATA": str(home), "SYSTEMROOT": os.environ["SYSTEMROOT"]}
    return paths


def support_dir(home) -> Path:
    if sys.platform == "win32":
        return Path(home) / "Dexter"
    if sys.platform == "darwin":
        return Path(home) / "Library" / "Application Support" / "Dexter"
    return Path(home) / ".local" / "share" / "dexter"


async def initialize_with(env: dict[str, str], home: str):
    params = StdioServerParameters(command=sys.executable, args=["-m", "dexter_mcp"], env={**env, **home_env(home)})
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            with anyio.fail_after(INITIALIZE_WITHIN_S):
                init = await client.initialize()
                tools = await client.list_tools()
    return init, tools


async def initialize_against(server_url: str, home: str):
    return await initialize_with({"DEXTER_API_KEY": "any-key", "DEXTER_SERVER_URL": server_url}, home)


def listening_address(scheme: str) -> tuple[socket.socket, str]:
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()
    silent.setblocking(False)
    return silent, f"{scheme}://127.0.0.1:{silent.getsockname()[1]}"


def start_without_initialize(env: dict[str, str], home) -> subprocess.CompletedProcess:
    full_env = {**env, **home_env(home), "PATH": os.environ["PATH"]}
    return subprocess.run(
        [sys.executable, "-m", "dexter_mcp"],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=START_FAILS_WITHIN_S,
        check=False,
    )


@pytest.mark.parametrize("scheme", ["ws", "https"])
def test_iv8_initialize_answers_while_the_server_accepts_connections_and_never_replies(tmp_path, scheme):
    silent, server_url = listening_address(scheme)
    with silent:
        init, tools = anyio.run(initialize_against, server_url, str(tmp_path))
        with pytest.raises(BlockingIOError):
            silent.accept()
    assert ("dexter", version("dexter-mcp")) == (init.serverInfo.name, init.serverInfo.version)
    assert [tool.name for tool in tools.tools] == TOOLS


def test_a_bad_server_url_stops_the_start_with_the_reason(tmp_path):
    result = start_without_initialize({"DEXTER_SERVER_URL": "http://127.0.0.1:1"}, tmp_path)
    assert result.returncode != 0
    assert "ws://" in result.stderr


def test_without_a_server_url_or_a_saved_setup_the_mcp_starts_and_lists_the_tools(tmp_path):
    _, tools = anyio.run(initialize_with, {}, str(tmp_path))
    assert [tool.name for tool in tools.tools] == TOOLS
    assert not (support_dir(tmp_path) / "server.json").exists()


async def setup_with(env: dict[str, str], home: str) -> str:
    params = StdioServerParameters(command=sys.executable, args=["-m", "dexter_mcp"], env={**env, **home_env(home)})
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as client:
            with anyio.fail_after(INITIALIZE_WITHIN_S):
                await client.initialize()
                result = await client.call_tool("setup", {})
    return "\n".join(block.text for block in result.content if block.type == "text")


def broken_saved_setup(home) -> None:
    folder = support_dir(home)
    folder.mkdir(parents=True)
    (folder / "server.json").write_text("not json")


def test_the_environment_wins_over_the_saved_setup(tmp_path):
    broken_saved_setup(tmp_path)
    text = anyio.run(setup_with, {"DEXTER_SERVER_URL": "ws://127.0.0.1:1/ws"}, str(tmp_path))
    assert "so setup is off" in text


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("DEXTER_SERVER_URL", "DEXTER_API_KEY", "DEXTER_DEBUG_FRAMES"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    ("env", "url", "key"),
    [
        ({}, None, None),
        ({"DEXTER_SERVER_URL": ""}, None, None),
        (
            {"DEXTER_SERVER_URL": "ws://127.0.0.1:8765/ws", "DEXTER_API_KEY": "secret"},
            "ws://127.0.0.1:8765/ws",
            "secret",
        ),
        ({"DEXTER_SERVER_URL": "ws://127.0.0.1:8765/ws", "DEXTER_API_KEY": ""}, "ws://127.0.0.1:8765/ws", None),
    ],
)
def test_the_url_and_the_key_come_from_the_environment(monkeypatch, env, url, key):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    settings = Settings(_env_file=None)
    assert (settings.server_url, settings.api_key) == (url, key)


def test_a_capture_restart_is_news_and_the_pointer_action_it_broke_holds(tools, thin_factory):
    thin = ready_session(tools, thin_factory)
    thin.restarts.append(CaptureRestart("macOS ended the stream", 0.8, ended_by_system=True))
    assert "news: screen capture restarted after macOS ended it, in 0.8 s" in text_of(act(tools))
    thin.pointer_error = ActionFailed("screen capture restarted after macOS ended it")
    texts = [text_of(act(tools, actions=[{"id": "s1", "tool": "pointer", "instruction": "Click Save"}]))]

    def held() -> bool:
        texts.append(text_of(act(tools)))
        return "held: s1" in texts[-1]

    assert wait_until(held)
    assert "failed: screen capture restarted after macOS ended it; the batch is held at s1" in "\n".join(texts)


def test_the_news_of_a_session_that_ended_between_acts_comes_with_the_refusal(tools, thin_factory, adapter):
    thin = ready_session(tools, thin_factory)
    thin.set_state(SessionState(Phase.FAILED, "screen capture lost: Screen Recording is off"))
    assert wait_until(lambda: not adapter.lock_state.held)
    with pytest.raises(Refused) as refused:
        act(tools)
    assert (
        "Call close, then act to start a new session\nnews: session failed: screen capture lost: Screen Recording is off"
        in str(refused.value)
    )


def test_a_session_that_ended_shows_no_hold():
    step = Step("s1", Click(ScreenPoint(1, 1), id="s1"))
    held = StepResult(step, StepStatus.FAILED, None, RuntimeError("x"), 1)
    steps = {"s1": step}
    ended = Report(SessionState(Phase.FAILED, "screen capture lost: x"), (), None, ("s1",), held, ())
    assert "held:" not in text_of(build_content(ended, steps, DISPLAY, None, None))
    live = Report(SessionState(Phase.READY), (), None, ("s1",), held, ())
    assert "held: s1 failed: x" in text_of(build_content(live, steps, DISPLAY, None, None))
    assert "queued: s1 click left at screen point (1, 1)" in text_of(build_content(live, steps, DISPLAY, None, None))


def test_a_held_step_that_failed_more_than_once_says_how_often():
    step = Step("s1", Click(ScreenPoint(1, 1), id="s1"))
    steps = {"s1": step}
    once = Report(SessionState(Phase.READY), (), None, ("s1",), StepResult(step, StepStatus.FAILED, None, RuntimeError("x"), 1), ())
    thrice = Report(SessionState(Phase.READY), (), None, ("s1",), StepResult(step, StepStatus.FAILED, None, RuntimeError("x"), 3), ())
    assert "held: s1 failed: x. The next act" in text_of(build_content(once, steps, DISPLAY, None, None))
    assert "held: s1 failed: x, failed 3 times. The next act" in text_of(build_content(thrice, steps, DISPLAY, None, None))


@pytest.mark.parametrize(
    ("error", "line"),
    [
        (
            UserTookControl(SessionState(Phase.CLOSED, "the user took control of the mouse")),
            "session closed: the user took control of the mouse. Ask the user before you go on.",
        ),
        (
            TakeoverLost(RuntimeError("the event tap ended")),
            "session failed: Dexter can no longer see the user's mouse, so it stopped: the event tap ended. "
            "Ask the user before you go on.",
        ),
    ],
)
def test_a_takeover_and_a_lost_mouse_watch_end_the_session_with_the_same_advice(error, line):
    report = Report(SessionState(Phase.CLOSED), (Ended(error),), None, (), None, ())
    text = text_of(build_content(report, {}, DISPLAY, None, None))
    assert f"news: {line}" in text
    assert "Then call close, and the next act opens a new session" in text


def test_the_user_taking_the_mouse_stops_the_batch_and_frees_the_screen(tools, thin_factory, adapter, desktop):
    thin = ready_session(tools, thin_factory)
    thin.block_play = True
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Drag it"}, {"id": "s2", "tool": "type", "text": "later"}]
    act(tools, actions=actions)
    assert thin.play_started.wait(5)
    adapter.watches[-1].move(100.0, 1.2)
    assert wait_until(lambda: not adapter.lock_state.held)
    with pytest.raises(Refused) as refused:
        act(tools)
    assert "news: session closed: the user took control of the mouse. Ask the user before you go on." in str(refused.value)
    assert "type:later" not in thin.calls
    assert desktop.held_buttons == []
    closed = text_of(call(tools, "close"))
    assert closed == (
        "session closed (session closed: the user took control of the mouse. Ask the user before you go on. "
        "Then call close, and the next act opens a new session)"
    )


def test_a_wait_spec_passes_still_s_to_the_action_and_shows_it():
    spec = {"id": "s1", "tool": "wait", "seconds": 10}
    assert WaitSpec(**spec).action(Pixels(None), DISPLAY).still_s is None
    action = WaitSpec(**spec, still_s=2).action(Pixels(None), DISPLAY)
    assert action.still_s == 2
    assert shown_action(action, DISPLAY) == "wait seconds=10.0 still_s=2.0"
    with pytest.raises(ValueError, match="still_s"):
        WaitSpec(**spec, still_s=0)
    with pytest.raises(ValueError, match="still_s"):
        WaitSpec(**spec, still_s=11).action(Pixels(None), DISPLAY)


def test_navigation_never_runs_on_the_desktop(tools, thin_factory):
    ready_session(tools, thin_factory)
    with pytest.raises(Refused, match="background"):
        act(tools, actions=[{"id": "go", "tool": "open_url", "url": "https://example.org"}])


def test_background_arguments_are_advertised():
    schema = TOOL_DEFINITIONS[0].inputSchema
    assert "background_url" in schema["properties"]
    assert "open_url" in schema["properties"]["actions"]["items"]["discriminator"]["mapping"]


def test_hidden_chrome_through_stdio(tmp_path):
    async def run(model, url):
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "dexter_mcp"],
            env={**home_env(tmp_path), "DEXTER_SERVER_URL": model.url},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            opened = await client.call_tool("act", {"background_url": url, "wait_s": 1})
            assert not opened.isError, text_of(opened.content)
            assert images_of(opened.content)
            assert "Chrome" in text_of(opened.content)
            change = {"id": "go", "tool": "open_url", "url": url + "next"}
            changed = await client.call_tool("act", {"actions": [change]})
            assert not changed.isError, text_of(changed.content)
            assert "opened page" in text_of(changed.content)
            closed = await client.call_tool("close", {})
            assert "session closed" in text_of(closed.content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Site) as site, FakeSessionServer() as model:
        worker = threading.Thread(target=site.serve_forever)
        worker.start()
        try:
            anyio.run(run, model, f"http://127.0.0.1:{site.server_port}/")
        finally:
            site.shutdown()
            worker.join()


def test_stopped_navigation_never_claims_the_page_opened():
    step = Step("go", OpenUrl("https://example.org/", id="go"))
    stopped = StepResult(step, StepStatus.STOPPED, None, None, 0)
    assert result_line(stopped, None, held=False) == "stopped"


def test_background_instructions_explain_hidden_select_options():
    assert "native dropdown" in INSTRUCTIONS
    assert "arrow keys" in INSTRUCTIONS
