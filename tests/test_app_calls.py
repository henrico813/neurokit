"""Tests for ``ToolSet`` setup errors, the tools list and ``call_command``.

The ``call_command`` tests cover the approval gate, audit rows and tool
state. They call the notes sample and small test tools through the FastMCP
server that ``build_server`` returns, with a fake asker and a fake clock,
and read kit.db with SQL, as an admin would.
"""

import asyncio
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

import pytest
from fastmcp import Client
from mcp.types import ElicitResult
from pydantic import Field

from neurokit import NOT_SENT, SENT, UNKNOWN, VERIFIED, Call, Done, Fail, Tool
from neurokit.app.approvals import ApprovalUnavailable, AskStore, Outcome
from neurokit.app.calls import REQUEST_META_KEY, Request, call_command
from neurokit.app.mcp_server import ToolSet, build_server
from neurokit.app.state import StateStore
from neurokit.tools import load_tool

SAMPLE_TOOLS = Path(__file__).parent / "sample_tools"
DECLINED = (
    '"Clear all notes" was not run: the answer was No, so it must not be'
    " done another way."
)
UNAVAILABLE = (
    '"Clear all notes" needs a yes that could not be asked for, so it was'
    " not run and must not be done another way."
)
LIMITS = {
    "deadline_ms": 1_000,
    "max_body_bytes": 1_000,
    "max_response_bytes": 1_000,
}


class FakeClock:
    """A clock that moves only when a test or a FakeAsker moves it."""

    def __init__(self):
        """Starts at a fixed Unix time."""
        self.now = 1_000_000.0

    def __call__(self):
        """Returns the fake time in Unix seconds."""
        return self.now


class FakeAsker:
    """An asker that gives one answer, or one error, after wait_seconds."""

    def __init__(self, outcome, clock, wait_seconds=0):
        """Keeps the answer or error, the clock and how long it takes."""
        self.outcome = outcome
        self.clock = clock
        self.wait_seconds = wait_seconds
        self.asks = []

    async def ask(self, question):
        """Records the ask, moves the clock, then answers or raises."""
        self.asks.append(question)
        self.clock.now += self.wait_seconds
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class SilentAsker:
    """An asker whose person never answers."""

    def __init__(self):
        """Starts with no question asked."""
        self.asked = asyncio.Event()

    async def ask(self, question):
        """Marks the question as asked, then waits until cancelled."""
        self.asked.set()
        await asyncio.Event().wait()


class Kit:
    """A FastMCP server for some tools, with kit.db stores and a fake clock."""

    def __init__(self, db_path, tools):
        """Opens the stores on db_path and serves the tools' commands."""
        self.db_path = db_path
        self.clock = FakeClock()
        self.state = StateStore(db_path)
        self.asks = AskStore(db_path)
        self.server = build_server(
            ToolSet(tools),
            state=self.state,
            asks=self.asks,
            clock=self.clock,
        )

    def call(self, command, args=None, **who):
        """Runs one call_command to its end and returns the result."""
        return asyncio.run(self.build_call(command, args, **who))

    def build_call(
        self,
        command,
        args=None,
        *,
        asker=None,
        person="admin",
        conversation="discord-dm:1",
    ):
        """Returns the call_command coroutine for person in conversation."""
        ctx = Request(
            person=person,
            app="sample-app",
            platform="discord",
            conversation=conversation,
            way_in="chat",
        )
        return call_command(
            command, args or {}, ctx, asker, server=self.server
        )

    def read_rows(self, sql):
        """Returns the rows a query on kit.db finds."""
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute(sql).fetchall()

    def close(self):
        """Closes both stores."""
        self.state.close()
        self.asks.close()


def build_memo_tool(scope):
    """Returns a tool named memo-<scope> that keeps one memo in that scope."""
    tool = Tool(f"memo-{scope}", max_handlers=1, state=scope)

    @tool.command(
        title="Save a memo", mutating=True, max_state_bytes=100, **LIMITS
    )
    def save_memo(
        text: Annotated[str, Field(max_length=50)], call: Call
    ) -> Done:
        """Saves the memo."""
        call.state.set(text)
        return Done(None, write=VERIFIED)

    @tool.command(title="Read the memo", max_state_bytes=100, **LIMITS)
    def read_memo(call: Call) -> str | None:
        """Returns the memo, or None."""
        return call.state.get()

    return tool


crash = Tool("crash", max_handlers=1)


@crash.command(title="Read a broken thing", **LIMITS)
def read_broken() -> str:
    """Raises, as a tool with a bug does."""
    raise RuntimeError("bug in the tool")


@crash.command(title="Change a broken thing", mutating=True, **LIMITS)
def change_broken() -> Done:
    """Raises, as a tool with a bug does."""
    raise RuntimeError("bug in the tool")


slow = Tool("slow", max_handlers=1)


@slow.command(
    title="Read a slow thing",
    deadline_ms=100,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def read_slow() -> str:
    """Sleeps past its deadline, as a command stuck on a network call."""
    time.sleep(0.3)
    return "too late"


@pytest.fixture
def make_kit(tmp_path):
    """Returns a function that builds a Kit over a new kit.db."""
    kits = []

    def build(tools):
        """Builds a Kit for the tools and closes it after the test."""
        kits.append(Kit(tmp_path / "kit.db", tools))
        return kits[-1]

    yield build
    for kit in kits:
        kit.close()


@pytest.fixture
def notes_kit(make_kit):
    """A Kit with only the notes sample, whose chat state starts empty."""
    return make_kit([load_tool(SAMPLE_TOOLS / "notes.py")])


class TestApprovalGate:
    """A marked command runs only after a Yes from the person asked."""

    def test_marked_command_runs_after_yes(self, notes_kit):
        """clear_notes deletes the notes once the person says Yes.

        This is the core of the gate: a Yes must let the command run, or
        no marked command could ever be used.
        """
        notes_kit.call("add_note", {"text": "buy milk"})
        asker = FakeAsker(Outcome.YES, notes_kit.clock)

        notes_kit.call("clear_notes", asker=asker)

        assert notes_kit.call("list_notes") == []

    @pytest.mark.parametrize(
        ("answer", "wait_seconds", "code", "message"),
        [
            pytest.param(Outcome.NO, 0, "declined", DECLINED, id="no"),
            pytest.param(
                None, 0, "approval-unavailable", UNAVAILABLE, id="no-asker"
            ),
            pytest.param(
                ApprovalUnavailable("send failed"),
                0,
                "approval-unavailable",
                UNAVAILABLE,
                id="asker-cannot-send",
            ),
            pytest.param(
                RuntimeError("bug in the front end"),
                0,
                "approval-unavailable",
                UNAVAILABLE,
                id="asker-crashes",
            ),
            pytest.param(
                Outcome.YES, 300, "declined", DECLINED, id="late-yes"
            ),
        ],
    )
    def test_refused_ask_runs_nothing_and_explains(
        self, notes_kit, answer, wait_seconds, code, message
    ):
        """A No, no way to ask, or a Yes after 5 minutes runs nothing.

        The model gets a not-sent refusal that says not to try another
        way, so it does not work around the person.
        """
        notes_kit.call("add_note", {"text": "buy milk"})
        asker = None
        if answer is not None:
            asker = FakeAsker(answer, notes_kit.clock, wait_seconds)

        with pytest.raises(Fail) as refused:
            notes_kit.call("clear_notes", asker=asker)

        assert refused.value.code == code
        assert refused.value.write == "not-sent"
        assert refused.value.message == message
        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"}
        ]

    def test_replayed_yes_runs_nothing(self, notes_kit):
        """Sending the same Yes round again is refused and clears nothing.

        One Yes must run a marked command once. Otherwise a client that
        repeats the answer round clears notes added since the Yes.
        """
        meta = {
            REQUEST_META_KEY: {
                "person": "admin",
                "app": "sample-app",
                "platform": "discord",
                "conversation": "discord-dm:1",
                "way_in": "chat",
            }
        }
        yes = ElicitResult(action="accept", content={"approve": True})

        async def answer_twice():
            """Asks once, answers Yes, adds a note, then answers again."""
            async with Client(notes_kit.server) as client:
                asked = await client.session.call_tool(
                    name="clear_notes",
                    arguments={},
                    meta=meta,
                    allow_input_required=True,
                )
                answer = {
                    "name": "clear_notes",
                    "arguments": {},
                    "meta": meta,
                    "input_responses": {"approval": yes},
                    "request_state": asked.request_state,
                    "allow_input_required": True,
                }
                await client.session.call_tool(**answer)
                await notes_kit.build_call("add_note", {"text": "buy milk"})
                return await client.session.call_tool(**answer)

        replayed = asyncio.run(answer_twice())

        assert replayed.is_error
        assert replayed.structured_content["code"] == "approval-unavailable"
        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"}
        ]

    def test_yes_for_another_person_runs_nothing(self, notes_kit):
        """A Yes round sent with another person's Request is refused.

        A Yes counts only for the call it answers. Otherwise friend1
        could reuse admin's question to clear admin's notes.
        """

        def build_meta(person):
            """Returns call meta with a Request for person."""
            return {
                REQUEST_META_KEY: {
                    "person": person,
                    "app": "sample-app",
                    "platform": "discord",
                    "conversation": "discord-dm:1",
                    "way_in": "chat",
                }
            }

        yes = ElicitResult(action="accept", content={"approve": True})

        async def answer_as_friend():
            """Adds a note, asks as admin, then answers Yes as friend1."""
            await notes_kit.build_call("add_note", {"text": "buy milk"})
            async with Client(notes_kit.server) as client:
                asked = await client.session.call_tool(
                    name="clear_notes",
                    arguments={},
                    meta=build_meta("admin"),
                    allow_input_required=True,
                )
                return await client.session.call_tool(
                    name="clear_notes",
                    arguments={},
                    meta=build_meta("friend1"),
                    input_responses={"approval": yes},
                    request_state=asked.request_state,
                    allow_input_required=True,
                )

        answered = asyncio.run(answer_as_friend())

        assert answered.is_error
        assert answered.structured_content["code"] == "approval-unavailable"
        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"}
        ]

    def test_cancelled_ask_leaves_ask_pending_unaudited(self, notes_kit):
        """Cancelling a call during its ask writes no audit row.

        Between the two rounds no server code runs, so the ask stays
        pending. A change that wrote a row here would log an unrun call.
        """

        async def cancel_during_ask():
            """Starts clear_notes, cancels it once the person is asked."""
            asker = SilentAsker()
            call = asyncio.create_task(
                notes_kit.build_call("clear_notes", asker=asker)
            )
            await asyncio.wait_for(asker.asked.wait(), 5)
            call.cancel()
            await call

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(cancel_during_ask())

        assert notes_kit.read_rows("SELECT status FROM asks") == [("pending",)]
        assert notes_kit.read_rows("SELECT command FROM audit") == []

    def test_ask_goes_to_caller_by_title(self, notes_kit):
        """friend1's no-argument call asks friend1 with only the title.

        A Yes counts only from the person who made the call, and a
        command with no arguments omits the argument summary.
        """
        asker = FakeAsker(Outcome.YES, notes_kit.clock)

        notes_kit.call("clear_notes", asker=asker, person="friend1")

        assert [(ask.person, ask.question) for ask in asker.asks] == [
            ("friend1", "Clear all notes?")
        ]

    def test_ask_includes_sanitized_argument_summary(self, make_kit):
        """A marked command with arguments includes a sanitized summary.

        The person who presses Yes needs to see what the command will
        send, and model text must not hide it with line breaks, markdown
        or @everyone.
        """
        tool = Tool("mailer", max_handlers=1)

        @tool.command(
            title="Send a note",
            mutating=True,
            approval=True,
            **LIMITS,
        )
        def send_note(
            body: Annotated[str, Field(max_length=200)],
        ) -> Done:
            """Pretends to send a note."""
            return Done({"sent": body}, write=VERIFIED)

        kit = make_kit([tool])
        asker = FakeAsker(Outcome.YES, kit.clock)

        kit.call(
            "send_note",
            {"body": "hi\n**@everyone** `now`"},
            asker=asker,
            person="friend1",
        )

        assert [(ask.person, ask.question) for ask in asker.asks] == [
            ("friend1", "Send a note: body=hi now")
        ]


class TestToolSet:
    """A ToolSet refuses unsafe tool setups before any command runs."""

    def test_rejects_saved_state_without_scope(self):
        """A command that saves state needs a scope set on its Tool.

        Otherwise the command can make its change, then crash when its
        state is saved.
        """
        tool = Tool("memo", max_handlers=1)

        @tool.command(
            title="Save a memo", mutating=True, max_state_bytes=100, **LIMITS
        )
        def save_memo(call: Call) -> Done:
            """Saves a memo."""
            call.state.set("buy milk")
            return Done(None, write=VERIFIED)

        with pytest.raises(ValueError, match="save_memo.*must set state"):
            ToolSet([tool])

    def test_rejects_duplicate_command_names(self):
        """Two tools in one app cannot have commands with the same name.

        Otherwise the second silently replaces the first, so the model can
        run the wrong command.
        """
        tools = [build_memo_tool("user"), build_memo_tool("install")]

        with pytest.raises(
            ValueError, match="read_memo is in both memo-user and memo-install"
        ):
            ToolSet(tools)


class TestCallCommand:
    """Audit rows, crashes and bad arguments on the call path."""

    def test_each_mutating_call_writes_audit_row(self, notes_kit):
        """Each change leaves one row, refused ones too; a read leaves none.

        The audit rows are how an admin finds who changed what, who said
        Yes to it, and which changes were never sent.
        """
        asker = FakeAsker(Outcome.YES, notes_kit.clock)

        notes_kit.call("add_note", {"text": "buy milk"})
        notes_kit.call("list_notes")
        notes_kit.call("clear_notes", asker=asker)
        with pytest.raises(Fail):
            notes_kit.call(
                "clear_notes", asker=FakeAsker(Outcome.NO, notes_kit.clock)
            )

        [(ask_id,)] = notes_kit.read_rows(
            "SELECT id FROM asks WHERE status = 'yes'"
        )
        label = f"discord:admin:{ask_id}"
        assert notes_kit.read_rows(
            "SELECT person, command, approval, code, write FROM audit"
            " ORDER BY rowid"
        ) == [
            ("admin", "add_note", "", None, "verified"),
            ("admin", "clear_notes", label, None, "verified"),
            ("admin", "clear_notes", "", "declined", "not-sent"),
        ]

    @pytest.mark.parametrize(
        ("command", "code", "write", "audit_rows"),
        [
            pytest.param("read_broken", "unexpected", None, [], id="read"),
            pytest.param(
                "change_broken",
                "change-unknown",
                "unknown",
                [("change_broken", "change-unknown", "unknown")],
                id="mutating",
            ),
        ],
    )
    def test_command_crash_fails_and_audits_changes(
        self, make_kit, command, code, write, audit_rows
    ):
        """A crashing command raises Fail the model can read.

        A mutating crash still writes its audit row. A crash with no reply,
        or a half-run change with no row, would hide what happened.
        """
        kit = make_kit([crash])

        with pytest.raises(Fail) as crashed:
            kit.call(command)

        assert (crashed.value.code, crashed.value.write) == (code, write)
        assert kit.read_rows("SELECT command, code, write FROM audit") == (
            audit_rows
        )

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            pytest.param(
                {"text": "buy milk", "color": "red"},
                '"Add a note" was not run: it got an argument it does not'
                " take.",
                id="unknown-argument",
            ),
            pytest.param(
                {"text": "x" * 201},
                '"Add a note" was not run: text must be text of 1 to 200'
                " characters.",
                id="text-too-long",
            ),
        ],
    )
    def test_bad_arguments_refused_before_command_runs(
        self, notes_kit, args, message
    ):
        """Bad arguments get invalid-request; 200 non-ASCII characters pass.

        The tools file schema allows unknown keys, so this check is the
        only guard an in-process tool has. It must not refuse text in other
        languages that is within the limit.
        """
        with pytest.raises(Fail) as refused:
            notes_kit.call("add_note", args)
        notes_kit.call("add_note", {"text": "é" * 200})

        assert refused.value.code == "invalid-request"
        assert refused.value.message == message
        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "é" * 200}
        ]

    def test_slow_command_fails_at_its_deadline(self, make_kit):
        """A command past its deadline_ms gives deadline-exceeded.

        Without the deadline, one stuck command would leave the model
        waiting on its call with no answer.
        """
        kit = make_kit([slow])

        with pytest.raises(Fail) as late:
            kit.call("read_slow")

        assert late.value.code == "deadline-exceeded"

    def test_optional_union_accepts_null(self, make_kit):
        """JSON null for ``X | None = None`` passes None to the command.

        Small models often emit explicit null for optional fields, so
        the in-app server must pass None instead of refusing the call.
        """
        tool = Tool("search", max_handlers=1)

        @tool.command(title="Search items", **LIMITS)
        def search_items(
            month: Annotated[str, Field(max_length=7)] | None = None,
        ) -> dict:
            """Echoes the month argument as the command received it."""
            return {"month": month}

        kit = make_kit([tool])

        result = kit.call("search_items", {"month": None})

        assert result == {"month": None}


class TestBuildServer:
    """The server serves each command as an MCP tool, for trusted callers."""

    def test_lists_each_command_with_its_hints(self, notes_kit):
        """tools/list gives each command's title and MCP hints.

        An app reads this list to tell its model the commands. A lost
        destructiveHint would hide that a command asks for a yes.
        """

        async def list_tools():
            """Returns the tools a FastMCP client lists from the server."""
            async with Client(notes_kit.server) as client:
                return await client.list_tools()

        tools = asyncio.run(list_tools())

        assert [
            (
                tool.name,
                tool.title,
                tool.annotations.read_only_hint,
                tool.annotations.destructive_hint,
            )
            for tool in tools
        ] == [
            ("add_note", "Add a note", False, False),
            ("clear_notes", "Clear all notes", False, True),
            ("close_note", "Close a note", False, False),
            ("list_notes", "List the notes", True, False),
        ]

    def test_refuses_call_without_request(self, notes_kit):
        """A call whose meta names no person gets invalid-request.

        Otherwise an app that calls the server with its own client would
        run commands with no person to ask or to key tool state by.
        """

        async def call_without_request():
            """Calls list_notes with no Request in the call's meta."""
            async with Client(notes_kit.server) as client:
                return await client.call_tool(
                    "list_notes", {}, raise_on_error=False
                )

        result = asyncio.run(call_without_request())

        assert result.is_error
        assert result.structured_content["code"] == "invalid-request"


class TestToolState:
    """Tool state comes back only in its chat, user or install scope."""

    def test_chat_state_stays_in_its_conversation(self, notes_kit):
        """Each chat lists only its own notes, numbered from 1.

        This is what makes "close 2" mean the note shown as 2 in that
        chat, and keeps each chat's notes apart from every other chat's.
        """
        notes_kit.call("add_note", {"text": "buy milk"})
        notes_kit.call(
            "add_note", {"text": "call mum"}, conversation="discord-ch:2"
        )

        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"}
        ]
        assert notes_kit.call("list_notes", conversation="discord-ch:2") == [
            {"number": 1, "text": "call mum"}
        ]

    def test_concurrent_calls_keep_every_change(self, notes_kit):
        """Three add_note calls at once keep all three notes.

        A model often sends several tool calls in one turn, and a call that
        saves over another's change would lose a note with no error.
        """
        texts = ["buy milk", "eggs", "bread"]

        async def add_all():
            """Starts one add_note per text and waits for all of them."""
            await asyncio.gather(
                *(notes_kit.build_call("add_note", {"text": t}) for t in texts)
            )

        asyncio.run(add_all())

        notes = notes_kit.call("list_notes")
        assert sorted(note["text"] for note in notes) == sorted(texts)

    def test_user_state_follows_person_across_chats(self, make_kit):
        """Admin reads their memo in another chat; friend1 reads none.

        Keying it to the conversation would split one person's state;
        keying it to the install would let two people share it.
        """
        kit = make_kit([build_memo_tool("user")])

        kit.call("save_memo", {"text": "likes tea"})

        assert kit.call("read_memo", conversation="discord-ch:2") == (
            "likes tea"
        )
        assert kit.call("read_memo", person="friend1") is None

    def test_install_state_shared_by_everyone(self, make_kit):
        """A memo saved by admin comes back for friend1 in another chat.

        Install state is the one value every person and chat shares.
        """
        kit = make_kit([build_memo_tool("install")])

        kit.call("save_memo", {"text": "back at noon"})

        assert (
            kit.call(
                "read_memo", person="friend1", conversation="discord-ch:2"
            )
            == "back at noon"
        )


class TestOutcomeChecks:
    """In-app command Fail codes and write states match ``neurokit mcp``."""

    @pytest.mark.parametrize(
        ("mutating", "raised", "want_code", "want_write", "want_audit"),
        [
            pytest.param(
                False,
                Fail("undeclared-code", "internal detail"),
                "unexpected",
                None,
                [],
                id="read-undeclared",
            ),
            pytest.param(
                False,
                Fail("deadline-exceeded", "fake timeout"),
                "unexpected",
                None,
                [],
                id="server-only-code",
            ),
            pytest.param(
                True,
                Fail("undeclared-code", "internal detail", write=NOT_SENT),
                "unexpected",
                "not-sent",
                [("run_item", "unexpected", "not-sent")],
                id="mutating-undeclared-not-sent",
            ),
        ],
    )
    def test_undeclared_code_becomes_unexpected_keeping_write(
        self, make_kit, mutating, raised, want_code, want_write, want_audit
    ):
        """An undeclared or server-only code becomes unexpected, write kept.

        Matching ``neurokit mcp`` stops undocumented codes and private
        messages from reaching the model. A mutating command keeps its
        valid write, so the model still knows whether to try again.
        """
        tool = Tool("check", max_handlers=1)

        @tool.command(title="Run item", mutating=mutating, **LIMITS)
        def run_item() -> object:
            """Raises the test Fail."""
            raise raised

        kit = make_kit([tool])

        with pytest.raises(Fail) as caught:
            kit.call("run_item")

        assert (caught.value.code, caught.value.write) == (
            want_code,
            want_write,
        )
        assert caught.value.message == '"Run item" stopped with an error.'
        assert kit.read_rows("SELECT command, code, write FROM audit") == (
            want_audit
        )

    def test_declared_and_shared_codes_pass_through(self, make_kit):
        """Declared errors and shared handler codes keep code and message.

        The model relies on documented codes and repair text to recover
        from expected failures.
        """
        tool = Tool("check", max_handlers=1)

        @tool.command(title="Read item", errors=["no-item"], **LIMITS)
        def read_item(kind: Literal["declared", "shared"]) -> str:
            """Raises a declared or shared Fail."""
            if kind == "declared":
                raise Fail("no-item", "call list first")
            raise Fail("not-found", "item missing")

        kit = make_kit([tool])

        with pytest.raises(Fail) as declared:
            kit.call("read_item", {"kind": "declared"})
        with pytest.raises(Fail) as shared:
            kit.call("read_item", {"kind": "shared"})

        assert (declared.value.code, declared.value.message) == (
            "no-item",
            "call list first",
        )
        assert (shared.value.code, shared.value.message) == (
            "not-found",
            "item missing",
        )

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param({"ok": True}, id="plain-return"),
            pytest.param(
                Done({"ok": True}, write="bogus"), id="done-invalid-write"
            ),
            pytest.param(Fail("no-item", "missing"), id="fail-missing-write"),
            pytest.param(
                Fail("undeclared", "secret"), id="undeclared-without-write"
            ),
        ],
    )
    def test_mutating_unclear_write_becomes_change_unknown(
        self, make_kit, outcome
    ):
        """A mutating reply with no valid write becomes change-unknown.

        Callers retry not-sent and trust verified, so unclear mutating
        outcomes must report change-unknown and audit as unknown.
        """
        tool = Tool("check", max_handlers=1)

        @tool.command(
            title="Change item", mutating=True, errors=["no-item"], **LIMITS
        )
        def change_item() -> object:
            """Returns or raises the test outcome."""
            if isinstance(outcome, Fail):
                raise outcome
            return outcome

        kit = make_kit([tool])

        with pytest.raises(Fail) as caught:
            kit.call("change_item")

        assert (caught.value.code, caught.value.write) == (
            "change-unknown",
            "unknown",
        )
        assert kit.read_rows("SELECT command, code, write FROM audit") == [
            ("change_item", "change-unknown", "unknown")
        ]

    def test_valid_mutating_pairs_pass_through(self, make_kit):
        """Valid mutating Done and Fail pairings keep their code and message.

        A preview with NOT_SENT, verification-failed with SENT, and
        change-unknown with UNKNOWN are valid mutating outcomes.
        """
        tool = Tool("check", max_handlers=1)

        @tool.command(title="Change item", mutating=True, **LIMITS)
        def change_item(kind: Literal["preview", "verify", "unknown"]) -> Done:
            """Returns or raises one valid mutating outcome."""
            if kind == "preview":
                return Done({"preview": True}, write=NOT_SENT)
            if kind == "verify":
                raise Fail("verification-failed", "mismatch", write=SENT)
            raise Fail("change-unknown", "timed out after post", write=UNKNOWN)

        kit = make_kit([tool])

        preview = kit.call("change_item", {"kind": "preview"})
        with pytest.raises(Fail) as verify:
            kit.call("change_item", {"kind": "verify"})
        with pytest.raises(Fail) as unknown:
            kit.call("change_item", {"kind": "unknown"})

        assert (preview.result, preview.write) == (
            {"preview": True},
            "not-sent",
        )
        assert (verify.value.code, verify.value.write) == (
            "verification-failed",
            "sent",
        )
        assert (
            unknown.value.code,
            unknown.value.write,
            unknown.value.message,
        ) == ("change-unknown", "unknown", "timed out after post")
