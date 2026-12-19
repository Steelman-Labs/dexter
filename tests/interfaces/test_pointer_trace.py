import json
import threading

import pytest

from tests.interfaces.protocol_fakes import FakeSessionServer, ready_api
from tests.interfaces.test_session import ready
from vla_client.session import ActionFailed, EndRule, PointerHow
from vla_client.trace import PointerTrace
from vla_protocol import ActionsMessage, ObsMessage, StepStatus

LEFT_DOWN = (0.5, 0.5, 1.0, 0.0, 0.0)
OPEN = (0.5, 0.5, 0.0, 0.0, 0.0)


def answering(rows, status=StepStatus.NONE):
    answered: set[str] = set()

    def on_message(conn, message) -> None:
        if not isinstance(message, ObsMessage) or message.jpeg is None or message.session_id in answered:
            return
        answered.add(message.session_id)
        conn.send(ActionsMessage(message.session_id, tuple(rows), message.frame_id + 2, message.frame_id, 1.0, status))

    return on_message


def rows_of(folder) -> list[dict]:
    return [json.loads(line) for line in (folder / "pointer.jsonl").read_text().splitlines()]


def test_the_trace_holds_a_row_per_event_and_every_frame_sent(session_on, tmp_path):
    rows = [LEFT_DOWN] * 2 + [(0.5, 0.5, 0.0, 0.0, 3.0)] + [OPEN] * 3
    with FakeSessionServer(on_message=answering(rows, StepStatus.COMPLETE)) as server:
        session = ready(session_on(ready_api(server.url)))
        trace = PointerTrace(tmp_path / "s1")
        end = session.play_pointer(
            "click Save", None, 5.0, threading.Event(), EndRule.STATUS, idle_s=2.0, idle_replays=1, trace=trace
        )
    written = rows_of(tmp_path / "s1")
    kinds = [row["kind"] for row in written]
    assert kinds[:3] == ["pointer_start", "try_start", "capture"]
    assert kinds[-1] == "pointer_end"
    start = written[0]
    assert (start["instruction"], start["timeout_s"], start["idle_s"], start["timeout_retries"], start["idle_replays"]) == (
        "click Save",
        5.0,
        2.0,
        0,
        1,
    )
    assert set(start["view"]) == {"x", "y", "w", "h"}
    assert (start["try"], [row["try"] for row in written[1:]]) == (0, [1] * (len(written) - 1))
    assert all(row["wall_t"] > 0 for row in written)
    assert [row["t"] for row in written] == sorted(row["t"] for row in written)
    presses = [row for row in written if row["kind"] == "press"]
    assert [(row["x"], row["y"], row["button"]) for row in presses] == [
        (press.point.x, press.point.y, press.button.value) for press in end.presses
    ]
    scrolls = [row for row in written if row["kind"] == "scroll"]
    assert [(row["x"], row["y"], row["ticks"]) for row in scrolls] == [
        (turn.point.x, turn.point.y, turn.ticks) for turn in end.scrolls
    ]
    assert scrolls
    frames = [row for row in written if row["kind"] == "frame"]
    assert frames
    for row in frames:
        assert row["file"] == f"try_1/{row['index']:05d}.jpg"
        assert (tmp_path / "s1" / row["file"]).read_bytes()[:2] == b"\xff\xd8"
    assert {path.name for path in (tmp_path / "s1" / "try_1").iterdir()} == {row["file"][6:] for row in frames}
    assert written[-1] == {**written[-1], "how": "complete", "acted": True, "tries": 1}


def test_a_try_played_again_writes_its_own_try_folder(session_on, tmp_path):
    with FakeSessionServer(on_message=answering([OPEN] * 3)) as server:
        session = ready(session_on(ready_api(server.url)))
        trace = PointerTrace(tmp_path / "s1")
        end = session.play_pointer("click", None, 3.0, threading.Event(), idle_s=0.2, timeout_retries=1, trace=trace)
    assert (end.how, end.tries) == (PointerHow.TIMED_OUT, 2)
    written = rows_of(tmp_path / "s1")
    assert [row["try"] for row in written if row["kind"] == "try_start"] == [1, 2]
    assert sorted(path.name for path in (tmp_path / "s1").glob("try_*")) == ["try_1", "try_2"]
    assert written[-1]["kind"] == "pointer_end"
    assert (written[-1]["how"], written[-1]["tries"], written[-1]["acted"]) == ("timed out", 2, False)


def test_a_failed_pointer_action_writes_the_error(session_on, tmp_path, monkeypatch):
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url)))

        def boom(*args):
            raise ActionFailed("the model broke")

        monkeypatch.setattr(session, "play_try", boom)
        with pytest.raises(ActionFailed):
            session.play_pointer("click", None, 5.0, threading.Event(), trace=PointerTrace(tmp_path / "s1"))
    written = rows_of(tmp_path / "s1")
    assert (written[-1]["kind"], written[-1]["error"]) == ("pointer_failed", "the model broke")


def test_a_trace_over_an_existing_folder_continues_the_try_numbers(tmp_path):
    PointerTrace(tmp_path / "s1").begin_try()
    PointerTrace(tmp_path / "s1").begin_try()
    assert sorted(path.name for path in (tmp_path / "s1").glob("try_*")) == ["try_1", "try_2"]


def test_the_frames_of_a_play_replayed_after_a_drop_do_not_overwrite_the_dropped_ones(session_on, tmp_path):
    holder = []

    def drop_then_answer(conn, message) -> None:
        if not isinstance(message, ObsMessage) or message.jpeg is None:
            return
        if conn is holder[0].connections[0] and conn.obs_seen == 4:
            conn.ws.close(1012, "moving")
        elif conn is not holder[0].connections[0] and conn.obs_seen == 1:
            conn.send(
                ActionsMessage(message.session_id, (OPEN,) * 3, message.frame_id + 2, message.frame_id, 1.0, StepStatus.COMPLETE)
            )

    with FakeSessionServer(on_message=drop_then_answer) as server:
        holder.append(server)
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 20.0, threading.Event(), EndRule.STATUS, trace=PointerTrace(tmp_path / "s1"))
    assert len(server.connections) == 2
    assert (end.how, end.tries) == (PointerHow.COMPLETE, 1)
    written = rows_of(tmp_path / "s1")
    files = [row["file"] for row in written if row["kind"] == "frame"]
    assert len(files) == len(set(files))
    assert [row["index"] for row in written if row["kind"] == "frame"].count(0) == 2
    assert all((tmp_path / "s1" / name).stat().st_size > 0 for name in files)
    assert sum(row["kind"] == "capture" for row in written) == 2


def test_a_refused_pointer_action_leaves_no_folder(session_on, tmp_path):
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url)))
        with pytest.raises(ValueError, match="idle_s"):
            session.play_pointer("click", None, 5.0, threading.Event(), idle_s=9.0, trace=PointerTrace(tmp_path / "s1"))
    assert not (tmp_path / "s1").exists()
