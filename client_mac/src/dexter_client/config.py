from pathlib import Path

import Quartz
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from dexter_base.config import (
    DRAG_HOLD_S,
    DRAG_STEP_S,
    DRAG_STEPS,
    HAND_STOPPED_GAP_S,
    IMAGE_MAX_SIDE,
    IMAGE_MAX_TOKENS,
    IMAGE_TOKEN_SIDE,
    LOG_FORMAT,
    LOG_RETENTION_S,
    MAX_CLICK_COUNT,
    MAX_POINTER_TIMEOUT_S,
    MAX_WAIT_S,
    OPENING_PHASES,
    PLAYER_POLL_S,
    SHOWN_SIDE,
    SHUTDOWN_JOIN_S,
    TOOK_CONTROL,
)
from vla_client.session import Phase, SessionState

__all__ = [
    "API_SCHEME",
    "APP_NAME",
    "APP_SUFFIX",
    "app_support_dir",
    "DEFAULT_OWN_URL",
    "DISTRIBUTION",
    "DRAG_HOLD_S",
    "DRAG_STEP_S",
    "DRAG_STEPS",
    "HAND_STOPPED_GAP_S",
    "HOLDER_SEPARATOR",
    "HOSTED_URL",
    "IMAGE_MAX_SIDE",
    "IMAGE_MAX_TOKENS",
    "IMAGE_TOKEN_SIDE",
    "KEY_REFUSED_TEXT",
    "KEYCHAIN_ACCOUNT",
    "KEYCHAIN_SERVICE",
    "LOCAL_HOST",
    "LOCAL_PORT",
    "LOCAL_SERVER_POLL_S",
    "LOCK_FILE_NAME",
    "LOG_FORMAT",
    "LOG_RETENTION_S",
    "logs_dir",
    "MAX_CLICK_COUNT",
    "MAX_POINTER_TIMEOUT_S",
    "MAX_WAIT_S",
    "MLX_DEVICE",
    "MLX_MIN_MACOS",
    "NO_RESTART_TEXT",
    "OPENING_PHASES",
    "Phase",
    "PLAYER_POLL_S",
    "PROBE_MODULE",
    "PS_TIMEOUT_S",
    "PYOBJC_IMPORT_AND_EXIT_S",
    "RECONNECT_TEXT",
    "RUNS_HERE",
    "SELF_HOSTED_SCHEMES",
    "SERVER_PYTHON",
    "SERVER_SOURCE",
    "SessionState",
    "Settings",
    "SETUP_FILE",
    "SHOWN_SIDE",
    "SHUTDOWN_JOIN_S",
    "START_TIMEOUT_S",
    "STOP_JOIN_S",
    "STOP_WITHIN_S",
    "TAP_DISABLED_EVENTS",
    "TOOK_CONTROL",
    "USAGE_FILE",
    "UV_VARIABLE",
    "WAITLIST_TIMEOUT_S",
    "WAITLIST_URL",
    "WATCHED_EVENTS",
]

APP_NAME = "Dexter"


def app_support_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / APP_NAME


def logs_dir() -> Path:
    return Path.home() / "Library" / "Logs" / APP_NAME


class Settings(BaseSettings):

    model_config = SettingsConfigDict(env_prefix="DEXTER_", extra="ignore")

    server_url: str | None = None
    api_key: str | None = None
    takeover_s: float = Field(default=1.0, gt=0)
    local_server_from: str | None = None
    local_start_s: float = Field(default=1800.0, gt=0)

    @field_validator("server_url", "api_key", "local_server_from")
    @classmethod
    def read_empty_as_none(cls, value: str | None) -> str | None:
        return value or None


SELF_HOSTED_SCHEMES = ("ws://", "wss://")
API_SCHEME = "https://"
HOSTED_URL = "https://api.steelmanlabs.com"
WAITLIST_URL = "https://demo.steelmanlabs.com/waitlist"
WAITLIST_TIMEOUT_S = 15.0
DEFAULT_OWN_URL = "ws://127.0.0.1:8765/ws"

SETUP_FILE = "server.json"
USAGE_FILE = "usage.json"
KEYCHAIN_SERVICE = "Dexter"
KEYCHAIN_ACCOUNT = "api-key"
RUNS_HERE = "runs_here"

SERVER_SOURCE = "git+https://github.com/Steelman-Labs/dexter@v{version}#subdirectory=server"
SERVER_PYTHON = "3.13"
UV_VARIABLE = "UV"
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 8765
MLX_DEVICE = "mlx"
MLX_MIN_MACOS = 14
LOCAL_SERVER_POLL_S = 2.0
STOP_WITHIN_S = 10.0

DISTRIBUTION = "dexter-client"
LOCK_FILE_NAME = "screen.lock"
HOLDER_SEPARATOR = " "
KEY_REFUSED_TEXT = (
    "The server refused the API key. Call setup to enter a new key. "
    "If DEXTER_API_KEY is set in the environment of the dexter-mcp command, change it there instead and restart the MCP."
)
WATCHED_EVENTS = (
    Quartz.kCGEventMouseMoved,
    Quartz.kCGEventLeftMouseDown,
    Quartz.kCGEventLeftMouseUp,
    Quartz.kCGEventLeftMouseDragged,
    Quartz.kCGEventRightMouseDown,
    Quartz.kCGEventRightMouseUp,
    Quartz.kCGEventRightMouseDragged,
    Quartz.kCGEventOtherMouseDown,
    Quartz.kCGEventOtherMouseUp,
    Quartz.kCGEventOtherMouseDragged,
    Quartz.kCGEventScrollWheel,
)
TAP_DISABLED_EVENTS = (
    Quartz.kCGEventTapDisabledByTimeout,
    Quartz.kCGEventTapDisabledByUserInput,
)
START_TIMEOUT_S = 5.0
STOP_JOIN_S = 5.0

APP_SUFFIX = ".app"
PS_TIMEOUT_S = 5.0
PROBE_MODULE = "dexter_client.permissions"
PYOBJC_IMPORT_AND_EXIT_S = 10.0
NO_RESTART_TEXT = "If macOS offers Quit & Reopen, choose Later. Dexter-1 needs no restart."
RECONNECT_TEXT = (
    "Accessibility is on, but this running MCP started before it was on and cannot move the mouse yet. "
    "Reconnect the dexter MCP: in Claude Code, run /mcp, pick dexter and choose Reconnect. The conversation stays. "
    "Then call act again."
)
