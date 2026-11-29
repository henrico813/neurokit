"""Tests for ``call_command``: the approval gate, audit rows and tool state.

They run the notes sample and small test tools with a fake asker and a fake
clock, and read kit.db with SQL, as an admin would.
"""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Annotated

import pytest
from pydantic import Field

from neurokit import VERIFIED, Broker, Call, Done, Fail
from neurokit.app.approvals import ApprovalUnavailable, AskStore, Outcome
from neurokit.app.calls import Request, ToolSet, call_command
from neurokit.app.state import StateStore
from neurokit.tools import load_broker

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
    """A front end that gives one answer, or one error, after wait_seconds."""

    def __init__(self, outcome, clock, wait_seconds=0):
        """Keeps the answer or error, the clock and how long it takes."""
        self.outcome = outcome
        self.clock = clock
        self.wait_seconds = wait_seconds
        self.asks = []

    async def ask(self, question):
        """Keeps the ask, moves the clock, then returns or raises."""
        self.asks.append(question)
        self.clock.now += self.wait_seconds
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class Kit:
    """A ToolSet with its kit.db stores and a fake clock."""

    def __init__(self, db_path, brokers):
        """Opens the stores on db_path for the brokers' commands."""
        self.db_path = db_path
        self.clock = FakeClock()
        self.tools = ToolSet(brokers)
        self.state = StateStore(db_path)
        self.asks = AskStore(db_path)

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
            front_end="discord",
            conversation=conversation,
            way_in="chat",
        )
        return call_command(
            command,
            args or {},
            ctx,
            asker,
            tools=self.tools,
            state=self.state,
            asks=self.asks,
            clock=self.clock,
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
    broker = Broker(
        f"memo-{scope}", broker_url_env="MEMO_URL", max_handlers=1, state=scope
    )

    @broker.command(
        title="Save a memo", mutating=True, max_state_bytes=100, **LIMITS
    )
    def save_memo(
        text: Annotated[str, Field(max_length=50)], call: Call
    ) -> Done:
        """Saves the memo."""
        call.state.set(text)
        return Done(None, write=VERIFIED)

    @broker.command(title="Read the memo", max_state_bytes=100, **LIMITS)
    def read_memo(call: Call) -> str | None:
        """Returns the memo, or None."""
        return call.state.get()

    return broker


crash = Broker("crash", broker_url_env="CRASH_URL", max_handlers=1)


@crash.command(title="Read a broken thing", **LIMITS)
def read_broken() -> str:
    """Raises, as a tool with a bug does."""
    raise RuntimeError("bug in the tool")


@crash.command(title="Change a broken thing", mutating=True, **LIMITS)
def change_broken() -> Done:
    """Raises, as a tool with a bug does."""
    raise RuntimeError("bug in the tool")


@pytest.fixture
def make_kit(tmp_path):
    """Returns a function that builds a Kit over a new kit.db."""
    kits = []

    def build(brokers):
        """Builds a Kit for the brokers and closes it after the test."""
        kits.append(Kit(tmp_path / "kit.db", brokers))
        return kits[-1]

    yield build
    for kit in kits:
        kit.close()


@pytest.fixture
def notes_kit(make_kit):
    """A Kit with only the notes sample, whose chat state starts empty."""
    return make_kit([load_broker(SAMPLE_TOOLS / "notes.py")])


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

    def test_ask_goes_to_caller_by_title(self, notes_kit):
        """friend1's call asks friend1, with only the command's title.

        A Yes counts only from the person who made the call, and model
        text in the question could make a risky command look harmless.
        """
        asker = FakeAsker(Outcome.YES, notes_kit.clock)

        notes_kit.call("clear_notes", asker=asker, person="friend1")

        assert [(ask.person, ask.question) for ask in asker.asks] == [
            ("friend1", "Clear all notes?")
        ]

    def test_unmarked_command_never_asks(self, notes_kit):
        """add_note runs with no question, even when an asker is there.

        Asking before every change would train people to press Yes
        without reading.
        """
        asker = FakeAsker(Outcome.NO, notes_kit.clock)

        notes_kit.call("add_note", {"text": "buy milk"}, asker=asker)

        assert asker.asks == []
        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"}
        ]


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

        label = f"discord:admin:{asker.asks[0].ask_id}"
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
        """A crash is a Fail the model can read, and a change is audited.

        A crash with no reply, or a half-run change with no row, would hide
        what happened.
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


class TestToolState:
    """Tool state comes back only in its chat, person or install."""

    def test_chat_state_stays_in_its_conversation(self, notes_kit):
        """Each chat lists only its own notes, numbered from 1.

        This is what makes "close 2" mean the note shown as 2 in that
        chat, and keeps one chat's notes from another.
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

        assert notes_kit.call("list_notes") == [
            {"number": 1, "text": "buy milk"},
            {"number": 2, "text": "eggs"},
            {"number": 3, "text": "bread"},
        ]

    def test_user_state_follows_person_across_chats(self, make_kit):
        """admin reads their memo in another chat; friend1 reads none.

        A key from the conversation would split one person's state, and
        a wrong key the other way would let two people share it.
        """
        kit = make_kit([build_memo_tool("user")])

        kit.call("save_memo", {"text": "likes tea"})

        assert kit.call("read_memo", conversation="discord-ch:2") == (
            "likes tea"
        )
        assert kit.call("read_memo", person="friend1") is None

    def test_install_state_shared_by_everyone(self, make_kit):
        """A memo admin saves comes back for friend1 in another chat.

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
