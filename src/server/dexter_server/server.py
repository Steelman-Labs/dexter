import asyncio
import hmac
import logging
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import click
from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request
from websockets.protocol import State

from dexter_server.config import (
    BUSY,
    CAPTURE_SIZES,
    CLOSE_TIMEOUT_S,
    IDLE_STOP_MIN,
    KEY_VARIABLE,
    LOG_FORMAT,
    MAX_MESSAGE_BYTES,
    MLX_DEVICE,
    NOT_FOUND,
    PING_S,
    SESSION_OVER,
    SETTINGS_FILE,
    SETTINGS_VARIABLE,
    WEBSOCKET_ROUTE,
    WRONG_KEY,
)
from dexter_server.model_settings import ModelSettings, ModelSettingsError, load_model_settings
from dexter_server.runner import ModelDirError, ModelRunner, Runner, download_model_dir
from dexter_server.session import CallClock, Connection, build_thin_config

log = logging.getLogger(__name__)
process_log = logging.getLogger("dexter_server")

STOPPING = "the server is stopping"


def is_websocket_route(request: Request) -> bool:
    parts = urlsplit(request.path)
    return parts.path == WEBSOCKET_ROUTE and not parts.query


def read_bearer(request: Request) -> str | None:
    headers = request.headers.get_all("Authorization")
    if len(headers) != 1:
        return None
    scheme, _, token = headers[0].partition(" ")
    return token if scheme == "Bearer" and token else None


def key_matches(offered: str | None, key: str) -> bool:
    return offered is not None and hmac.compare_digest(offered.encode(), key.encode())


class SessionServer:
    def __init__(self, runner: Runner, settings: ModelSettings, key: str | None, idle_stop_s: float | None):
        if key == "":
            raise ValueError("the key must be None or a non-empty string")
        self.runner = runner
        self.key = key
        self.thin_config = build_thin_config(runner.checkpoint, settings)
        self.thresholds = settings.step_status
        self.checked_sizes: set[tuple[int, int]] = set()
        self.clock = CallClock()
        self.occupant: ServerConnection | None = None
        self.clients: set[ServerConnection] = set()
        self.idle_stop_s = idle_stop_s
        self.loop = asyncio.get_running_loop()
        self.last_use = self.loop.time()
        self.stopped: asyncio.Future[str] = self.loop.create_future()

    def stop(self, reason: str = STOPPING) -> None:
        if not self.stopped.done():
            process_log.info("%s", reason)
            self.stopped.set_result(reason)

    def note_use(self) -> None:
        self.last_use = self.loop.time()

    async def stop_when_idle(self, idle_stop_s: float) -> None:
        while (left := self.last_use + idle_stop_s - self.loop.time()) > 0:
            await asyncio.sleep(left)
        self.stop(f"the server stopped after {idle_stop_s / 60:g} minutes without use")

    async def run(self, host: str, port: int, on_open: Callable[[], None]) -> None:
        async with listen(
            self.take_client,
            host,
            port,
            compression=None,
            max_size=MAX_MESSAGE_BYTES,
            ping_interval=PING_S,
            ping_timeout=PING_S,
            close_timeout=CLOSE_TIMEOUT_S,
        ):
            on_open()
            reason = await self.wait_stopped()
            await asyncio.gather(
                *(ws.close(SESSION_OVER, reason) for ws in list(self.clients))
            )

    async def wait_stopped(self) -> str:
        if self.idle_stop_s is None:
            return await self.stopped
        async with asyncio.TaskGroup() as tasks:
            self.note_use()
            idle = tasks.create_task(self.stop_when_idle(self.idle_stop_s))
            reason = await self.stopped
            idle.cancel()
        return reason

    async def take_client(self, ws: ServerConnection) -> None:
        refusal = self.refusal_for(ws)
        if refusal is not None:
            await ws.close(*refusal)
            return
        self.note_use()
        self.occupant = ws
        self.clients.add(ws)
        try:
            await self.serve_client(ws)
        finally:
            self.clients.discard(ws)
            if self.occupant is ws:
                self.occupant = None

    async def serve_client(self, ws: ServerConnection) -> None:
        try:
            first = await ws.recv(decode=False)
        except ConnectionClosed:
            return
        connection = Connection(
            ws, self.runner, self.thin_config, self.thresholds, self.checked_sizes, self.clock, self.note_use
        )
        await connection.serve(first)

    def refusal_for(self, ws: ServerConnection) -> tuple[int, str] | None:
        assert ws.request is not None
        if self.key is not None and not (
            is_websocket_route(ws.request)
            and key_matches(read_bearer(ws.request), self.key)
        ):
            return WRONG_KEY, "wrong or missing key"
        if not is_websocket_route(ws.request):
            return NOT_FOUND, f"the server speaks on {WEBSOCKET_ROUTE} only"
        if self.stopped.done():
            return SESSION_OVER, self.stopped.result()
        if self.occupant is not None and self.occupant.state is State.OPEN:
            return BUSY, "another client is connected to this server"
        return None


def read_key() -> str | None:
    key = os.environ.get(KEY_VARIABLE)
    if key == "":
        raise click.ClickException(
            f"{KEY_VARIABLE} is empty. Unset it to serve without a key."
        )
    return key


def read_idle_stop_s(idle_stop_min: float | None, *, keep_running: bool) -> float | None:
    if not keep_running:
        return (IDLE_STOP_MIN if idle_stop_min is None else idle_stop_min) * 60
    if idle_stop_min is not None:
        raise click.UsageError("Use --idle-stop-min or --keep-running, not both.")
    return None


def stop_on_signals(loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
    for stop_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(stop_signal, stop)
        except NotImplementedError:
            # The event loops of Windows have no add_signal_handler. A plain handler
            # runs in the main thread between bytecodes, so it hands the stop over.
            signal.signal(stop_signal, lambda *_: loop.call_soon_threadsafe(stop))


async def serve_until_stopped(
    runner: Runner, settings: ModelSettings, key: str | None, host: str, port: int, idle_stop_s: float | None
) -> None:
    server = SessionServer(runner, settings, key, idle_stop_s)
    stop_on_signals(asyncio.get_running_loop(), server.stop)
    keyed = "with a key" if key else "without a key"
    until = "keeps running" if idle_stop_s is None else f"stops after {idle_stop_s / 60:g} minutes without use"
    await server.run(
        host,
        port,
        lambda: process_log.info(
            "serving on ws://%s:%d%s, %s, %s", host, port, WEBSOCKET_ROUTE, keyed, until
        ),
    )


def load_runner(model_dir: Path, device: str) -> Runner:
    if device != MLX_DEVICE:
        return ModelRunner.load(model_dir, device, CAPTURE_SIZES)
    import mlx.core as mx  # noqa: PLC0415

    from dexter_server.mlx_runner import MlxRunner  # noqa: PLC0415

    return MlxRunner.load(model_dir, mx.float16, CAPTURE_SIZES)


@click.group()
def main() -> None:
    logging.basicConfig(
        level=logging.INFO, stream=sys.stderr, format=LOG_FORMAT, force=True
    )
    logging.getLogger("websockets").setLevel(logging.WARNING)


@main.command()
@click.option("--host", required=True)
@click.option("--port", required=True, type=click.IntRange(1, 65535))
@click.option(
    "--device",
    required=True,
    help=f"A torch device such as cuda:0 or xpu:0, or {MLX_DEVICE} for Apple silicon.",
)
@click.option(
    "--settings",
    "settings_path",
    envvar=SETTINGS_VARIABLE,
    type=click.Path(path_type=Path, dir_okay=False),
    help=f"A {SETTINGS_FILE} to serve in place of the model's own.",
)
@click.option(
    "--idle-stop-min",
    type=click.FloatRange(min=0, min_open=True),
    help=f"Stop after this many minutes without use. The default is {IDLE_STOP_MIN:g}.",
)
@click.option("--keep-running", is_flag=True, help="Never stop for lack of use.")
def serve(
    host: str, port: int, device: str, settings_path: Path | None, idle_stop_min: float | None, *, keep_running: bool
) -> None:
    idle_stop_s = read_idle_stop_s(idle_stop_min, keep_running=keep_running)
    key = read_key()
    try:
        model_dir = download_model_dir()
        settings_path = settings_path or model_dir / SETTINGS_FILE
        settings = load_model_settings(settings_path)
        process_log.info("model settings from %s: %s", settings_path, settings)
        runner = load_runner(model_dir, device)
    except (ModelDirError, ModelSettingsError) as error:
        raise click.ClickException(str(error)) from error
    process_log.info("loaded the model on %s", device)
    asyncio.run(serve_until_stopped(runner, settings, key, host, port, idle_stop_s))


if __name__ == "__main__":
    main()
