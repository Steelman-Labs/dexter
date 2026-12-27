from threading import Event

import pytest

from dexter_client.keyboard import HeldKeys, resolve_chord


class RecordingKeyboard:
    def __init__(self):
        self.events = []
        self.stop = Event()

    def press(self, key):
        if key == "broken":
            raise OSError("press failed")
        self.events.append(("down", key))
        if key == "stop":
            self.stop.set()

    def release(self, key):
        self.events.append(("up", key))
        if key == "stuck":
            raise OSError("release failed")


def test_a_chord_releases_only_successful_presses_in_reverse_order():
    keyboard = RecordingKeyboard()
    keys = HeldKeys(keyboard)
    with pytest.raises(OSError, match="press failed"):
        keys.play(["ctrl", "shift", "broken"], keyboard.stop)
    assert keyboard.events == [("down", "ctrl"), ("down", "shift"), ("up", "shift"), ("up", "ctrl")]
    assert not keys.held


def test_a_failed_release_still_lifts_the_other_keys():
    keyboard = RecordingKeyboard()
    keys = HeldKeys(keyboard)
    with pytest.raises(OSError, match="release failed"):
        keys.play(["ctrl", "stuck"], keyboard.stop)
    assert keyboard.events[-2:] == [("up", "stuck"), ("up", "ctrl")]
    assert keys.held == ["stuck"]


def test_cancellation_between_presses_skips_the_remaining_keys():
    keyboard = RecordingKeyboard()
    keys = HeldKeys(keyboard)
    keys.play(["stop", "a"], keyboard.stop)
    keys.release_all()
    assert keyboard.events == [("down", "stop"), ("up", "stop")]


def test_platform_key_extensions_are_not_filtered_by_the_examples():
    assert resolve_chord(["extra"], {"extra": 42}.__getitem__) == [42]
