"""The path from the NeuroKit plugin to a tool behind an MCP server.

The server runs in its own container and holds the tool's secret; see
``neurokit mcp``. Read ``load_server_tool`` first, then
``call_server_command``.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx2
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from mcp.shared.exceptions import MCPError

from neurokit.answer import NOT_SENT, UNKNOWN, Done, Fail
from neurokit.app.calls import REQUEST_META_KEY, Request, _to_fail
from neurokit.app.config import ToolRef
from neurokit.app.state import StateStore
from neurokit.server.runner import GRACE_SECONDS

# The key of the call's time left, in whole milliseconds, in its meta.
DEADLINE_META_KEY = "neurokit/deadline_ms"
# What fastmcp's client raises when the server cannot be reached, refuses
# the token, or drops the call. httpx2 is fastmcp's HTTP library.
_CALL_ERRORS = (MCPError, RuntimeError, httpx2.HTTPError)


@dataclass(frozen=True)
class ServerTool:
    """A tool behind an MCP server: its URL, its token and its commands.

    ``tool`` is the tools file's tool name, which keys install.toml's
    ``tool_output_dirs``. ``commands`` maps each command's name to its
    tools file entry.
    """

    url: str
    token: str = field(repr=False)
    tool: str
    commands: Mapping[str, dict]


@dataclass(frozen=True)
class ReturnedFile:
    """One file a command returned, as ``neurokit mcp`` checked it.

    ``path`` is relative to the server's output folder, such as
    ``req-0123456789abcdef/page.txt``. The server read ``size``, in bytes,
    and ``sha256`` from the file itself.
    """

    path: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class FilesReply:
    """A command's result and the files it returned beside it.

    call_server_command returns one for a reply that carries files.
    """

    result: object
    files: tuple[ReturnedFile, ...]


def load_server_tool(
    ref: ToolRef, app_dir: Path, environ: Mapping[str, str]
) -> ServerTool:
    """Returns the tool that an app.toml server entry names.

    The URL and token come from environ under the names in ref. A tools
    file that cannot be read raises OSError, and a malformed one raises
    ValueError or KeyError.

    Args:
        ref: The app.toml server entry, with the variable names and the
            tools file path.
        app_dir: The folder that the entry's tools file path is relative
            to.
        environ: The environment to read the URL and token variables from.

    Returns:
        The ServerTool with its URL, token and commands.

    Raises:
        ValueError: When the URL or token variable is unset or empty. The
            message names the variable.
    """
    values = []
    for name in (ref.server_url_env, ref.server_token_env):
        value = environ.get(name or "", "")
        if not value:
            raise ValueError(f"{name} is unset or empty")
        values.append(value)
    tools_file = json.loads((app_dir / ref.tools_file).read_text())
    commands = {entry["name"]: entry for entry in tools_file["commands"]}
    return ServerTool(
        url=values[0],
        token=values[1],
        tool=tools_file["tool"],
        commands=commands,
    )


async def call_server_command(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    *,
    tool: ServerTool,
    deadline: float,
    state: StateStore,
    clock: Callable[[], float] = time.time,
) -> object:
    """Runs a command on its server for the asking person, or raises Fail.

    deadline is a ``time.monotonic()`` value, and the server gets the
    time left. A mutating command's result comes back as Done, and a
    result with files as FilesReply. Each mutating call writes one audit
    row, even when refused or lost. So does a call whose reply carries a
    write, since the tools file can be older than the server's.

    Args:
        command: The tools file name of the command, such as add_note.
        args: The arguments to send, keyed by name.
        ctx: The Request for the person who asked.
        tool: The ServerTool that serves the command.
        deadline: The time the call must end by, as a time.monotonic()
            value.
        state: The store where the audit row is written.
        clock: Returns the current time in seconds, for the audit row.

    Returns:
        The command's result, as Done when its reply carries a write, or
        as FilesReply when it carries files.

    Raises:
        Fail: When no command has the name, or the call fails. Its code
            says why.
    """
    entry = tool.commands.get(command)
    if entry is None:
        raise Fail("invalid-request", "There is no command by that name.")
    mutating = not entry["annotations"]["readOnlyHint"]
    # An exception other than Fail keeps these, so the audit row says the
    # change is unknown.
    code, write = "unexpected", UNKNOWN if mutating else None
    try:
        result = await _send_call(
            command, args, ctx, tool, deadline, mutating=mutating
        )
        code = None
        write = result.write if isinstance(result, Done) else None
        return result
    except Fail as failure:
        code, write = failure.code, failure.write
        raise
    finally:
        if mutating or write is not None:
            state.record_audit(
                app=ctx.app,
                person=ctx.person,
                command=command,
                label="",
                code=code,
                write=write,
                now=clock(),
            )


async def _send_call(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    tool: ServerTool,
    deadline: float,
    *,
    mutating: bool,
) -> object:
    """Sends one call with ctx and the time left in its meta.

    A mutating call stopped before it was sent says write not-sent. A
    call lost after it was sent is change-unknown when mutating, since
    its handler may have run.

    Args:
        command: The tools file name of the command, such as add_note.
        args: The arguments to send, keyed by name.
        ctx: The Request that goes in the call's meta.
        tool: The ServerTool that serves the command.
        deadline: The time the call must end by, a time.monotonic() value.
        mutating: True when the command changes state.

    Returns:
        The command's result, as Done when its reply carries a write, or
        as FilesReply when it carries files.

    Raises:
        Fail: When the deadline passed before the call was sent, the server
            could not be reached, the server did not answer, or the server
            replied with an error. Its code says which.
    """
    not_sent = NOT_SENT if mutating else None
    late = Fail(
        "deadline-exceeded",
        "The deadline passed before the command was sent.",
        write=not_sent,
    )
    left = deadline - time.monotonic()
    if left <= 0:
        raise late
    sent = False
    try:
        # The client can raise again on close, replacing an error raised
        # inside this block, so the whole block is caught as one.
        async with Client(
            tool.url, auth=BearerAuth(tool.token), init_timeout=left
        ) as client:
            left = deadline - time.monotonic()
            if left <= 0:
                raise late
            sent = True
            result = await client.call_tool(
                command,
                dict(args),
                meta={
                    REQUEST_META_KEY: asdict(ctx),
                    DEADLINE_META_KEY: int(left * 1000),
                },
                # The server's handler may take GRACE_SECONDS past the
                # deadline to stop.
                timeout=left + GRACE_SECONDS + 1,
                raise_on_error=False,
            )
    except _CALL_ERRORS:
        if not sent:
            raise Fail(
                "not-ready",
                "The tool's server could not be reached.",
                write=not_sent,
            ) from None
        if mutating:
            raise Fail(
                "change-unknown",
                "The tool's server did not answer, so the change may or"
                " may not have been made. Check before trying again.",
                write=UNKNOWN,
            ) from None
        raise Fail("unexpected", "The tool's server did not answer.") from None
    content = result.structured_content or {}
    if result.is_error:
        if mutating and "code" not in content:
            # The server failed outside the handler's reply, so the change
            # may already be made.
            raise Fail(
                "change-unknown",
                "The tool's server failed, so the change may or may not"
                " have been made. Check before trying again.",
                write=UNKNOWN,
            )
        raise _to_fail(result.content, content)
    if "files" in content:
        files = tuple(ReturnedFile(**entry) for entry in content["files"])
        return FilesReply(content["result"], files)
    if "write" in content:
        return Done(content["result"], write=content["write"])
    return content["result"]
