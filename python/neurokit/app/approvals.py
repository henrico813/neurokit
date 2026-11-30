"""Asks a person for a yes before a command marked for approval runs.

A No, a late answer or a missing asker is a refusal the model can read.
Read ``ask_for_approval`` first.
"""

import asyncio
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
_ASK_SECONDS = 300.0
# status is pending until the ask closes as yes, no, expired or unavailable.
_CREATE_ASKS = """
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
    timeout_seconds: float = _ASK_SECONDS


class ApprovalUnavailable(Exception):
    """The asker cannot reach this person, such as when a send fails."""


class Asker(Protocol):
    """Asks one person a question and returns the answer."""

    async def ask(self, question: Ask) -> Outcome:
        """Returns the outcome, or raises ApprovalUnavailable.

        The gate cancels this call after ``question.timeout_seconds`` and
        counts the ask as expired.
        """


def _make_ask(person: str, command: dict) -> Ask:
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
    """The asks table in kit.db: one row per question, pending until answered.

    Use it from the event loop thread only, like ``StateStore``.
    """

    def __init__(self, db_path: Path) -> None:
        """Opens kit.db and creates the asks table when it is missing."""
        self._db = sqlite3.connect(db_path)
        with self._db:
            self._db.execute(_CREATE_ASKS)

    def _record_ask(self, ask: Ask, now: float) -> None:
        """Adds the ask as pending, with its expiry time."""
        expires_at = now + ask.timeout_seconds
        with self._db:
            self._db.execute(
                "INSERT INTO asks VALUES (?, ?, ?, 'pending', ?, ?)",
                (ask.ask_id, ask.person, ask.command, now, expires_at),
            )

    def _close_ask(self, ask_id: str, status: str) -> None:
        """Sets yes, no, expired or unavailable on a pending ask."""
        with self._db:
            self._db.execute(
                "UPDATE asks SET status = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, ask_id),
            )

    def close(self) -> None:
        """Closes the connection to kit.db."""
        self._db.close()


async def ask_for_approval(
    command: dict,
    ctx: "Request",
    asker: Asker | None,
    *,
    asks: AskStore,
    clock: Callable[[], float],
) -> str:
    """Asks for a yes and returns the audit row's approval label.

    The label looks like ``discord:admin:ask-42``.

    Raises Fail with write NOT_SENT when the person says No, when the answer
    comes ``timeout_seconds`` or more after the ask, or when there is no
    asker or it cannot reach the person.
    """
    ask = _make_ask(ctx.person, command)
    started = clock()
    asks._record_ask(ask, started)
    try:
        if asker is None:
            raise ApprovalUnavailable("no asker for this request")
        outcome = await asyncio.wait_for(asker.ask(ask), ask.timeout_seconds)
    except TimeoutError:
        outcome = Outcome.EXPIRED
    except asyncio.CancelledError:
        # A failed close must not replace the cancellation.
        try:
            asks._close_ask(ask.ask_id, "unavailable")
        except sqlite3.Error:
            logger.exception("closing the ask for %s failed", ask.command)
        raise
    except Exception as error:
        if not isinstance(error, ApprovalUnavailable):
            logger.exception("asking for a yes to %s failed", ask.command)
        asks._close_ask(ask.ask_id, "unavailable")
        message = _build_refusal_message(
            "approval-unavailable", title=command["title"]
        )
        raise Fail("approval-unavailable", message, write=NOT_SENT) from None
    # An answer that comes after the timeout counts as expired.
    if clock() - started >= ask.timeout_seconds:
        outcome = Outcome.EXPIRED
    asks._close_ask(ask.ask_id, outcome.value)
    if outcome is not Outcome.YES:
        message = _build_refusal_message("declined", title=command["title"])
        raise Fail("declined", message, write=NOT_SENT)
    return f"{ctx.platform}:{ctx.person}:{ask.ask_id}"


def _build_refusal_message(code: str, *, title: str) -> str:
    """Returns the refusal message a refused call gives the model.

    It names only the command's title.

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
