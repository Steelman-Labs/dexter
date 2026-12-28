from concurrent.futures import ThreadPoolExecutor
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


def test_a_chord_releases_attempted_presses_in_reverse_order():
    keyboard = RecordingKeyboard()
    keys = HeldKeys(keyboard)
    with pytest.raises(OSError, match="press failed"):
        keys.play(["ctrl", "shift", "broken"], keyboard.stop)
    assert keyboard.events == [("down", "ctrl"), ("down", "shift"), ("up", "broken"), ("up", "shift"), ("up", "ctrl")]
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


def test_release_does_not_wait_for_a_blocked_press():
    entered = Event()
    resume = Event()
    released = Event()

    class BlockedKeyboard(RecordingKeyboard):
        def press(self, key):
            if key == "a":
                entered.set()
                assert resume.wait(5)
            super().press(key)

        def release(self, key):
            super().release(key)
            if key == "ctrl":
                released.set()

    keyboard = BlockedKeyboard()
    chord = HeldKeys(keyboard)
    with ThreadPoolExecutor(max_workers=2) as pool:
        playing = pool.submit(chord.play, ["ctrl", "a", "b"], keyboard.stop)
        try:
            assert entered.wait(2)
            clearing = pool.submit(chord.release_all)
            assert released.wait(2)
        finally:
            resume.set()
        with pytest.raises(RuntimeError, match="Shortcut interrupted"):
            playing.result()
        clearing.result()
    assert keyboard.events == [("down", "ctrl"), ("up", "ctrl"), ("down", "a"), ("up", "a")]
    assert not chord.held
    assert not keyboard.stop.is_set()


def test_failed_acknowledgement_after_key_down_releases_the_key():
    class LostReply(RecordingKeyboard):
        def press(self, key):
            super().press(key)
            if key == 'a':
                raise OSError('lost acknowledgement')

    keyboard = LostReply()
    keys = HeldKeys(keyboard)
    with pytest.raises(OSError, match='lost acknowledgement'):
        keys.play(['ctrl', 'a'], keyboard.stop)
    assert keyboard.events == [('down', 'ctrl'), ('down', 'a'), ('up', 'a'), ('up', 'ctrl')]
    assert not keys.held
