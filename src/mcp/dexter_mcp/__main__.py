import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import anyio

from dexter_mcp.adapters import select_system
from dexter_mcp.config import LOG_FORMAT, LOGGER_NAMES
from dexter_mcp.mouse_mode import MouseMode
from dexter_mcp.paths import app_support_dir, logs_dir
from dexter_mcp.server import App, serve
from dexter_setup.flow import Source, load_configuration
from dexter_setup.settings import SavedSetup, Settings


def configure_process_log(directory: Path, logger_names: tuple[str, ...]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"dexter-mcp-{stamp}-{os.getpid()}.log"
    file_handler = logging.FileHandler(path)
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    for handler in (file_handler, stderr_handler):
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
    for name in logger_names:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        for handler in (file_handler, stderr_handler):
            logger.addHandler(handler)
    return path


def main() -> None:
    log = logging.getLogger(__name__)
    logs = logs_dir()
    log_path = configure_process_log(logs, LOGGER_NAMES)
    log.info("Log file %s", log_path)
    try:
        mouse_mode = MouseMode(os.environ.get("DEXTER_MOUSE_MODE", "auto"))
    except ValueError:
        raise SystemExit("DEXTER_MOUSE_MODE must be auto, vla-first or vla-only") from None
    settings = Settings()
    support = app_support_dir()
    saved = SavedSetup(support)
    configuration = load_configuration(settings, saved)
    setup_note = None
    if configuration.error is not None:
        if configuration.source is Source.ENVIRONMENT:
            raise SystemExit(configuration.error)
        log.error("%s", configuration.error)
        setup_note = configuration.error
    system = select_system(data_dir=support, logs=logs, local_server_from=settings.local_server_from)
    app = App(
        system,
        support,
        logs,
        configuration,
        None if configuration.source is Source.ENVIRONMENT else saved,
        setup_note,
        takeover_s=settings.takeover_s,
        local_start_s=settings.local_start_s,
        mouse_mode=mouse_mode,
    )
    anyio.run(serve, app)


if __name__ == "__main__":
    main()
