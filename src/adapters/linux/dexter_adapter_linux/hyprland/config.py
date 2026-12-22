TOOL_TIMEOUT_S = 3.0
FIRST_FRAME_WAIT_S = TOOL_TIMEOUT_S + 1
# A display that turns off or a busy compositor fails some captures. The session ends only when they keep failing.
CAPTURE_RETRY_FOR_S = 3.0
CAPTURE_RETRY_GAP_S = 0.2
STOP_JOIN_S = TOOL_TIMEOUT_S + 1
CURSOR_POLL_S = 0.04
# Integer cursor coordinates can differ by one pixel after scaling.
REACH_TOLERANCE_PX = 1
# A user's hand can carry the cursor off between a move and its check. Each try sets the cursor anew.
MOVE_TRIES = 3
# How far a hand can carry it in that gap. Farther off, the cursor is not where a click may go.
USER_DRIFT_PX = 32
# Hyprland reports a monitor's scale with two decimals, and its scales are steps of 1/120.
SCALE_ROUNDING = 0.005
SCALE_STEPS = 120

CLICK_HOLD_S = 0.03
CLICK_GAP_S = 0.05
DRAG_HOLD_S = 0.05
DRAG_STEP_S = 0.01
MAX_CLICK_COUNT = 3

BUTTON_CODES = {"left": 0x110, "right": 0x111}
AXIS_VERTICAL = 0
AXIS_SOURCE_WHEEL = 0
SCROLL_DISTANCE_PER_TICK = 15

TOOLS = ("grim",)
SESSION_VARIABLES = ("XDG_RUNTIME_DIR", "HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY")
# A silent compositor must not hold the input lock that the watch and teardown need.
WAYLAND_SYNC_S = 2.0
# Let the focused app take in a text keymap before its first character.
TEXT_KEYMAP_SETTLE_S = 0.03
TYPE_KEY_GAP_S = 0.005
# An X11 app asks for the keymap only when it handles the change, so a busy one reads its queued keys late.
TEXT_KEYMAP_HOLD_S = 0.2
