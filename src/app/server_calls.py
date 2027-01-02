"""The path from the NeuroKit plugin to a tool behind an MCP server.

The server runs in its own container and holds the tool's secret; see
``neurokit mcp``. Read ``load_server_tool`` first, then
``call_server_command``. An app.toml entry whose kind is "mcp" names
an imported server, which answers in plain MCP;
``_convert_imported_reply`` turns such a reply into a NeuroKit one, with
the tools file's declared failure policy.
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
# The write states an imported command may declare for a failed call. A
# successful imported call is always unknown, since no reply reads the
# change back.
_IMPORTED_FAILURE_WRITES = {NOT_SENT, UNKNOWN}
# The most reply text, in UTF-8 bytes, that reaches the model. It matches
# the output limit of ``neurokit mcp``.
_MAX_REPLY_BYTES = 64 * 1024
_CUT_NOTE = "\n[reply cut at 64 KiB]"


@dataclass(frozen=True)
class ImportedCommandPolicy:
    """What to say about one command on an imported MCP server.

    The tools file's ``mcp`` block declares it, because an imported server
    answers without NeuroKit's error code and write state.
    ``failure_code`` and ``failure_write`` are the code and write state
    for an error reply to a mutating command. Left out, they are
    ``unexpected`` and ``unknown``.
    """

    failure_code: str = "unexpected"
    failure_write: str = UNKNOWN


@dataclass(frozen=True)
class ServerTool:
    """A tool behind an MCP server: its URL, its token and its commands.

    ``tool`` is the tools file's tool name, which keys install.toml's
    ``tool_output_dirs``. ``commands`` maps each command's name to its
    tools file entry. ``kind`` is app.toml's: "neurokit" or "mcp".
    ``policies`` maps each command of an imported tool to its declared
    reply policy, and is empty for a neurokit tool.
    """

    url: str
    token: str = field(repr=False)
    tool: str
    commands: Mapping[str, dict]
    kind: str = "neurokit"
    policies: Mapping[str, ImportedCommandPolicy] = field(default_factory=dict)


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
            name: _read_imported_policy(name, entry)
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


def _read_imported_policy(
    command: str, entry: Mapping[str, object]
) -> ImportedCommandPolicy:
    """Returns the declared failure policy for one imported command.

    Args:
        command: The command name, for the refusal message.
        entry: The command's entry in the vendored tools file, whose
            optional ``mcp`` block declares the policy.

    Returns:
        The ImportedCommandPolicy from the block, with the defaults for any key
        the author left out.

    Raises:
        ValueError: The block is not an object, names a key other than
            ``failure_code`` and ``failure_write``, gives a write state
            other than not-sent or unknown, or gives a code that is not
            a string. The message names the command and the key.
    """
    block = entry.get("mcp", {})
    if not isinstance(block, dict):
        raise ValueError(f"{command}: mcp must be an object, not {block!r}")
    allowed = {"failure_code", "failure_write"}
    unknown = sorted(set(block) - allowed)
    if unknown:
        raise ValueError(f"{command}: mcp has no {unknown[0]}")
    write = block.get("failure_write", UNKNOWN)
    if write not in _IMPORTED_FAILURE_WRITES:
        raise ValueError(
            f"{command}: mcp failure_write is {write!r};"
            f" it is one of {', '.join(sorted(_IMPORTED_FAILURE_WRITES))}"
        )
    if not isinstance(block.get("failure_code", ""), str):
        raise ValueError(f"{command}: mcp failure_code must be a string")
    return ImportedCommandPolicy(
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
    approval_label: str = "",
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
        approval_label: The approval label from the gateway, or "" when
            the command needed no approval.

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
                label=approval_label,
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
    its handler may have run. An imported server gets neither meta key;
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
                # An imported server does not read the NeuroKit meta keys,
                # so only a NeuroKit server gets them.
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
        return _convert_imported_reply(
            result,
            mutating,
            tool.policies.get(command, ImportedCommandPolicy()),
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


def _convert_imported_reply(
    result: object, mutating: bool, policy: ImportedCommandPolicy
) -> object:
    """Returns the NeuroKit result for one imported server's reply.

    An imported reply carries no write state and no NeuroKit error code,
    so the reply's words become the result or the Fail message. A
    mutating command's success comes back as Done with write unknown,
    and its error takes the declared policy. A read-only command's
    error carries no write state, so it writes no audit row.

    Args:
        result: The fastmcp call result, error or not.
        mutating: True when the tools file marks the command mutating.
        policy: The command's declared ImportedCommandPolicy.

    Returns:
        The reply's text, or Done with write unknown when the command
        mutates.

    Raises:
        Fail: The server replied with an error. For a mutating command
            its code and write state come from the policy; for a
            read-only one the code does and the write state is None.
    """
    text = _read_reply_text(result)
    if result.is_error:
        write = policy.failure_write if mutating else None
        raise Fail(policy.failure_code, text, write=write)
    if mutating:
        return Done(text, write=UNKNOWN)
    return text


def _read_reply_text(result: object) -> str:
    """Returns one reply's words, structured first, then text parts.

    Text over 64 KiB is cut and ends with a note saying so, since the
    server is not ours and the text goes to the model as it is.

    Args:
        result: The fastmcp call result to read.

    Returns:
        The reply's structured result as text, joined text content
        parts, or empty text when the server sent none.
    """
    content = result.structured_content or {}
    if "result" in content:
        payload = content["result"]
        text = payload if isinstance(payload, str) else json.dumps(payload)
    else:
        text = "\n".join(
            part.text
            for part in result.content
            if getattr(part, "type", "") == "text"
        )
    data = text.encode()
    if len(data) <= _MAX_REPLY_BYTES:
        return text
    kept = data[:_MAX_REPLY_BYTES].decode(errors="ignore")
    return kept + _CUT_NOTE
