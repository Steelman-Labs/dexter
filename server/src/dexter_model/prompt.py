from __future__ import annotations

import re

# Dexter-1 treats a plain "Click" as a left click, but an explicit
# "Left-click" reliably makes it press the right button instead
# (issue #6: 0/12 correct for "Left-click ... once" on two servers,
# 12/12 for plain "Click"). Canonicalize explicit left-click phrasing
# to the plain form before the instruction reaches the model.
_LEFT_CLICK = re.compile(r"\bleft[-\s]click(s|ed|ing)?\b", re.IGNORECASE)
_LEFT_BUTTON = re.compile(r"\s+(?:with|using) the left (?:mouse )?button\b", re.IGNORECASE)
_QUOTED = re.compile(r'("[^"]*")')


def _plain_click(match: re.Match[str]) -> str:
    word = match.group(0)
    suffix = match.group(1) or ""
    if word.isupper():
        return "CLICK" + suffix.upper()
    if word[:1].isupper():
        return "Click" + suffix
    return "click" + suffix


def normalize_instruction(instruction: str) -> str:
    """Rewrite explicit left-click phrasing to a plain click.

    Quoted text names the target on screen, so it is left untouched:
    ``Click the "Left-click" button`` keeps its target name.
    """
    parts = _QUOTED.split(instruction)
    for index in range(0, len(parts), 2):
        parts[index] = _LEFT_BUTTON.sub("", _LEFT_CLICK.sub(_plain_click, parts[index]))
    return "".join(parts)


def split_baked_device(task: str) -> tuple[str | None, str]:
    baked_device = re.match(r"Device: (\S+)\. ", task)
    if baked_device is None:
        return None, task
    return baked_device.group(1), task[baked_device.end() :]


def format_task_prompt(task: str, device: str | None, width: int, height: int) -> str:
    baked_device, instruction = split_baked_device(task)
    device = baked_device if device is None else device
    prefix = f"Device: {device}. " if device else ""
    return f"{prefix}Screen: {width}x{height}. Task: {normalize_instruction(instruction)}"
