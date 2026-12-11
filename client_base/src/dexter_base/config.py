from vla_client.session import Phase, SessionState

LOG_RETENTION_S = 7 * 24 * 3600
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

MAX_WAIT_S = 20.0
MAX_POINTER_TIMEOUT_S = 60.0
SHUTDOWN_JOIN_S = 10.0
PLAYER_POLL_S = 0.05
OPENING_PHASES = (Phase.OPENING, Phase.RECONNECTING)
SHOWN_SIDE = 1280
IMAGE_MAX_SIDE = 2576
IMAGE_MAX_TOKENS = 4784
IMAGE_TOKEN_SIDE = 28
HAND_STOPPED_GAP_S = 0.25
TOOK_CONTROL = SessionState(
    Phase.CLOSED,
    "the user took control of the mouse. Ask the user before you go on. Then call close, and the next act opens a new "
    "session",
)

MAX_CLICK_COUNT = 3
DRAG_STEPS = 20
DRAG_STEP_S = 0.01
DRAG_HOLD_S = 0.1
