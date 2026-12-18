TOOL_TIMEOUT_S = 3.0
FIRST_FRAME_WAIT_S = TOOL_TIMEOUT_S + 1
STOP_JOIN_S = TOOL_TIMEOUT_S + 1
CURSOR_POLL_S = 0.04
# Integer cursor coordinates can differ by one pixel after scaling.
REACH_TOLERANCE_PX = 1
# Hyprland reports a monitor's scale with two decimals.
SCALE_ROUNDING = 0.005

CLICK_HOLD_S = 0.03
CLICK_GAP_S = 0.05
DRAG_HOLD_S = 0.05
DRAG_STEP_S = 0.01
MAX_CLICK_COUNT = 3

BUTTON_CODES = {"left": 0x110, "right": 0x111}
AXIS_VERTICAL = 0
AXIS_SOURCE_WHEEL = 0
SCROLL_DISTANCE_PER_TICK = 15

# Let the compositor deliver wtype's keymap before the first character.
WTYPE = ("wtype", "-s", "30")
WTYPE_LOCALE = "C.UTF-8"
TOOLS = ("grim", "wtype")
SESSION_VARIABLES = ("XDG_RUNTIME_DIR", "HYPRLAND_INSTANCE_SIGNATURE", "WAYLAND_DISPLAY")
# A silent compositor must not hold the input lock that the watch and teardown need.
WAYLAND_SYNC_S = 2.0
# wtype sleeps about 4 ms and makes round trips per character; long text goes in chunks.
TYPE_CHUNK_CHARS = 200
TYPE_S_PER_CHAR = 0.03
TYPE_POLL_S = 0.02
