"""``neurokit mcp``: serve tool files over MCP streamable HTTP.

The server runs in its own container, so the tools' secrets stay out of
the agent's process. Each call needs the bearer token, and runs in a
handler process killed at its deadline. A command with ``returns_files``
writes into a folder the server makes for that call under
``--output-dir``. With ``--person`` and ``--app``, every call runs as
that one person, so an MCP client with no NeuroKit plugin, such as a
Hermes agent, can call it. Read ``run_mcp_command`` first, then
``_build_http_server``.
"""

import asyncio
import ctypes
import hashlib
import hmac
import json
import os
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from fastmcp import FastMCP
from fastmcp.server.auth.providers.debug import DebugTokenVerifier
from fastmcp.server.dependencies import get_context
from fastmcp.tools import Tool as McpTool
from fastmcp.tools import ToolResult
from mcp.types import TextContent, ToolAnnotations
from pydantic import PrivateAttr

from neurokit.answer import Fail
from neurokit.app.calls import Request
from neurokit.app.mcp_server import ToolSet, _read_request
from neurokit.app.server_calls import DEADLINE_META_KEY
from neurokit.cli.commands import MCP_USAGE
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.server.audit import JsonLog, Level
from neurokit.server.limits import HandlerSlots, SlotWait, count_slots_needed
from neurokit.server.manifest_checks import Command
from neurokit.server.routes import (
    CallerReply,
    Job,
    RunResult,
    build_reply_from_handler_run,
    generate_request_id,
    refuse_before_run,
)
from neurokit.server.runner import Process, StopSignal, run_handler
from neurokit.tool import Tool
from neurokit.tools import _RefusalError, load_tool

_PROG = "neurokit mcp"
_PR_SET_DUMPABLE = 4


def run_mcp_command(args: Sequence[str], stderr: TextIO) -> int:
    """Serves the tool files over HTTP until the process is stopped.

    The token comes from the variable --token-env names, never from a
    flag. Returns 2 after MCP_USAGE, or when only one of --person and
    --app is given or either is empty, and 1 after ``neurokit mcp: <reason>``, such as an unset token variable
    or an output path that is not a folder.

    Args:
        args: The flags and tool file paths to parse.
        stderr: Where usage and error messages are written.

    Returns:
        The exit code: 0 after a clean stop, 1 after a startup error,
        or 2 after a flag mistake.
    """
    parser = FlagParser(_PROG)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--token-env", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--person")
    parser.add_argument("--app")
    parser.add_argument("tool_files", nargs="+", type=Path)
    try:
        flags = parser.parse_args(list(args))
    except FlagError:
        print(MCP_USAGE, file=stderr)
        return 2
    if flags.person is None and flags.app is None:
        fixed_request = None
    elif flags.person and flags.app:
        fixed_request = Request(
            person=flags.person,
            app=flags.app,
            platform="mcp",
            conversation="mcp",
            way_in="chat",
        )
    else:
        print(
            f"{_PROG}: --person and --app go together, and neither may be"
            " empty",
            file=stderr,
        )
        return 2
    if os.getpid() == 1:
        print(
            f"{_PROG}: refusing to run as PID 1, where finished handler"
            " processes are never cleaned up; start the container with an"
            " init process (docker run --init, or init: true in Compose)",
            file=stderr,
        )
        return 1
    # Popped so handlers, which inherit os.environ, never get the token. A
    # tool file's top-level code still runs here at load and is trusted.
    token = os.environ.pop(flags.token_env, "")
    if not token:
        print(f"{_PROG}: {flags.token_env} is unset or empty", file=stderr)
        return 1
    output_dir = flags.output_dir
    if output_dir is not None:
        if not output_dir.is_dir():
            print(f"{_PROG}: {output_dir} is not a folder", file=stderr)
            return 1
        output_dir = output_dir.resolve()
    try:
        tool_files = [
            (path.resolve(), load_tool(path)) for path in flags.tool_files
        ]
        server = _build_http_server(
            tool_files,
            token=token,
            log=JsonLog(sys.stderr),
            output_dir=output_dir,
            fixed_request=fixed_request,
        )
    except (_RefusalError, ValueError) as error:
        print(f"{_PROG}: {error}", file=stderr)
        return 1
    try:
        _make_process_undumpable()
    except OSError as error:
        print(
            f"{_PROG}: cannot hide the token from handlers: {error}",
            file=stderr,
        )
        return 1
    asyncio.run(
        server.run_http_async(
            show_banner=False,
            transport="http",
            host=flags.host,
            port=flags.port,
            log_level="warning",
        )
    )
    return 0


def _build_http_server(
    tool_files: Sequence[tuple[Path, Tool]],
    *,
    token: str,
    log: JsonLog,
    output_dir: Path | None = None,
    fixed_request: Request | None = None,
) -> FastMCP:
    """Returns a server of one MCP tool per command, only for calls with token.

    Each tool file gets its own handler slots, sized by its tool's
    max_handlers. A tool it cannot serve raises ValueError, so the server
    never starts with that tool.

    Args:
        tool_files: The resolved path and loaded tool of each tool file.
        token: The bearer token that every call must send.
        log: Where each call's log entry is written.
        output_dir: The resolved folder that holds each files command's
            call folders, or None when the server was given none.
        fixed_request: The Request every call runs as, from --person and
            --app, or None to read each call's Request from its meta.

    Returns:
        The FastMCP server with one tool for each command.

    Raises:
        ValueError: When a tool sets state, a command needs approval, or
            a command returns files and output_dir is None.

    Example::

        server = _build_http_server([(path, tool)], token=token, log=log)
        asyncio.run(server.run_http_async(transport="http", port=8000))
    """
    for _, tool in tool_files:
        if tool.state is not None:
            raise ValueError(
                f"{tool.name} sets state, which {_PROG} does not keep"
            )
    tool_set = ToolSet(tool for _, tool in tool_files)
    names = sorted(tool_set._commands)
    for name in names:
        if tool_set._requires_approval(name):
            raise ValueError(
                f"{name} needs approval, which {_PROG} cannot ask for"
            )
        returns_files = tool_set._find_definition(name)["result"] == "files"
        if returns_files and output_dir is None:
            raise ValueError(
                f"{name} returns files, so {_PROG} needs --output-dir"
            )
    by_route = {}
    for path, tool in tool_files:
        served = _ServedFile(
            path, HandlerSlots(tool.max_handlers), tool.max_handlers
        )
        for route in tool.commands:
            by_route[route] = served
    verifier = DebugTokenVerifier(
        validate=lambda sent: hmac.compare_digest(
            sent.encode(), token.encode()
        )
    )
    # Masking keeps an uncaught error's text out of the reply, in the
    # server's log only.
    server = FastMCP("neurokit", auth=verifier, mask_error_details=True)
    for name in names:
        definition = tool_set._find_definition(name)
        mcp_tool = _ServedTool(
            name=name,
            title=definition["title"],
            description=definition["description"],
            parameters=definition["inputSchema"],
            annotations=ToolAnnotations(**definition["annotations"]),
        )
        mcp_tool._tools = tool_set
        # The tool names add_note add-note.
        mcp_tool._file = by_route[name.replace("_", "-")]
        mcp_tool._log = log
        mcp_tool._fixed_request = fixed_request
        if definition["result"] == "files":
            mcp_tool._output_dir = output_dir
        server.add_tool(mcp_tool)
    return server


def _make_process_undumpable() -> None:
    """Keeps same-user processes, such as handlers, out of this one's /proc.

    Without it, a handler could read the token from the server's
    /proc/<pid>/environ.

    Raises:
        OSError: When prctl is missing or fails.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = getattr(libc, "prctl", None)
    if prctl is None or prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE, 0) failed")


@dataclass(frozen=True)
class _ServedFile:
    """One tool file and the handler slots its commands share.

    _build_http_server makes one for each tool file. The file's commands
    draw on the same slots, so its handlers together stay within
    max_handlers.
    """

    path: Path
    slots: HandlerSlots
    max_handlers: int


class _ServedTool(McpTool):
    """One command as an MCP tool: checks the call and runs its handler.

    A refusal reaches the client as an error result whose structured
    content holds its code and write, as ``build_server``'s tools send.
    ``_output_dir`` is set only for a command that returns files.
    ``_fixed_request`` is set only when the server runs as one person.
    """

    _tools: ToolSet | None = PrivateAttr(default=None)
    _file: _ServedFile | None = PrivateAttr(default=None)
    _log: JsonLog | None = PrivateAttr(default=None)
    _output_dir: Path | None = PrivateAttr(default=None)
    _fixed_request: Request | None = PrivateAttr(default=None)

    async def run(self, arguments: dict[str, object]) -> ToolResult:
        """Runs one call and returns its result or its refusal.

        When the client cancels the call, a call still waiting for slots
        never starts its handler, and a running handler gets SIGTERM. The
        call holds its slots until that handler exits.

        Args:
            arguments: The call's arguments from the MCP client.

        Returns:
            The result, with any files, or an error result that holds the
            refusal.

        Raises:
            asyncio.CancelledError: When the client cancels the call.
        """
        ctx = get_context()
        meta = ctx.request_context.meta if ctx.request_context else None
        limits = self._tools._commands[self.name].limits
        request_id = generate_request_id()
        log = self._log.bind(request_id=request_id, command=self.name)
        files: list[dict] = []
        try:
            # A fixed server's caller, such as an agent outside NeuroKit,
            # sends no NeuroKit meta. Any person it names is ignored, so
            # the token acts only as --person.
            fixed = self._fixed_request
            request = fixed if fixed is not None else _read_request(meta)
            log = log.bind(person=request.person, app=request.app)
            if fixed is not None:
                left_ms = limits.deadline_ms
            else:
                left_ms = _read_time_left(meta)
            self._tools._check_args(self.name, arguments)
        except Fail as failure:
            reply = refuse_before_run(limits, failure.code, failure.message)
        else:
            job = Job(
                command=self.name.replace("_", "-"),
                request_id=request_id,
                mutating=limits.mutating,
                stdin=json.dumps(dict(arguments), ensure_ascii=False).encode(),
                max_response_bytes=limits.max_response_bytes,
                deadline=time.monotonic()
                + min(left_ms, limits.deadline_ms) / 1000,
            )
            request_dir, output_dir = None, None
            if self._output_dir is not None:
                request_dir = self._output_dir / request_id
                output_dir = str(request_dir)
            call = {
                "person": request.person,
                "app": request.app,
                "conversation": request.conversation,
                "way_in": request.way_in,
                "output_dir": output_dir,
            }
            stop = StopSignal()
            # One thread waits and runs, so a cancelled call cannot free
            # the slots while its handler still runs.
            try:
                reply, files = await asyncio.to_thread(
                    _run_handler_in_slots,
                    job,
                    limits,
                    self._file,
                    log,
                    call,
                    request_dir,
                    stop,
                )
            except asyncio.CancelledError:
                stop.set()
                log.write_entry(Level.INFO, "call cancelled")
                raise
        log.write_entry(Level.INFO, "call", code=reply.code, write=reply.write)
        return _to_tool_result(reply, files)


def _read_time_left(meta: Mapping[str, object] | None) -> int:
    """Returns the call's time left in milliseconds, from its meta.

    The server needs this time to cap how long the handler may run.

    Args:
        meta: The MCP request's meta, or None when it has none.

    Returns:
        The milliseconds left, as a whole number.

    Raises:
        Fail: With code ``invalid-request`` when the meta holds no whole
            number under the deadline key.
    """
    left_ms = (meta or {}).get(DEADLINE_META_KEY)
    # An exact type check, since isinstance would take True as 1.
    if type(left_ms) is not int:
        raise Fail(
            "invalid-request", "The call did not say how long it may take."
        )
    return left_ms


def _run_handler_in_slots(
    job: Job,
    limits: Command,
    served: _ServedFile,
    log: JsonLog,
    call: dict,
    request_dir: Path | None,
    stop: StopSignal,
) -> tuple[CallerReply, list[dict]]:
    """Waits for slots, runs the handler and returns its reply and files.

    The slots are freed only after ``run_handler`` has killed the
    handler's group. A deadline that passes while the call waits for
    slots refuses it, and so does a stop that comes before the handler is
    spawned. A later stop sends the handler SIGTERM. The call's folder is
    made before the handler runs, and removed again when no file goes out,
    even after an error, so a failed call leaves nothing behind.

    Args:
        job: The call to run, with its stdin and deadline.
        limits: The command's limits from the manifest.
        served: The tool file and the slots its commands share.
        log: Where the handler's log entries are written.
        call: The Call's fields, which the handler reads from
            NEUROKIT_CALL.
        request_dir: The folder to make for this call's files, or None
            for a command that returns none.
        stop: Set when the call is cancelled. It ends the wait for slots,
            and sends a running handler SIGTERM.

    Returns:
        The reply to send to the caller, and the entry of each file it
        returned.
    """
    count = count_slots_needed(limits.lock, served.max_handlers)
    wait = served.slots.acquire_slots(
        count,
        job.deadline,
        is_stopped=stop.is_set,
        is_client_gone=lambda: False,
    )
    cancelled_after_wait = wait is SlotWait.TAKEN and stop.is_set()
    if cancelled_after_wait:
        # A cancel can land just after the slots are taken. Give them back,
        # so the call gets the refusal below and its handler never starts.
        served.slots.release_slots(count)
        wait = SlotWait.CANCELLED
    if wait is not SlotWait.TAKEN:
        # A cancelled call gets this refusal too, and no one reads it, since
        # run has already re-raised the cancel.
        reply = refuse_before_run(
            limits,
            "deadline-exceeded",
            "the deadline passed before the command could start",
        )
        return reply, []
    files: list[dict] = []
    try:
        try:
            if request_dir is not None:
                request_dir.mkdir()
            result = run_handler(
                Process(
                    argv=[
                        sys.executable,
                        "-P",
                        "-m",
                        "neurokit",
                        "handle-file",
                        str(served.path),
                    ],
                    env={
                        "NEUROKIT_COMMAND": job.command,
                        "NEUROKIT_REQUEST_ID": job.request_id,
                        "NEUROKIT_DEADLINE_MS": str(
                            int((job.deadline - time.monotonic()) * 1000)
                        ),
                        "NEUROKIT_MUTATING": "1" if job.mutating else "0",
                        "NEUROKIT_CALL": json.dumps(call),
                    },
                    log=log,
                    stdin=job.stdin,
                    max_answer_bytes=job.max_response_bytes,
                    deadline=job.deadline,
                    stop=stop,
                )
            )
        finally:
            served.slots.release_slots(count)
        answer, paths = result.answer, []
        if request_dir is not None:
            answer, paths = _split_files(result.answer)
        run = RunResult(exit_code=result.exit_code, answer=answer)
        timed_out = time.monotonic() >= job.deadline
        reply = build_reply_from_handler_run(limits, run, timed_out)
        if request_dir is not None and reply.code is None:
            # A symlink loop raises RuntimeError and an unreadable file
            # OSError, and both are refused like a path outside the folder.
            try:
                files = _describe_files(paths, request_dir)
            except (ValueError, OSError, RuntimeError) as error:
                log.write_entry(Level.WARN, "file refused", detail=str(error))
                reply = CallerReply(
                    code="unexpected",
                    message="The tool returned a file outside the folder made"
                    " for its call.",
                )
        return reply, files
    finally:
        # A call folder stays only when a file in it goes out.
        if request_dir is not None and not files:
            shutil.rmtree(request_dir, ignore_errors=True)


def _split_files(answer: bytes) -> tuple[bytes, object]:
    """Returns the answer without its ``files`` key, and that key's value.

    ``decode_reply`` refuses a ``files`` key, so it comes out before the
    answer is read. An answer that is not a JSON object with that key
    comes back unchanged, with no files.

    Args:
        answer: The bytes the handler wrote to the answer pipe.

    Returns:
        The answer to decode, and the paths the handler listed.
    """
    try:
        body = json.loads(answer)
    except ValueError:
        return answer, []
    if not isinstance(body, dict) or "files" not in body:
        return answer, []
    paths = body.pop("files")
    return json.dumps(body).encode(), paths


def _describe_files(paths: object, request_dir: Path) -> list[dict]:
    """Returns the path, name, size and sha256 of each returned file.

    Each path must name a regular file directly in request_dir once
    symlinks are followed, so a tool cannot hand out any other file. An
    entry's path is relative to the output folder, such as
    ``req-0123456789abcdef/page.txt``, and a file listed twice gets one
    entry.

    Args:
        paths: The ``files`` value from the handler's answer.
        request_dir: The folder made for this call.

    Returns:
        One entry per file, in the order the handler listed them.

    Raises:
        ValueError: When paths is not a list of text, or one names
            anything but a file directly in request_dir.
    """
    if not isinstance(paths, list) or not all(
        isinstance(raw, str) for raw in paths
    ):
        raise ValueError("files must be a list of paths")
    folder = request_dir.resolve()
    entries: dict[str, dict] = {}
    for raw in paths:
        path = (folder / raw).resolve()
        if path.parent != folder or not path.is_file():
            raise ValueError(f"{raw} is not a file in {folder}")
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
            size = os.fstat(file.fileno()).st_size
        entries[path.name] = {
            "path": f"{folder.name}/{path.name}",
            "name": path.name,
            "size": size,
            "sha256": digest,
        }
    return list(entries.values())


def _to_tool_result(reply: CallerReply, files: list[dict]) -> ToolResult:
    """Returns reply as the ToolResult that ``call_server_command`` reads.

    A refusal always holds a write, None for a read-only command. A
    success holds one only for a mutating command, and holds ``files``
    only when the command returned any.

    Args:
        reply: The reply to convert.
        files: The entry of each file the command returned.

    Returns:
        The ToolResult with the reply's text, structured content and
        error flag.
    """
    write = None if reply.write is None else str(reply.write)
    if reply.code is not None:
        return ToolResult(
            content=[TextContent(type="text", text=reply.message)],
            structured_content={"code": reply.code, "write": write},
            is_error=True,
        )
    content = {"result": json.loads(reply.result)}
    if write is not None:
        content["write"] = write
    if files:
        content["files"] = files
    return ToolResult(structured_content=content)
