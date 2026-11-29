"""Asks a person for a yes before a marked command runs.

A No, a late answer or a missing asker is a refusal the model can read.
Read ``ask_for_approval`` first.
"""

import logging
import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from neurokit.answer import NOT_SENT, Fail

if TYPE_CHECKING:
    from neurokit.app.calls import Request

logger = logging.getLogger(__name__)
ASK_SECONDS = 300.0
# status is pending until the ask closes as yes, no, expired or unavailable.
CREATE_ASKS = """
CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY,
    person TEXT NOT NULL,
    command TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
)"""


class Outcome(StrEnum):
    """How an ask ended."""

    YES = "yes"
    NO = "no"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Ask:
    """One yes-or-no question for one person about one command."""

    person: str
    command: str
    question: str
    ask_id: str
    timeout_seconds: float = ASK_SECONDS


class ApprovalUnavailable(Exception):
    """The front end cannot ask this person, such as when a send fails."""


class Asker(Protocol):
    """Asks one person a question and returns the answer."""

    async def ask(self, question: Ask) -> Outcome:
        """Returns the outcome, or raises ApprovalUnavailable.

        It bounds its own wait with ``question.timeout_seconds``, since the
        gate sets no timer.
        """


def make_ask(person: str, command: dict) -> Ask:
    """Builds the question from the command's title: "Clear all notes?".

    Model text never reaches the question, so a misled model cannot make a
    risky action look harmless.
    """
    return Ask(
        person=person,
        command=command["name"],
        question=f"{command['title']}?",
        ask_id=f"ask-{uuid.uuid4().hex[:12]}",
    )


class AskStore:
    """The kit.db table asks: one row per question, pending until answered.

    Use it from the event loop thread only, as ``StateStore``.
    """

    def __init__(self, db_path: Path) -> None:
        """Opens kit.db and creates the asks table when it is missing."""
        self.db = sqlite3.connect(db_path)
        with self.db:
            self.db.execute(CREATE_ASKS)

    def record_ask(self, ask: Ask, now: float) -> None:
        """Adds the ask as pending, with its expiry time."""
        expires_at = now + ask.timeout_seconds
        with self.db:
            self.db.execute(
                "INSERT INTO asks VALUES (?, ?, ?, 'pending', ?, ?)",
                (ask.ask_id, ask.person, ask.command, now, expires_at),
            )

    def close_ask(self, ask_id: str, status: str) -> None:
        """Sets yes, no, expired or unavailable on a pending ask."""
        with self.db:
            self.db.execute(
                "UPDATE asks SET status = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, ask_id),
            )

    def close(self) -> None:
        """Closes the connection to kit.db."""
        self.db.close()


async def ask_for_approval(
    command: dict,
    ctx: "Request",
    asker: Asker | None,
    *,
    asks: AskStore,
    clock: Callable[[], float],
) -> str:
    """Asks for a yes and returns the label, like ``discord:admin:ask-42``.

    A No, a Yes once the ask is ``timeout_seconds`` old, or no way to ask
    raises Fail with write NOT_SENT.
    """
    ask = make_ask(ctx.person, command)
    started = clock()
    asks.record_ask(ask, started)
    try:
        if asker is None:
            raise ApprovalUnavailable("no asker for this request")
        outcome = await asker.ask(ask)
    except TimeoutError:
        # An asker that bounds its wait with asyncio.wait_for raises this.
        outcome = Outcome.EXPIRED
    except Exception as error:
        if not isinstance(error, ApprovalUnavailable):
            logger.exception("asking for a yes to %s failed", ask.command)
        asks.close_ask(ask.ask_id, "unavailable")
        message = build_refusal_message(
            "approval-unavailable", title=command["title"]
        )
        raise Fail("approval-unavailable", message, write=NOT_SENT) from None
    # An answer that comes after the timeout counts as expired.
    if clock() - started >= ask.timeout_seconds:
        outcome = Outcome.EXPIRED
    asks.close_ask(ask.ask_id, outcome.value)
    if outcome is not Outcome.YES:
        message = build_refusal_message("declined", title=command["title"])
        raise Fail("declined", message, write=NOT_SENT)
    return f"{ctx.front_end}:{ctx.person}:{ask.ask_id}"


def build_refusal_message(code: str, *, title: str) -> str:
    """Returns the model's line for a refused call, naming only the title.

    Example: '"Clear all notes" was not run: the answer was No, so it must
    not be done another way.'
    """
    if code == "declined":
        return (
            f'"{title}" was not run: the answer was No, so it must not be'
            " done another way."
        )
    if code == "approval-unavailable":
        return (
            f'"{title}" needs a yes that could not be asked for, so it was'
            " not run and must not be done another way."
        )
    raise ValueError(f"no refusal message for {code}")
