"""The NeuroKit plugin inside Hermes: one Hermes tool per app command.

The plugin's ``register`` calls ``register_app`` once, when Hermes
loads the plugin. Each tool body runs its command through the in-process
server or on the command's MCP server, on the plugin's own event loop
thread. A server command's files go out with the turn's reply, as
``gateway/files.py`` says. Read ``register_app`` first, then
``_make_tool_handler``.
"""

import asyncio
import json
import os
import re
import threading
import time
from collections.abc import Callable, Coroutine
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from neurokit.answer import NOT_SENT, Done, Fail
from neurokit.app.app_tools import load_app_tools
from neurokit.app.approvals import AskStore, record_gateway_approval
from neurokit.app.calls import Request, call_command
from neurokit.app.config import load_app_config, load_install_config
from neurokit.app.mcp_server import ToolSet, build_server
from neurokit.app.server_calls import (
    FilesReply,
    ServerTool,
    call_server_command,
)
from neurokit.app.state import StateStore
from neurokit.gateway.asker import HermesAsker
from neurokit.gateway.files import (
    FilesSent,
    deliver_files,
    sweep_files_forever,
)
from neurokit.gateway.hooks import (
    CallRecord,
    ServedApp,
    TurnStore,
    check_tool_call,
    deliver_turn_files,
    digest_call_args,
    record_human_choice,
    remember_sender,
)

if TYPE_CHECKING:
    from fastmcp import FastMCP

_UNCHECKED = {
    "error": "This call was not checked by the app, so it was not run.",
    "code": "approval-unavailable",
    "write": NOT_SENT,
}
_DESCRIPTION = re.compile(r"^description:(.*)$", re.MULTILINE)
# The most a call to an MCP server may take, unless install.toml's
# tool_call_seconds names the tool. The server stops it sooner when the
# command's own deadline_ms is shorter.
_DEFAULT_CALL_SECONDS = 120
# Returns the coroutine that runs one checked call for the request.
_SendCall = Callable[[dict, Request, CallRecord], Coroutine[Any, Any, object]]


def register_app(ctx: object, settings_path: Path) -> None:
    """Registers the app that settings.json names with Hermes's ctx.

    It registers each skill, each command as a tool, then the four hooks,
    and starts the sweep of old returned files. A server's URL and token
    come from the gateway's environment, which start fills. A config error
    raises, and the plugin's ``register`` then blocks tools.

    Args:
        ctx: The Hermes plugin context that receives each registration.
        settings_path: The settings.json file that names the app folder
            and the install config.
    """
    settings = json.loads(settings_path.read_text())
    app_dir = Path(settings["app_dir"])
    app = load_app_config(app_dir / "app.toml")
    install = load_install_config(Path(settings["install"]))
    app_tools = load_app_tools(app_dir, app, os.environ)
    tools = ToolSet(app_tools.local_tools)
    loop = _start_loop_thread()
    server, state, asks = asyncio.run_coroutine_threadsafe(
        _open_app_server(tools, install.data_dir / "kit.db"), loop
    ).result()
    # The sweep runs until the gateway stops, and logs its own failures.
    asyncio.run_coroutine_threadsafe(sweep_files_forever(state), loop)
    definitions = {
        name: tools._find_definition(name) for name in tools._commands
    }
    for name, server_tool in app_tools.server_commands.items():
        definitions[name] = server_tool.commands[name]
    names = sorted(definitions)
    marked = (
        frozenset(
            name for name in tools._commands if tools._requires_approval(name)
        )
        | app_tools.approved_server_commands
    )
    read_only = frozenset(
        name
        for name in names
        if definitions[name]["annotations"]["readOnlyHint"]
    )
    skills = _find_skills(app_dir / app.skills)
    served = ServedApp(
        app_name=app.name,
        instructions=app.instructions,
        people_path=install.people,
        titles={name: definitions[name]["title"] for name in names},
        marked=marked,
        skill_names=tuple(name for name, _, _ in skills),
        turns=TurnStore(),
        output_dirs=tuple(install.tool_output_dirs.values()),
        read_only=read_only,
    )
    for name, path, description in skills:
        ctx.register_skill(name, path, description)
    for name in names:
        definition = definitions[name]
        server_tool = app_tools.server_commands.get(name)
        if server_tool is None:
            send = partial(_send_in_process, name, server=server)
        else:
            send = partial(
                _send_to_server,
                name,
                tool=server_tool,
                state=state,
                asks=asks,
                requires_approval=name in marked,
                output_dir=install.tool_output_dirs.get(server_tool.tool),
                delete_files=server_tool.tool in install.delete_files_from,
                call_seconds=install.tool_call_seconds.get(
                    server_tool.tool, _DEFAULT_CALL_SECONDS
                ),
                turns=served.turns,
            )
        ctx.register_tool(
            name=name,
            toolset=f"neurokit-{app.name}",
            schema={
                "name": name,
                "description": definition["description"],
                "parameters": definition["inputSchema"],
            },
            handler=_make_tool_handler(served, name, send=send, loop=loop),
            description=definition["description"],
        )
    # Hooks go last, so after a failed load the plugin's fallback hook is
    # the only one.
    ctx.register_hook("pre_llm_call", partial(remember_sender, served))
    ctx.register_hook("pre_tool_call", partial(check_tool_call, served))
    ctx.register_hook(
        "post_approval_response", partial(record_human_choice, served)
    )
    ctx.register_hook(
        "transform_llm_output", partial(deliver_turn_files, served)
    )


def _make_tool_handler(
    served: ServedApp,
    command: str,
    *,
    send: _SendCall,
    loop: asyncio.AbstractEventLoop,
) -> Callable[..., str]:
    """Returns the Hermes tool body that runs command for the turn's person.

    The body runs only a call that check_tool_call stored. It returns the
    result or the refusal as JSON text, since Hermes wants a string.

    Args:
        served: The app's ServedApp, which holds the stored turns.
        command: The name of the command that this tool body runs.
        send: Starts the checked call, in process or on an MCP server.
        loop: The event loop, on its own thread, that runs the call.

    Returns:
        The tool body. Hermes calls it with the arguments and gets JSON
        text back.
    """

    def run_command(args: dict, *, session_id: str = "", **_: object) -> str:
        """Runs the stored call on the plugin's loop and waits for it.

        Hermes calls it for each tool call. It runs only a call that
        check_tool_call stored, so an unchecked call gets the refusal in
        _UNCHECKED.

        Args:
            args: The tool arguments that Hermes passed for this call.
            session_id: The Hermes session that holds the stored call.

        Returns:
            The reply as JSON text: the result, or the error with its code
            and write outcome.
        """
        record = served.turns.take_call(
            session_id, command, digest_call_args(args)
        )
        if record is None:
            return json.dumps(_UNCHECKED)
        request = Request(
            person=record.turn.person,
            app=served.app_name,
            platform=record.turn.platform,
            conversation=record.turn.conversation,
            way_in="chat",
        )
        running = send(args, request, record)
        try:
            result = asyncio.run_coroutine_threadsafe(running, loop).result()
        except Fail as failure:
            content = {
                "error": failure.message,
                "code": failure.code,
                "write": failure.write,
            }
        else:
            if command in served.read_only:
                served.turns.record_last_read(
                    record.turn_id,
                    command,
                    record.args_digest,
                    record.turn_seq,
                )
            if isinstance(result, Done):
                content = {"result": result.result, "write": result.write}
            elif isinstance(result, FilesSent):
                content = {"result": result.result, "files": result.files}
            else:
                content = {"result": result}
        return json.dumps(content, ensure_ascii=False)

    return run_command


def _send_in_process(
    command: str,
    args: dict,
    request: Request,
    record: CallRecord,
    *,
    server: "FastMCP",
) -> Coroutine[Any, Any, object]:
    """Returns the call through the in-process server.

    A marked command's ask is answered from the record's approval choice.

    Args:
        command: The name of the command to run.
        args: The command's arguments from the model.
        request: Who asked, and through which platform.
        record: The stored call, with its approval choice.
        server: The in-process FastMCP server that runs the command.

    Returns:
        The coroutine that runs the call; it gives the result or raises
        Fail.
    """
    return call_command(
        command, args, request, HermesAsker(record), server=server
    )


async def _send_to_server(
    command: str,
    args: dict,
    request: Request,
    record: CallRecord,
    *,
    tool: ServerTool,
    state: StateStore,
    asks: AskStore,
    requires_approval: bool,
    output_dir: Path | None,
    delete_files: bool,
    call_seconds: int,
    turns: TurnStore,
) -> object:
    """Runs the call on the command's MCP server, audited in state.

    A call that needs approval and has no recorded yes is refused before
    the server is called. The call gets at most call_seconds. Returned
    files are queued for the reply of the record's session.

    Args:
        command: The name of the command to run.
        args: The command's arguments from the model.
        request: Who asked, and through which platform; sent to the
            server.
        record: The stored call, with its approval choice and session.
        tool: The server's URL, token and commands.
        state: kit.db's store, which gets the audit row and the files.
        asks: kit.db's store for approval asks.
        requires_approval: True when app.toml's approve list names command.
        output_dir: Where the tool's output folder is mounted here, or
            None when install.toml names none.
        delete_files: True when install.toml deletes this tool's files,
            so the sweep deletes each one an hour after it comes back.
        call_seconds: The most seconds the call may take, from the tool's
            tool_call_seconds entry or _DEFAULT_CALL_SECONDS.
        turns: The turn store that queues the reply lines.

    Returns:
        The command's result, as Done or FilesSent when it has a write or
        files.

    Raises:
        Fail: When approval is refused or missing, the call fails, or files
            come back from a tool with no output folder or from outside it.
    """
    label = ""
    if requires_approval:
        label = _require_served_approval(
            command, request, record, tool=tool, state=state, asks=asks
        )
    result = await call_server_command(
        command,
        args,
        request,
        tool=tool,
        deadline=time.monotonic() + call_seconds,
        state=state,
        approval_label=label,
    )
    if not isinstance(result, FilesReply):
        return result
    if output_dir is None:
        raise Fail(
            "unexpected",
            "The app names no output folder for this tool, so its files"
            " cannot be sent.",
        )
    return deliver_files(
        result,
        request,
        session_id=record.session_id,
        output_dir=output_dir,
        state=state,
        turns=turns,
        delete_files=delete_files,
    )


def _require_served_approval(
    command: str,
    request: Request,
    record: CallRecord,
    *,
    tool: ServerTool,
    state: StateStore,
    asks: AskStore,
) -> str:
    """Returns the approval label for a served call, or raises Fail.

    Only a refused mutating call gets an audit row here, since the server
    call that would audit it never runs.

    Args:
        command: The name of the command to run.
        request: Who asked, and through which platform.
        record: The stored call, with the person's choice.
        tool: The server's commands, with their titles and hints.
        state: kit.db's store, which gets the audit row.
        asks: kit.db's store for approval asks.

    Returns:
        The label for the audit row of the call.

    Raises:
        Fail: With code declined or approval-unavailable.
    """
    entry = tool.commands[command]
    mutating = not entry["annotations"]["readOnlyHint"]
    try:
        return record_gateway_approval(
            command, entry["title"], request, record.choice, asks=asks
        )
    except Fail as failure:
        if mutating:
            state.record_audit(
                app=request.app,
                person=request.person,
                command=command,
                label="",
                code=failure.code,
                write=failure.write,
                now=time.time(),
            )
        raise


def _start_loop_thread() -> asyncio.AbstractEventLoop:
    """Runs a new event loop on a daemon thread and returns the loop.

    kit.db's connections refuse other threads, so every call runs here.

    Returns:
        The event loop, already running on its daemon thread.
    """
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=loop.run_forever, name="neurokit-calls", daemon=True
    )
    thread.start()
    return loop


async def _open_app_server(
    tools: ToolSet, db_path: Path
) -> tuple["FastMCP", StateStore, AskStore]:
    """Opens kit.db on the loop's thread; returns server, state and asks.

    Calls to MCP servers write their audit and ask rows to the same stores.

    Args:
        tools: The app's in-process commands.
        db_path: The kit.db file.

    Returns:
        The in-process FastMCP server, kit.db's state store and ask store.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    state = StateStore(db_path)
    asks = AskStore(db_path)
    server = build_server(tools, state=state, asks=asks)
    return server, state, asks


def _find_skills(skills_dir: Path) -> list[tuple[str, Path, str]]:
    """Returns each skill's folder name, SKILL.md path and description.

    register_app calls it once when the app loads, so a skill added
    later waits for the next load. A file that cannot be read raises,
    which stops the app from loading.

    Args:
        skills_dir: The folder whose subfolders each hold a SKILL.md.

    Returns:
        One tuple per skill, in path order. The description is empty when
        the file has no description line.
    """
    skills = []
    for path in sorted(skills_dir.glob("*/SKILL.md")):
        found = _DESCRIPTION.search(path.read_text())
        description = found.group(1).strip() if found else ""
        skills.append((path.parent.name, path, description))
    return skills
