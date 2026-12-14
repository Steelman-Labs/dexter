import pytest

from dexter_model.prompt import format_task_prompt, normalize_instruction


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        # The formulations from issue #6 that produced right clicks.
        ('Left-click the "Apply" button.', 'Click the "Apply" button.'),
        ('Left click the "Apply" button once.', 'Click the "Apply" button once.'),
        ('Click the "Apply" button with the left mouse button.', 'Click the "Apply" button.'),
        # Plain and right clicks already behave; leave them alone.
        ('Click the "Apply" button.', 'Click the "Apply" button.'),
        ('Right-click the "Apply" button.', 'Right-click the "Apply" button.'),
        # Quoted text names the on-screen target and must not change.
        ('Click the "Left-click" button.', 'Click the "Left-click" button.'),
        ('Left-click the "Left" button on the left.', 'Click the "Left" button on the left.'),
        # Case and verb forms are preserved.
        ("please left-click it", "please click it"),
        ("Left-clicking the icon opens it", "Clicking the icon opens it"),
    ],
)
def test_normalize_instruction(instruction: str, expected: str) -> None:
    assert normalize_instruction(instruction) == expected


def test_format_task_prompt_normalizes_left_click() -> None:
    prompt = format_task_prompt('Left-click the "Apply" button', "pc", 960, 512)
    assert prompt == 'Device: pc. Screen: 960x512. Task: Click the "Apply" button'


def test_format_task_prompt_keeps_baked_device() -> None:
    prompt = format_task_prompt('Device: mac. Left-click the "Apply" button', None, 960, 512)
    assert prompt == 'Device: mac. Screen: 960x512. Task: Click the "Apply" button'
