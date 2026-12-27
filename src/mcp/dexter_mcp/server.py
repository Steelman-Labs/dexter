import atexit
import importlib.metadata
import logging
import shutil
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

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
    BACKGROUND_VIEWPORT,
    DISPLAY_CHANGED,
    DISTRIBUTION,
    INSTRUCTIONS,
    LOCAL_SERVER_NOTICES,
    LOG_RETENTION_S,
    NO_FORMS,
    SERVER_NAME,
    SETUP_FROM_ENVIRONMENT,
    SWITCHED_FORM,
    THIS_MAC_DONE,
    THIS_MAC_UNSUPPORTED,
    WAITLIST_OFFER_AFTER_POINTERS,
)
from dexter_mcp.forms import Ask, FormClosed
from dexter_mcp.local import LocalRuntime
from dexter_mcp.render import text_block
from dexter_mcp.setup import DisplayChange, SetupCancelled, SetupFlow
from dexter_mcp.tools import (
    SESSION_TOOL_NAMES,
    SETUP_TOOL,
    TOOL_DEFINITIONS,
    ActArgs,
    NoArgs,
    SessionTools,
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
    ) -> None:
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
        self.local_notice: str | None = None
        self.opening = anyio.Lock()
        self.desktop_adapter = None
        self.holder: SessionHolder | None = None
        self.tools: SessionTools | None = None
        self.ask: Ask | None = None
        self.counted: CloseResult | None = None
        self.setup_lock = anyio.Lock()
        if configuration.address is not None:
            self.configure(configuration.address, runs_here=configuration.runs_here)

    def configure(self, address: ServerAddress, *, runs_here: bool) -> None:
        self.close()
        if runs_here:
            if self.system.local is None:
                raise ValueError(THIS_MAC_UNSUPPORTED)
            self.local = self.system.local()
        self.local_notice = None
        self.hosted = address.hosted
        self.holder = None
        self.tools = None

    def session_tools(self, background_url: str | None) -> SessionTools:
        if self.session_held():
            if background_url is not None and self.tools.ended_text() is None:
                raise Refused("Only the first act accepts background_url. Use open_url to navigate.")
            return self.tools
        if background_url is None:
            if self.desktop_adapter is None:
                self.desktop_adapter = self.system.adapter()
            adapter = self.desktop_adapter
        else:
            adapter = self.system.page_adapter(background_url, BACKGROUND_VIEWPORT)
        self.holder = SessionHolder(
            adapter, self.configuration.address, prompt=self.prompt_user, takeover_s=self.takeover_s
        )
        self.tools = SessionTools(self.holder, self.count_closed)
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
        return [*TOOL_DEFINITIONS, SETUP_TOOL]

    def configured(self) -> bool:
        return self.configuration.address is not None

    async def call_tool(
        self, name: str, arguments: dict, ask: Ask | None
    ) -> list[types.ContentBlock] | types.CallToolResult:
        if name == SETUP_TOOL.name:
            async with self.setup_lock:
                return [text_block(await self.set_up(ask))]
        if name not in SESSION_TOOL_NAMES:
            raise ValueError(f"Unknown tool: {name}")
        done = None
        if not self.configured():
            if name == "close":
                return [text_block("no session was open")]
            async with self.setup_lock:
                done = None if self.configured() else await self.set_up(ask)
        if name == "close":
            NoArgs.model_validate(arguments)
            return await self.close_tool(ask)
        request = ActArgs.model_validate(arguments)
        try:
            if self.opening.locked() and self.local is not None and not await anyio.to_thread.run_sync(self.session_held):
                raise Refused("Dexter-1 is already starting on this computer. Wait before retrying act.")
            async with self.opening:
                tools = self.session_tools(request.background_url)
                if self.local is not None and not tools.held():
                    start = await anyio.to_thread.run_sync(self.local.ensure_running, self.local_start_s, log_local_wait)
                    self.local_notice = LOCAL_SERVER_NOTICES.get(start, self.local_notice)
                self.ask = ask
                run, opened = await tools.prepare(request)
            result = await tools.act(request, run, opened=opened)
        except PermissionMissing as error:
            app = await anyio.to_thread.run_sync(self.system.launcher_app)
            raise Refused(self.system.refusal_text(error, app)) from error
        notice, self.local_notice = self.local_notice, None
        return [*(text_block(text) for text in (done, notice) if text is not None), *result]

    def session_held(self) -> bool:
        return self.tools is not None and self.tools.held()

    async def close_tool(self, ask: Ask | None) -> list[types.ContentBlock]:
        if self.holder is not None:
            self.holder.cancel_opening()
        if await anyio.to_thread.run_sync(self.session_held):
            tools = self.tools
        else:
            async with self.opening:
                tools = self.tools
                if tools is None or not tools.held():
                    return [text_block("no session was open")]
        deliberate = tools.ended_text() is None
        result = await tools.close_session()
        if deliberate and ask is not None:
            result = [*result, *await self.offer_waitlist(ask)]
        return result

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
        instructions=INSTRUCTIONS,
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
