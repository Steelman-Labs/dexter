"""Choose smooth movement for Linux desktops."""

import os

from dexter_client.feedback import FeedbackDesktop
from vla_client.screen import Desktop


def with_feedback(desktop: Desktop, *, enabled_by_default: bool = True) -> Desktop:
    default = "1" if enabled_by_default else "0"
    if isinstance(desktop, FeedbackDesktop) or os.environ.get("DEXTER_SMOOTH_MOUSE", default) != "1":
        return desktop
    displays = getattr(getattr(desktop, "workspace", None), "available", ())
    return FeedbackDesktop(desktop, smooth=True, displays=displays)
