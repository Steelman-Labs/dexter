import atexit
import importlib.metadata
import logging
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.context import RequestContext

from dexter_client import (
    CloseResult,
    Permission,
    PermissionMissing,
    ServerAddress,
    SessionHolder,
    check_hosted_key,
    hosted_models,
)
from dexter_client.discovery import CheckHostedKey, ListModels, Probe
from dexter_mcp.adapters import System
from dexter_mcp.config import (
    DISPLAY_CHANGED,
    DISTRIBUTION,
    LOG_RETENTION_S,
    NO_FORMS,
    SERVER_NAME,
    SETUP_FROM_ENVIRONMENT,
    SWITCHED_FORM,
    THIS_MAC_DONE,
    THIS_MAC_UNSUPPORTED,
    WAITLIST_OFFER_AFTER_POINTERS,
    instructions_for,
)
from dexter_mcp.forms import Ask, FormClosed
from dexter_mcp.local import LocalRuntime
from dexter_mcp.mouse_mode import MouseMode
from dexter_mcp.render import text_block
from dexter_mcp.setup import DisplayChange, SetupCancelled, SetupFlow
from dexter_mcp.tools import (
    CLOSE_TOOL,
    SESSION_TOOL_NAMES,
    SETUP_TOOL,
    SessionTools,
    SetupArgs,
    act_tool,
)
from dexter_mcp.waitlist import JoinWaitlist, Usage, join_waitlist, offer_waitlist
from dexter_setup.flow import Configuration, Selection, Source, commit
from dexter_setup.settings import SavedSetup
from mcp import types
from vla_client.session import Refused, probe_server

log = logging.getLogger(__name__)


def log_local_wait(waited_s: float) -> None:
    log.info("Waiting for the Dexter-1 server on this computer, %.0f s so far", waited_s)


def form_asker(context: RequestContext) -> Ask | None:
    client = context.session.client_params
    if client is None or client.capabilities.elicitation is None:
        return None

    async def ask(message: str, schema: dict) -> dict:
        result = await context.session.elicit_form(message, schema, related_request_id=context.request_id)
        if result.action != "accept" or result.content is None:
            raise FormClosed
        return result.content

    return ask


class App:
    def __init__(
        self,
        system: System,
        app_support: Path,
        logs: Path,
        configuration: Configuration,
        saved: SavedSetup | None,
        setup_note: str | None = None,
        probe: Probe = probe_server,
        check_key: CheckHostedKey = check_hosted_key,
        join: JoinWaitlist = join_waitlist,
        list_models: ListModels = hosted_models,
        *,
        takeover_s: float = 1.0,
        local_start_s: float = 0.0,
        mouse_mode: MouseMode = MouseMode.AUTO,
    ) -> None:
        self.mouse_mode = MouseMode(mouse_mode)
        self.system = system
        self.app_support = app_support
        self.usage = Usage(app_support)
        self.logs = logs
        self.saved = saved
        self.configuration = configuration
        self.setup_note = setup_note
        self.probe = probe
        self.check_key = check_key
        self.join = join
        self.list_models = list_models
        self.takeover_s = takeover_s
        self.local_start_s = local_start_s
        self.hosted = False
        self.local: LocalRuntime | None = None
        self.adapter = None
        self.holder: SessionHolder | None = None
        self.tools: SessionTools | None = None
        self.ask: Ask | None = None
        self.counted: CloseResult | None = None
        self.setup_lock = anyio.Lock()
        self.local_start_lock = anyio.Lock()
        if configuration.address is not None:
            self.configure(configuration.address, runs_here=configuration.runs_here)

    def configure(self, address: ServerAddress, *, runs_here: bool) -> None:
        self.close()
        if runs_here:
            if self.system.local is None:
                raise ValueError(THIS_MAC_UNSUPPORTED)
            self.local = self.system.local()
        self.hosted = address.hosted
        self.holder = None
        self.tools = None

    def session_tools(self, *, local_only: bool = False) -> SessionTools:
        address = None if local_only else self.configuration.address
        if self.tools is None or self.holder.address != address:
            if self.tools is not None and self.tools.held():
                raise Refused("Call close before switching the session mode.")
            if self.adapter is None:
                self.adapter = self.system.adapter()
            self.holder = SessionHolder(
                self.adapter, address, prompt=self.prompt_user, takeover_s=self.takeover_s
            )
            self.tools = SessionTools(self.holder, self.count_closed, mouse_mode=self.mouse_mode)
        return self.tools

    def prompt_user(self, permission: Permission) -> bool:
        ask = self.ask
        if ask is None:
            return False
        text = self.system.prompt_text(permission, self.system.launcher_app())
        try:
            answer = anyio.from_thread.run(ask, text, SWITCHED_FORM)
        except FormClosed:
            return False
        return answer["switched_on"]

    def count_closed(self, result: CloseResult) -> None:
        if result is self.counted:
            return
        self.counted = result
        if result.pointers_played:
            self.usage.add_pointers(result.pointers_played)

    def close_session(self) -> None:
        if self.holder is not None:
            result = self.holder.close()
            if result is not None:
                self.count_closed(result)

    def close(self) -> None:
        try:
            self.close_session()
        finally:
            if self.local is not None:
                local, self.local = self.local, None
                local.close()

    def tool_list(self) -> list[types.Tool]:
        return [act_tool(self.mouse_mode), CLOSE_TOOL, SETUP_TOOL]

    def configured(self) -> bool:
        return self.configuration.address is not None

    def check_setup(self) -> str:
        adapter = self.adapter if self.adapter is not None else self.system.adapter()
        lines = [f"adapter: {type(adapter).__name__}", f"mouse mode: {self.mouse_mode}"]
        if hasattr(adapter, "child_command"):
            lines.append(f"input: {getattr(adapter, 'input_backend', 'portal')}")
            lines.append(f"clipboard typing: {adapter.clipboard_typing}")
            lines.append(f"capture helper: {bool(shutil.which(adapter.child_command[0]))}")
        address = self.configuration.address
        if address is None:
            lines.append("model: unset")
            if self.mouse_mode is MouseMode.AUTO:
                lines.append("act with local_only=true works without a model")
        elif address.hosted:
            lines.append("model: hosted API configured (not contacted)")
        else:
            endpoint = urlsplit(address.url)
            if self.configuration.runs_here:
                lines.append("model endpoint: managed locally (act starts it)")
            elif endpoint.hostname in ("localhost", "127.0.0.1", "::1"):
                lines.append(f"model endpoint: loopback port {endpoint.port or (443 if endpoint.scheme == 'wss' else 80)}")
            else:
                lines.append("model endpoint: network")
            result = self.probe(address.url, address.key)
            lines.append(f"model probe: {result.outcome.value}")
        return "\n".join(lines)

    def session_mode(self, *, requested: bool | None) -> bool:
        held = self.tools is not None and self.tools.held()
        local_only = held and self.holder.address is None
        if requested is None:
            return local_only
        if not isinstance(requested, bool):
            raise ValueError("local_only must be a boolean")
        self.mouse_mode.check_local(local_only=requested)
        if held and requested != local_only:
            raise Refused("Call close before switching the session mode.")
        return requested

    async def call_tool(
        self, name: str, arguments: dict, ask: Ask | None
    ) -> list[types.ContentBlock] | types.CallToolResult:
        if name == SETUP_TOOL.name:
            if SetupArgs.model_validate(arguments).check:
                return [text_block(await anyio.to_thread.run_sync(self.check_setup))]
            async with self.setup_lock:
                return [text_block(await self.set_up(ask))]
        if name not in SESSION_TOOL_NAMES:
            raise ValueError(f"Unknown tool: {name}")
        done = None
        local_only = self.session_mode(requested=arguments.get("local_only") if name == "act" else None)
        if not local_only and not self.configured():
            if name == "close":
                return [text_block("no session was open")]
            async with self.setup_lock:
                done = None if self.configured() else await self.set_up(ask)
        tools = self.session_tools(local_only=local_only)
        if name == "act" and not local_only and self.local is not None and not tools.held():
            if self.local_start_lock.locked():
                raise Refused("Dexter-1 is already starting on this computer. Wait before retrying act.")
            async with self.local_start_lock:
                await anyio.to_thread.run_sync(self.local.ensure_running, self.local_start_s, log_local_wait)
        self.ask = ask
        deliberate_close = name == "close" and tools.held() and tools.ended_text() is None
        try:
            result = await tools.call(name, arguments)
        except PermissionMissing as error:
            app = await anyio.to_thread.run_sync(self.system.launcher_app)
            raise Refused(self.system.refusal_text(error, app)) from error
        if deliberate_close and not local_only and ask is not None:
            result = [*result, *await self.offer_waitlist(ask)]
        return result if done is None else [text_block(done), *result]

    async def offer_waitlist(self, ask: Ask) -> list[types.ContentBlock]:
        if self.hosted or await anyio.to_thread.run_sync(self.usage.waitlist_settled):
            return []
        if await anyio.to_thread.run_sync(self.usage.pointers_played) < WAITLIST_OFFER_AFTER_POINTERS:
            return []
        try:
            email = await offer_waitlist(ask, self.join)
        except FormClosed:
            return []
        await anyio.to_thread.run_sync(self.usage.settle_waitlist)
        if email is None:
            return []
        return [text_block(f"The user joined the waitlist for the Dexter-1 4B API. We will reply to {email}.")]

    async def local_note(self) -> str | None:
        if self.system.local is None:
            return None
        return await anyio.to_thread.run_sync(lambda: self.system.local().describe())

    async def set_up(self, ask: Ask | None) -> str:
        if self.configuration.source is Source.ENVIRONMENT:
            raise ValueError(SETUP_FROM_ENVIRONMENT)
        if ask is None:
            raise ValueError(NO_FORMS if self.setup_note is None else f"{self.setup_note} {NO_FORMS}")
        flow = SetupFlow(
            ask,
            self.probe,
            self.check_key,
            self.join,
            self.list_models,
            offer_this_computer=self.system.local is not None,
            offer_display_change=self.system.change_display is not None,
            local_note=await self.local_note(),
        )
        try:
            outcome = await flow.run(self.setup_note)
        except FormClosed as error:
            raise SetupCancelled from error
        finally:
            if flow.requested_email is not None:
                await anyio.to_thread.run_sync(self.usage.settle_waitlist)
        if isinstance(outcome, DisplayChange):
            await anyio.to_thread.run_sync(self.change_display)
            return DISPLAY_CHANGED
        selection: Selection = outcome
        self.configuration = commit(self.saved, self.configuration, selection)
        self.setup_note = None
        await anyio.to_thread.run_sync(
            lambda: self.configure(selection.address, runs_here=selection.runs_here)
        )
        address = selection.address
        if selection.runs_here:
            done = THIS_MAC_DONE
        elif address.hosted:
            done = "Dexter-1 is set up with the Steelman hosted API."
        else:
            done = f"Dexter-1 is set up with your own server at {address.url}."
        if flow.requested_email is not None:
            done += f" Your waitlist request was sent. We will reply to {flow.requested_email}."
        return done

    def change_display(self) -> None:
        self.close_session()
        self.holder = None
        self.tools = None
        self.system.change_display()


def delete_older_than(directory: Path, max_age_s: float, now: float) -> list[Path]:
    gone: list[Path] = []
    if not directory.exists():
        return gone
    for entry in sorted(directory.iterdir()):
        if now - newest_change(entry) > max_age_s:
            remove(entry)
            gone.append(entry)
    return gone


def newest_change(entry: Path) -> float:
    if entry.is_file():
        return entry.stat().st_mtime
    times = [path.stat().st_mtime for path in entry.rglob("*")]
    return max([entry.stat().st_mtime, *times])


def remove(entry: Path) -> None:
    if entry.is_file():
        entry.unlink()
        return
    shutil.rmtree(entry)


def delete_old_files(logs: Path) -> list[Path]:
    return delete_older_than(logs, LOG_RETENTION_S, time.time())


async def clean_old_files(app: App) -> None:
    try:
        await anyio.to_thread.run_sync(delete_old_files, app.logs)
    except Exception:
        log.exception("Deleting old logs failed")


@asynccontextmanager
async def app_lifespan(app: App) -> AsyncIterator[None]:
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(clean_old_files, app)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(app.close)


def build_server(app: App) -> Server:
    server = Server(
        SERVER_NAME,
        version=importlib.metadata.version(DISTRIBUTION),
        instructions=instructions_for(app.mouse_mode),
        lifespan=lambda _server: app_lifespan(app),
    )

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return app.tool_list()

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> list[types.ContentBlock] | types.CallToolResult:
        return await app.call_tool(name, arguments, form_asker(server.request_context))

    return server


async def serve(app: App) -> None:
    atexit.register(app.close)
    server = build_server(app)
    options = server.create_initialization_options()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, options)
