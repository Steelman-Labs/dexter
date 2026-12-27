import os
from pathlib import Path

APP_NAME = "Dexter"
LOCAL_APP_DATA_VARIABLE = "LOCALAPPDATA"
LOCK_FILE_NAME = "screen.lock"
HOLDER_SEPARATOR = " "
HOLDER_READ_BYTES = 256
LOCK_BYTE_OFFSET = 1 << 20
DEAD_HOLDER_RELEASE_S = 5.0
DEAD_HOLDER_POLL_S = 0.05

INJECTED_MARKER = 0x44585452

WGC_FIRST_FRAME_TIMEOUT_S = 2.0
START_TIMEOUT_S = 5.0
STOP_JOIN_S = 5.0



def lock_directory() -> Path:
    local_app_data = os.environ.get(LOCAL_APP_DATA_VARIABLE)
    if not local_app_data:
        raise RuntimeError(f"{LOCAL_APP_DATA_VARIABLE} is not set, so the screen lock has no place to live")
    return Path(local_app_data) / APP_NAME
