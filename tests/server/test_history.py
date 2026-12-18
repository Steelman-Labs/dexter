from dexter_model.episode import ObservationHistory, obs_history_native_offsets


def history() -> ObservationHistory[str]:
    return ObservationHistory([-2, -1, 0], input_frame_stride_ms=0, frames_kept=4, control_hz=30)


def observe(buffer: ObservationHistory[str], count: int) -> None:
    for frame_id in range(count):
        buffer.append(f"frame-{frame_id}", [0.1 * frame_id, 0.0, 0.0], frame_id, frame_id / 30)


def test_rows_before_an_idle_gap_are_dropped_and_the_oldest_row_after_it_pads_the_window():
    buffer = history()
    observe(buffer, 5)
    buffer.append("frame-150", [0.5, 0.0, 0.0], 150, 150 / 30)
    buffer.append("frame-151", [0.6, 0.0, 0.0], 151, 151 / 30)

    window = buffer.read_window(6, click_hold_ms=100)

    assert [150, 150, 151] == window.frame_ids
    assert [5.0, 5.0, 151 / 30] == window.times


def test_a_full_window_captured_late_in_each_frame_keeps_every_row():
    buffer = history()
    for frame_id in range(3):
        late_s = 0.03 if frame_id == 2 else 0.0
        buffer.append(f"frame-{frame_id}", [0.0, 0.0, 0.0], frame_id, frame_id / 30 + late_s)

    window = buffer.read_window(2, click_hold_ms=100)

    assert [0, 1, 2] == window.frame_ids


def test_a_pointer_step_after_a_planner_pause_reads_only_the_last_two_seconds():
    buffer = ObservationHistory(
        obs_history_native_offsets(60, 1, 30, 30), input_frame_stride_ms=200, frames_kept=200, control_hz=30
    )
    for frame_id in range(42):
        buffer.append(f"frame-{frame_id}", [0.0, 0.0, 0.0], frame_id, frame_id / 30)
    for frame_id in range(319, 329):
        buffer.append(f"frame-{frame_id}", [0.0, 0.0, 0.0], frame_id, frame_id / 30)

    window = buffer.read_window(51, click_hold_ms=50)

    assert window.times[-1] - window.times[0] < buffer.horizon_s
    assert set(range(319, 329)) == set(window.frame_ids)
