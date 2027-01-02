"""Serves an app's in-process tool commands as a FastMCP server.

Each command becomes one MCP tool. Its body checks the arguments, asks for
a yes when the command is marked for approval, runs the command with its
tool state and writes the audit row. Read ``build_server`` first.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_context
from fastmcp.tools import Tool as McpTool
from fastmcp.tools import ToolResult
from fastmcp.tools.base import InputRequiredToolResult
from mcp.types import TextContent, ToolAnnotations
from pydantic import PrivateAttr

from neurokit.answer import UNKNOWN, Done, Fail
from neurokit.app.approvals import AskStore, ask_for_approval, read_approval
from neurokit.app.calls import REQUEST_META_KEY, Request
from neurokit.app.state import ScopedState, StateStore
from neurokit.context import Call
from neurokit.manifest import build_manifest, find_call_parameter
from neurokit.server.manifest_checks import (
    Command,
    parse_and_validate,
    validate_args_against_fields,
)
from neurokit.server.routes import is_allowed_handler_code
from neurokit.server.wire import (
    WriteState,
    decode_one_json_value,
    mark_unclear_change_as_unknown,
)
from neurokit.tool import StateScope, Tool
from neurokit.tools import build_tools_file

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _ToolCommand:
    """One in-process command: its tools file entry, limits and function.

    ``definition`` is the tools file entry plus the tools file's own
    ``tool`` and ``state`` keys.
    """

    definition: dict
    limits: Command
    function: Callable
    call_parameter: str | None


class ToolSet:
    """The in-process commands an app offers, keyed by their tools file names.

    Each tool's limits come from its manifest, built in memory and checked
    by ``parse_and_validate``.

    Example::

        tools = ToolSet([load_tool(Path("tools/notes.py"))])
    """

    def __init__(self, tools: Iterable[Tool]) -> None:
        """Builds each tool's tools file entries and checked manifest.

        Errors from the tools file builder and the manifest check pass
        through unchanged.

        Args:
            tools: The tools whose commands this set offers.

        Raises:
            ValueError: When two commands share a name, or when a command
                sets max_state_bytes and its tool sets no state.
        """
        self._commands: dict[str, _ToolCommand] = {}
        for tool in tools:
            tools_file = build_tools_file(tool)
            manifest = parse_and_validate(
                json.dumps(build_manifest(tool)).encode()
            )
            for entry in tools_file["commands"]:
                name = entry["name"]
                if name in self._commands:
                    other = self._commands[name].definition["tool"]
                    raise ValueError(
                        f"{name} is in both {other} and {tool.name};"
                        " rename one"
                    )
                if entry.get("max_state_bytes") and tool.state is None:
                    raise ValueError(
                        f"{name} sets max_state_bytes, so {tool.name}"
                        " must set state to chat, user or install"
                    )
                # The tool names add_note add-note.
                route = entry["name"].replace("_", "-")
                function = tool.commands[route].function
                self._commands[entry["name"]] = _ToolCommand(
                    definition={
                        **entry,
                        "tool": tools_file["tool"],
                        "state": tools_file["state"],
                    },
                    limits=manifest.commands[route],
                    function=function,
                    call_parameter=find_call_parameter(function),
                )

    def _find_definition(self, command: str) -> dict | None:
        """Returns the command's entry with ``tool`` and ``state``, or None.

        The server reads the entry to build each tool and find its state
        scope.

        Args:
            command: The tools file name of the command, such as add_note.

        Returns:
            The entry, or None when no command has that name.
        """
        found = self._commands.get(command)
        return None if found is None else found.definition

    def _is_mutating(self, command: str) -> bool:
        """Tells whether the command is marked mutating.

        Each call of a mutating command gets an audit row.

        Args:
            command: The tools file name of the command, such as add_note.

        Returns:
            True when the command's limits mark it mutating.
        """
        return self._commands[command].limits.mutating

    def _requires_approval(self, command: str) -> bool:
        """Tells whether the command's tools file entry has approval true.

        A command that needs approval asks its person for a Yes first.

        Args:
            command: The tools file name of the command, such as add_note.

        Returns:
            True when the entry's approval value is true.
        """
        return self._commands[command].definition["approval"]

    def _check_args(self, command: str, args: Mapping[str, object]) -> None:
        """Raises Fail("invalid-request") when args break the command's limits.

        The checks and words are the manifest's, but the message starts with
        the title and holds no words from the model, such as '"Add a note"
        was not run: text must be text of 1 to 200 characters.'

        Args:
            command: The tools file name of the command, such as add_note.
            args: The arguments the model sent, keyed by name.

        Raises:
            Fail: When args break the command's limits. Its code is
                invalid-request.
        """
        found = self._commands[command]
        try:
            data = json.dumps(dict(args), ensure_ascii=False).encode()
            decoded = decode_one_json_value(data, found.limits.max_body_bytes)
            validate_args_against_fields(found.limits.args, decoded)
        except ValueError as error:
            detail = str(error)
            # The manifest check's words quote the model's key here.
            if detail.startswith("unknown argument"):
                detail = "it got an argument it does not take"
            title = found.definition["title"]
            raise Fail(
                "invalid-request", f'"{title}" was not run: {detail}.'
            ) from None

    async def _run_command(
        self, command: str, args: Mapping[str, object], call: Call
    ) -> object:
        """Runs the command on a worker thread, with call as its Call.

        A thread past its deadline raises TimeoutError here but runs on,
        since Python cannot stop a thread.

        Args:
            command: The tools file name of the command, such as add_note.
            args: The keyword arguments for the command's function.
            call: The Call for the function, when it takes one.

        Returns:
            What the command's function returned.
        """
        found = self._commands[command]
        kwargs = dict(args)
        if found.call_parameter is not None:
            kwargs[found.call_parameter] = call
        return await asyncio.wait_for(
            asyncio.to_thread(found.function, **kwargs),
            found.limits.deadline_ms / 1000,
        )


def build_server(
    tools: ToolSet,
    *,
    state: StateStore,
    asks: AskStore,
    clock: Callable[[], float] = time.time,
) -> FastMCP:
    """Returns a FastMCP server with one tool per command in tools.

    Serve it only in process, such as through ``call_command``. Each call
    names its person in the call's meta, and the caller's elicitation
    answer counts as that person's Yes, so only trusted code may call it.

    Args:
        tools: The in-process commands, each served as one tool.
        state: The store for tool state and audit rows.
        asks: The store for approval asks.
        clock: Returns the current time in seconds, for audit rows.

    Returns:
        The FastMCP server, with one tool per command.

    Example::

        server = build_server(tools, state=state, asks=asks)
        async with fastmcp.Client(server) as client:
            definitions = await client.list_tools()
    """
    # Masked, so an uncaught error's text, such as a kit.db error, stays in
    # the server's log.
    server = FastMCP("neurokit", mask_error_details=True)
    kit = _Kit(tools=tools, state=state, asks=asks, clock=clock)
    for name in sorted(tools._commands):
        definition = tools._find_definition(name)
        mcp_tool = _CommandTool(
            name=name,
            title=definition["title"],
            description=definition["description"],
            parameters=definition["inputSchema"],
            annotations=ToolAnnotations(**definition["annotations"]),
        )
        mcp_tool._kit = kit
        server.add_tool(mcp_tool)
    return server


@dataclass(frozen=True)
class _Kit:
    """What every tool body shares: the commands, kit.db's stores, a clock.

    build_server makes one _Kit and gives it to every tool, so all tools
    share the same stores.
    """

    tools: ToolSet
    state: StateStore
    asks: AskStore
    clock: Callable[[], float]


class _CommandTool(McpTool):
    """One command as an MCP tool: checks, asks, runs and audits one call.

    A Fail reaches the client as an error result whose structured content
    holds its code and write.
    """

    _kit: _Kit | None = PrivateAttr(default=None)

    async def run(self, arguments: dict[str, object]) -> ToolResult:
        """Runs one round of a call and returns its result or its ask.

        A marked command takes two rounds: the first returns the ask, and
        the one with the answer runs the command.

        Args:
            arguments: The arguments the client sent, keyed by name.

        Returns:
            The ask, or the result as structured content, or an error
            result for a Fail.
        """
        ctx = get_context()
        meta = ctx.request_context.meta if ctx.request_context else None
        try:
            request = _read_request(meta)
            result = await _serve_call(
                self.name,
                arguments,
                request,
                ctx.input_responses,
                ctx.request_state,
                kit=self._kit,
            )
        except Fail as failure:
            return ToolResult(
                content=[TextContent(type="text", text=failure.message)],
                structured_content={
                    "code": failure.code,
                    "write": failure.write,
                },
                is_error=True,
            )
        if isinstance(result, InputRequiredToolResult):
            return result
        if isinstance(result, Done):
            return ToolResult(
                structured_content={
                    "result": result.result,
                    "write": result.write,
                }
            )
        return ToolResult(structured_content={"result": result})


def _read_request(meta: Mapping[str, object] | None) -> Request:
    """Returns the Request that the call's meta names.

    The meta names the person and app for the call, so every later check
    uses them.

    Args:
        meta: The call's meta, or None when the call sent none.

    Returns:
        The Request built from the meta's request entry.

    Raises:
        Fail: When the meta holds no whole Request. Its code is
            invalid-request.
    """
    fields = (meta or {}).get(REQUEST_META_KEY)
    try:
        return Request(**fields)
    except TypeError:
        raise Fail(
            "invalid-request", "The call did not say who asked for it."
        ) from None


async def _serve_call(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    answers: Mapping[str, object] | None,
    request_state: str | None,
    *,
    kit: _Kit,
) -> object:
    """Runs one round of a call for ctx's person, or raises Fail.

    A marked command's first round returns the ask. Each mutating call that
    reaches its last round writes one audit row, even when refused or
    crashed.

    Args:
        command: The tools file name of the command, such as add_note.
        args: The arguments the client sent, keyed by name.
        ctx: The Request that names the person, app and conversation.
        answers: The client's answers to earlier asks, or None on the
            first round.
        request_state: The state token from the ask round, or None on the
            first round.
        kit: The commands, stores and clock for the call.

    Returns:
        The result, or an InputRequiredToolResult for the ask.

    Raises:
        Fail: When a check, the approval or the command refuses the call.
    """
    tools = kit.tools
    definition = tools._find_definition(command)
    mutating = tools._is_mutating(command)
    # An exception other than Fail keeps these, so the audit row says the
    # change is unknown.
    label, code, write = "", "unexpected", UNKNOWN
    asking = False
    try:
        tools._check_args(command, args)
        if tools._requires_approval(command):
            if answers is None:
                ask = ask_for_approval(
                    definition, ctx, args, asks=kit.asks, clock=kit.clock
                )
                # Set once the ask is recorded, so a failed record still
                # writes its audit row.
                asking = True
                return InputRequiredToolResult(ask)
            label = read_approval(
                definition,
                ctx,
                request_state,
                answers,
                asks=kit.asks,
                clock=kit.clock,
            )
        result = await _run_with_tool_state(command, args, ctx, kit=kit)
        code = None
        write = result.write if isinstance(result, Done) else None
        return result
    except Fail as failure:
        code, write = failure.code, failure.write
        raise
    finally:
        # The asking round runs nothing; the round with the answer writes
        # the row.
        if mutating and not asking:
            kit.state.record_audit(
                app=ctx.app,
                person=ctx.person,
                command=command,
                label=label,
                code=code,
                write=write,
                now=kit.clock(),
            )


async def _run_with_tool_state(
    command: str, args: Mapping[str, object], ctx: Request, *, kit: _Kit
) -> object:
    """Runs the command with its scope's state and saves a changed value.

    A crash or a passed deadline saves no state change and raises Fail. Its
    code is change-unknown for a mutating command, else unexpected or
    deadline-exceeded. Once the command finishes, its Fail code and write
    state are checked against the manifest as ``neurokit mcp`` does.

    Args:
        command: The tools file name of the command, such as add_note.
        args: The arguments for the command's function.
        ctx: The Request for the call, which names the person and scope.
        kit: The commands, stores and clock for the call.

    Returns:
        The plain result for a read-only command, or a checked Done for a
        mutating one.

    Raises:
        Fail: When the command raises Fail, returns an invalid write state,
            crashes or passes its deadline. Its code is change-unknown for
            a mutating crash, deadline or invalid write state, else
            deadline-exceeded, unexpected, or a declared or shared Fail code.
    """
    tools, state = kit.tools, kit.state
    found = tools._commands[command]
    definition = found.definition
    tool, scope = definition["tool"], definition["state"]
    max_bytes = definition.get("max_state_bytes")
    scope_key = _build_scope_key(scope, ctx) if max_bytes else ""
    title = definition["title"]
    unknown_change = (
        f'"{title}" stopped before it finished, so its change may or may'
        " not have been made. Check before trying again."
    )
    lock = nullcontext()
    if max_bytes:
        # Calls on one scope take turns from read to save, so no call saves
        # over the change of another.
        lock = state.lock_scope(tool, scope, scope_key)
    result: object = None
    failure: Fail | None = None
    async with lock:
        value = None
        if max_bytes:
            value = state.read_state(tool, scope, scope_key)
        scoped = ScopedState(value, max_bytes)
        call = Call(
            person=ctx.person,
            app=ctx.app,
            conversation=ctx.conversation,
            way_in=ctx.way_in,
            state=scoped,
        )
        try:
            result = await tools._run_command(command, args, call)
        except Fail as error:
            failure = error
        except TimeoutError:
            if found.limits.mutating:
                raise Fail(
                    "change-unknown", unknown_change, write=UNKNOWN
                ) from None
            raise Fail(
                "deadline-exceeded", f'"{title}" ran out of time.'
            ) from None
        except Exception:
            _logger.exception("%s raised an exception", command)
            if found.limits.mutating:
                raise Fail(
                    "change-unknown", unknown_change, write=UNKNOWN
                ) from None
            raise Fail(
                "unexpected", f'"{title}" stopped with an error.'
            ) from None
        if scoped.has_changed():
            state.write_state(
                tool, scope, scope_key, scoped.get(), kit.clock()
            )
    return _apply_outcome_rules(
        command,
        found.limits,
        title,
        result,
        failure,
        unknown_change=unknown_change,
    )


def _parse_optional_write(raw: object) -> WriteState | None:
    """Returns raw as a WriteState, or None when raw is None.

    Args:
        raw: The write field from a command's Done or Fail.

    Returns:
        The matching WriteState, or None when raw is None.

    Raises:
        ValueError: When raw is not None and not a known write state.
    """
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"invalid write state {raw!r}")
    return WriteState(raw)


def _apply_outcome_rules(
    command: str,
    limits: Command,
    title: str,
    result: object,
    failure: Fail | None,
    *,
    unknown_change: str,
) -> object:
    """Returns or raises a command's outcome under ``neurokit mcp``'s rules.

    An undeclared Fail code becomes ``unexpected``, keeping a valid write
    state for a mutation. An invalid write state or unclear pairing on a
    mutating command becomes ``change-unknown`` with write ``unknown``. A
    non-mutating command drops any valid write state, and an invalid one
    becomes ``unexpected``.

    Args:
        command: The tools file name of the command, for log lines.
        limits: The command's manifest entry, with mutating and errors.
        title: The command's display title, quoted in replacement errors.
        result: The value returned when failure is None.
        failure: The Fail raised by the command, or None on return.
        unknown_change: The caller message for change-unknown.

    Returns:
        The plain result for a read-only command, or a checked Done for
        a mutating command.

    Raises:
        Fail: When the command raised Fail, or when its Fail code or
            write state broke the rules.
    """
    stopped = f'"{title}" stopped with an error.'
    if failure is not None:
        raw_result = None
        code: str | None = failure.code
        message = failure.message
        raw_write: object = failure.write
    elif isinstance(result, Done):
        raw_result = result.result
        code = None
        message = ""
        raw_write = result.write
    else:
        raw_result = result
        code = None
        message = ""
        raw_write = None
    try:
        write_state = _parse_optional_write(raw_write)
    except ValueError:
        _logger.warning(
            "%s returned invalid write state %r", command, raw_write
        )
        if limits.mutating:
            raise Fail(
                "change-unknown", unknown_change, write=UNKNOWN
            ) from None
        raise Fail("unexpected", stopped) from None
    if failure is not None:
        is_allowed_code = isinstance(code, str) and is_allowed_handler_code(
            limits, code
        )
        if not is_allowed_code:
            _logger.warning(
                "%s raised undeclared error code %r", command, code
            )
            code = "unexpected"
            message = stopped
    if not limits.mutating:
        if code is not None:
            raise Fail(code, message)
        return raw_result
    checked_code, checked_write = mark_unclear_change_as_unknown(
        code, write_state
    )
    code_changed = checked_code != code
    write_changed = checked_write != write_state
    if code_changed or write_changed:
        _logger.warning(
            "%s returned unclear write pair code=%r write=%r",
            command,
            code,
            write_state,
        )
        raise Fail("change-unknown", unknown_change, write=UNKNOWN)
    if code is not None:
        raise Fail(code, message, write=str(checked_write))
    return Done(raw_result, write=str(checked_write))


def _build_scope_key(scope: StateScope, ctx: Request) -> str:
    """Returns the key that picks this request's state within its scope.

    It is the conversation for chat, the person for user, and "install"
    for install.

    Args:
        scope: The state scope: chat, user or install.
        ctx: The Request for the call.

    Returns:
        The key that goes with the scope's stored state.
    """
    if scope == "chat":
        return ctx.conversation
    if scope == "user":
        return ctx.person
    return "install"
