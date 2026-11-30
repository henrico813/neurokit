"""The path from an app's model to an in-process command.

Read ``call_command`` first.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass

from neurokit.answer import NOT_SENT, UNKNOWN, Done, Fail
from neurokit.app.approvals import Asker, AskStore, ask_for_approval
from neurokit.app.state import ScopedState, StateStore
from neurokit.broker import Broker, StateScope
from neurokit.context import Call, WayIn
from neurokit.manifest import build_manifest, find_call_parameter
from neurokit.server.manifest_checks import (
    Command,
    parse_and_validate,
    validate_args_against_fields,
)
from neurokit.server.wire import decode_one_json_value
from neurokit.tools import build_tools_file

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Request:
    """Who asked for a command, through which platform and way in.

    Build it only from trusted code, such as the platform's sender
    lookup, never from model text.
    """

    person: str
    app: str
    platform: str
    conversation: str
    way_in: WayIn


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
    as serve checks a broker's manifest.

    Example::

        tools = ToolSet([load_tool_broker(Path("tools/notes.py"))])
    """

    def __init__(self, brokers: Iterable[Broker]) -> None:
        """Builds each broker's tools file entries and checked manifest.

        Raises the tools file builder's refusal error, or ManifestError,
        when a command could not be written to a tools file or a manifest.
        Raises ValueError when commands in different Brokers share a name,
        or when a command sets max_state_bytes and its Broker sets no state.
        """
        self._commands: dict[str, _ToolCommand] = {}
        for broker in brokers:
            tools_file = build_tools_file(broker)
            manifest = parse_and_validate(
                json.dumps(build_manifest(broker, broker.name)).encode()
            )
            for entry in tools_file["commands"]:
                name = entry["name"]
                if name in self._commands:
                    other = self._commands[name].definition["tool"]
                    raise ValueError(
                        f"{name} is in both {other} and {broker.name};"
                        " rename one"
                    )
                if entry.get("max_state_bytes") and broker.state is None:
                    raise ValueError(
                        f"{name} sets max_state_bytes, so {broker.name}"
                        " must set state to chat, user or install"
                    )
                # The broker routes add_note as add-note.
                route = entry["name"].replace("_", "-")
                function = broker.commands[route].function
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
        """Returns the command's entry with ``tool`` and ``state``, or None."""
        found = self._commands.get(command)
        return None if found is None else found.definition

    def _is_mutating(self, command: str) -> bool:
        """Tells whether the command is marked mutating.

        Each call of a mutating command gets an audit row.
        """
        return self._commands[command].limits.mutating

    def _requires_approval(self, command: str) -> bool:
        """Tells whether the command's tools file entry has approval true."""
        return self._commands[command].definition["approval"]

    def _check_args(self, command: str, args: Mapping[str, object]) -> None:
        """Raises Fail("invalid-request") when args break the command's limits.

        The checks and words are the broker's, but the message starts with
        the title and holds no words from the model, such as '"Add a note"
        was not run: text must be text of 1 to 200 characters.'
        """
        found = self._commands[command]
        try:
            data = json.dumps(dict(args), ensure_ascii=False).encode()
            decoded = decode_one_json_value(data, found.limits.max_body_bytes)
            validate_args_against_fields(found.limits.args, decoded)
        except ValueError as error:
            detail = str(error)
            # The broker's words quote the model's key here.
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
        """
        found = self._commands[command]
        kwargs = dict(args)
        if found.call_parameter is not None:
            kwargs[found.call_parameter] = call
        return await asyncio.wait_for(
            asyncio.to_thread(found.function, **kwargs),
            found.limits.deadline_ms / 1000,
        )


async def call_command(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    asker: Asker | None,
    *,
    tools: ToolSet,
    state: StateStore,
    asks: AskStore,
    clock: Callable[[], float] = time.time,
) -> object:
    """Runs one command for ctx's person, or raises Fail for the model.

    It checks the arguments, asks for a Yes when the command is marked for
    approval, then runs the command with its tool state. Each mutating call
    to a known command writes one audit row, even when refused or crashed.
    """
    definition = tools._find_definition(command)
    if definition is None:
        raise Fail("invalid-request", "There is no command by that name.")
    mutating = tools._is_mutating(command)
    # An exception other than Fail keeps these, so the audit row says the
    # change is unknown. A call cancelled during its ask is not-sent instead.
    label, code, write = "", "unexpected", UNKNOWN
    try:
        tools._check_args(command, args)
        if tools._requires_approval(command):
            try:
                label = await ask_for_approval(
                    definition, ctx, asker, asks=asks, clock=clock
                )
            except asyncio.CancelledError:
                write = NOT_SENT
                raise
        result = await _run_with_tool_state(
            command, args, ctx, tools=tools, state=state, clock=clock
        )
        code = None
        write = result.write if isinstance(result, Done) else None
        return result
    except Fail as failure:
        code, write = failure.code, failure.write
        raise
    finally:
        if mutating:
            state.record_audit(
                app=ctx.app,
                person=ctx.person,
                command=command,
                label=label,
                code=code,
                write=write,
                now=clock(),
            )


async def _run_with_tool_state(
    command: str,
    args: Mapping[str, object],
    ctx: Request,
    *,
    tools: ToolSet,
    state: StateStore,
    clock: Callable[[], float],
) -> object:
    """Runs the command with its scope's state and saves a changed value.

    A crash or a passed deadline saves no state change and raises Fail. Its
    code is change-unknown for a mutating command, else unexpected or
    deadline-exceeded.
    """
    definition = tools._find_definition(command)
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
    failure = None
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
            if tools._is_mutating(command):
                raise Fail(
                    "change-unknown", unknown_change, write=UNKNOWN
                ) from None
            raise Fail(
                "deadline-exceeded", f'"{title}" ran out of time.'
            ) from None
        except Exception:
            logger.exception("%s raised an exception", command)
            if tools._is_mutating(command):
                raise Fail(
                    "change-unknown", unknown_change, write=UNKNOWN
                ) from None
            raise Fail(
                "unexpected", f'"{title}" stopped with an error.'
            ) from None
        if scoped.has_changed():
            state.write_state(tool, scope, scope_key, scoped.get(), clock())
    if failure is not None:
        raise failure
    return result


def _build_scope_key(scope: StateScope, ctx: Request) -> str:
    """Returns the key that picks this request's state within its scope.

    It is the conversation for chat, the person for user, and "install"
    for install.
    """
    if scope == "chat":
        return ctx.conversation
    if scope == "user":
        return ctx.person
    return "install"
