"""The path from the NeuroKit plugin to a tool behind an MCP server.

The server runs in its own container and holds the tool's secret; see
``neurokit mcp``. Read ``load_server_tool`` first, then
``call_server_command``. An app.toml entry whose kind is "mcp" names a
foreign server, which answers in plain MCP; ``_foreign_reply`` turns
such a reply into a NeuroKit one, with the tools file's declared write
states.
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

from neurokit.answer import NOT_SENT, UNKNOWN, VERIFIED, Done, Fail
from neurokit.app.calls import REQUEST_META_KEY, Request, _to_fail
from neurokit.app.config import ToolRef
from neurokit.app.state import StateStore
from neurokit.server.runner import GRACE_SECONDS

# The key of the call's time left, in whole milliseconds, in its meta.
DEADLINE_META_KEY = "neurokit/deadline_ms"
# What fastmcp's client raises when the server cannot be reached, refuses
# the token, or drops the call. httpx2 is fastmcp's HTTP library.
_CALL_ERRORS = (MCPError, RuntimeError, httpx2.HTTPError)
# The write states a foreign command's policy may declare, keyed by when
# they apply. A foreign server never confirms its own change, so "sent"
# is not offered.
_FOREIGN_WRITES = {
    "success": {VERIFIED, UNKNOWN},
    "failure": {NOT_SENT, UNKNOWN},
}


@dataclass(frozen=True)
class ForeignPolicy:
    """What to say about one command on a foreign MCP server.

    The tools file's ``mcp`` block declares it, because a foreign server
    answers without NeuroKit's write state. ``success_write`` is the
    write state for a reply that does not fail; ``failure_code`` and
    ``failure_write`` are the code and write state for one that does.
    The defaults say unknown: the honest answer when the server never
    confirms.
    """

    success_write: str = UNKNOWN
    failure_code: str = "unexpected"
    failure_write: str = UNKNOWN


@dataclass(frozen=True)
class ServerTool:
    """A tool behind an MCP server: its URL, its token and its commands.

    ``tool`` is the tools file's tool name, which keys install.toml's
    ``tool_output_dirs``. ``commands`` maps each command's name to its
    tools file entry. ``kind`` is app.toml's: "neurokit" or "mcp".
    ``policies`` maps each command of a foreign tool to its declared
    reply policy, and is empty for a neurokit tool.
    """

    url: str
    token: str = field(repr=False)
    tool: str
    commands: Mapping[str, dict]
    kind: str = "neurokit"
    policies: Mapping[str, ForeignPolicy] = field(default_factory=dict)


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
    policies = (
        {
            name: _foreign_policy(name, entry)
            for name, entry in commands.items()
        }
        if ref.kind == "mcp"
        else {}
    )
    return ServerTool(
        url=values[0],
        token=values[1],
        tool=tools_file["tool"],
        commands=commands,
        kind=ref.kind,
        policies=policies,
    )


def _foreign_policy(
    command: str, entry: Mapping[str, object]
) -> ForeignPolicy:
    """Returns the declared reply policy for one foreign command.

    Args:
        command: The command name, for the refusal message.
        entry: The command's entry in the vendored tools file, whose
            optional ``mcp`` block declares the policy.

    Returns:
        The ForeignPolicy from the block, with unknown defaults for any
        key the author left out.

    Raises:
        ValueError: The block is not a mapping, names a key that is not
            one of the three policy keys, or gives a write state or code
            that the tools file cannot carry. The message names the
            command and the key.
    """
    block = entry.get("mcp", {})
    if not isinstance(block, dict):
        raise ValueError(f"{command}: mcp must be a table, not {block!r}")
    allowed = {"success_write", "failure_code", "failure_write"}
    unknown = sorted(set(block) - allowed)
    if unknown:
        raise ValueError(f"{command}: mcp has no {unknown[0]}")
    for key, states in _FOREIGN_WRITES.items():
        field_name = "success_write" if key == "success" else "failure_write"
        if field_name in block and block[field_name] not in states:
            raise ValueError(
                f"{command}: mcp {field_name} is {block[field_name]!r};"
                f" it is one of {', '.join(sorted(states))}"
            )
    if not isinstance(block.get("failure_code", ""), str):
        raise ValueError(f"{command}: mcp failure_code must be a string")
    return ForeignPolicy(
        **{key: block[key] for key in allowed if key in block}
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
    """Sends one call; a NeuroKit server also gets ctx and the time left.

    A mutating call stopped before it was sent says write not-sent. A
    call lost after it was sent is change-unknown when mutating, since
    its handler may have run. A foreign server gets neither meta key;
    its timeout still bounds the call.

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
                # A foreign server does not read the NeuroKit meta keys,
                # and some refuse calls that carry unknown ones, so only
                # a NeuroKit server gets them.
                meta=(
                    None
                    if tool.kind == "mcp"
                    else {
                        REQUEST_META_KEY: asdict(ctx),
                        DEADLINE_META_KEY: int(left * 1000),
                    }
                ),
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
    if tool.kind == "mcp":
        return _foreign_reply(
            result, mutating, tool.policies.get(command, ForeignPolicy())
        )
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


def _foreign_reply(
    result: object, mutating: bool, policy: ForeignPolicy
) -> object:
    """Returns the NeuroKit result for one foreign server's reply.

    A foreign reply carries no write state and no NeuroKit error code,
    so the reply's words become the result or the Fail message, and the
    command's declared policy fills in the state and code. A mutating
    command always comes back as Done, so the audit row in
    call_server_command sees the declared state.

    Args:
        result: The fastmcp call result, error or not.
        mutating: True when the tools file marks the command mutating.
        policy: The command's declared ForeignPolicy.

    Returns:
        The reply's text, or Done with the declared success_write when
        the command mutates.

    Raises:
        Fail: The server replied with an error; its code is the policy's
            failure_code and its write state the policy's failure_write.
    """
    text = _reply_text(result)
    if result.is_error:
        raise Fail(policy.failure_code, text, write=policy.failure_write)
    if mutating:
        return Done(text, write=policy.success_write)
    return text


def _reply_text(result: object) -> str:
    """Returns one reply's words, structured first, then text parts.

    Args:
        result: The fastmcp call result to read.

    Returns:
        The reply's structured result as text, joined text content
        parts, or empty text when the server sent none.
    """
    content = result.structured_content or {}
    if "result" in content:
        payload = content["result"]
        return payload if isinstance(payload, str) else json.dumps(payload)
    parts = [
        part.text
        for part in result.content
        if getattr(part, "type", "") == "text"
    ]
    return "\n".join(parts)
