"""Asks a person for a yes before a command marked for approval runs.

The ask takes two rounds of one MCP tool call. The server records the ask
and returns its question; the app's elicitation handler asks the person,
and the client calls again with the answer. A No, a late answer or a missing asker
is a refusal the model can read. Read ``ask_for_approval`` first. The
Hermes gateway asks the person itself, then records the answer with
``record_gateway_approval``.
"""

import asyncio
import json
import logging
import re
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from mcp.types import (
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
)

from neurokit.answer import NOT_SENT, Fail

if TYPE_CHECKING:
    from neurokit.app.calls import Request

_logger = logging.getLogger(__name__)
_ASK_SECONDS = 300.0
_MAX_SUMMARY_CHARS = 200
# Markdown and mass mentions removed from approval summaries, so model
# text shows as one plain line in the chat.
_LINE_PREFIX = re.compile(r"^\s*(?:#{1,6}\s+|>{1,3}\s*)+", re.MULTILINE)
_ESCAPED_MARKDOWN = re.compile(r"\\([*_`~|\[\]()#>@\\])")
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\(([^)]*)\)")
_MARKDOWN_SYMBOLS = re.compile(r"[*`~|]")
# Keeps a _ inside a word, such as my_page, and drops emphasis marks.
_MARKDOWN_UNDERSCORE = re.compile(r"_{2,}|(?<!\w)_|_(?!\w)")
_MENTIONS = re.compile(r"@(?:everyone|here)\b", re.IGNORECASE)
# The key of the ask in the round's input requests and in the answers.
_ASK_KEY = "approval"
_YES_SCHEMA = {
    "type": "object",
    "properties": {"approve": {"type": "boolean"}},
    "required": ["approve"],
}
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
    """How an ask ended.

    build_elicitation_handler accepts the command only for YES. NO and
    EXPIRED both refuse it, as read_approval reports.
    """

    YES = "yes"
    NO = "no"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Ask:
    """One yes-or-no question for one person about one command.

    build_elicitation_handler makes one Ask per server question and passes
    it to the Asker. The handler stops waiting after timeout_seconds.
    """

    person: str
    command: str
    question: str
    timeout_seconds: float = _ASK_SECONDS


class ApprovalUnavailable(Exception):
    """The asker cannot reach this person, such as when a send fails.

    The handler turns it into a cancel, which the server reports as
    approval-unavailable.
    """


class Asker(Protocol):
    """Asks one person a question and returns the answer.

    build_elicitation_handler calls ask on the Asker it gets. Any other
    exception is logged and cancels the question.
    """

    async def ask(self, question: Ask) -> Outcome:
        """Returns the outcome, or raises ApprovalUnavailable.

        The handler cancels this call after ``question.timeout_seconds``.

        Args:
            question: The person, the command, the question text and the
                time allowed for the answer.

        Returns:
            The person's answer. Only YES accepts the command; any other
            outcome refuses it.
        """


class AskStore:
    """The asks table in kit.db: one row per question, pending until answered.

    Use it from the event loop thread only, like ``StateStore``.
    """

    def __init__(self, db_path: Path) -> None:
        """Opens kit.db and creates the asks table when it is missing.

        The connection stays open until ``close`` is called.

        Args:
            db_path: The kit.db file. SQLite creates it when it is missing.
        """
        self._db = sqlite3.connect(db_path)
        with self._db:
            self._db.execute(_CREATE_ASKS)

    def _record_ask(
        self, ask_id: str, person: str, command: str, now: float
    ) -> None:
        """Adds the ask as pending, with its expiry time.

        The ask expires ``_ASK_SECONDS`` after ``now``.

        Args:
            ask_id: The ID that the answer must match.
            person: The person the ask is for.
            command: The name of the command that the ask guards.
            now: The clock reading when the ask was made, in seconds.
        """
        expires_at = now + _ASK_SECONDS
        with self._db:
            self._db.execute(
                "INSERT INTO asks VALUES (?, ?, ?, 'pending', ?, ?)",
                (ask_id, person, command, now, expires_at),
            )

    def _close_ask(self, ask_id: str, status: str) -> bool:
        """Sets yes, no, expired or unavailable on a pending ask.

        Returns False when the ask was not pending, so one Yes runs one
        call.

        Args:
            ask_id: The ID of the ask to close.
            status: The new status, such as yes, no or expired.

        Returns:
            True when this call closed the pending ask, False otherwise.
        """
        with self._db:
            closed = self._db.execute(
                "UPDATE asks SET status = ?"
                " WHERE id = ? AND status = 'pending'",
                (status, ask_id),
            )
        return closed.rowcount == 1

    def close(self) -> None:
        """Closes the connection to kit.db.

        The package does not call it yet, so the store's connection stays
        open.
        """
        self._db.close()


def format_approval_prompt(title: str, args: Mapping[str, object]) -> str:
    """Returns the approval prompt text for a command and its arguments.

    Shows only the title when the call has no arguments, and appends a
    sanitized single-line summary capped at 200 characters otherwise.

    Args:
        title: The command's title from its tool definition.
        args: The call's arguments, keyed by parameter name.

    Returns:
        The prompt text to show the person.
    """
    summary = summarize_approval_args(args)
    if not summary:
        return title
    return f"{title}: {summary}"


def summarize_approval_args(args: Mapping[str, object]) -> str:
    """Returns a sanitized single-line summary of call arguments.

    Returns an empty string when args is empty. Summaries longer than
    200 characters are cut and end with ``...``.

    Args:
        args: The call's arguments, keyed by parameter name.

    Returns:
        A single-line summary of at most 200 characters, or an empty
        string when there are no arguments.
    """
    if not args:
        return ""
    parts = []
    for key, value in args.items():
        clean_key = _clean_summary_text(str(key))
        clean_value = _clean_summary_text(_format_arg_value(value))
        parts.append(f"{clean_key}={clean_value}")
    summary = ", ".join(parts)
    if len(summary) > _MAX_SUMMARY_CHARS:
        cut = summary[: _MAX_SUMMARY_CHARS - 3].rstrip()
        # A cut inside a word such as "@herexxxx" can leave a new "@here".
        cut = " ".join(_repeat_until_stable(_strip_mentions, cut).split())
        summary = f"{cut}..."
    return summary


def record_gateway_approval(
    command: str,
    title: str,
    ctx: "Request",
    choice: str | None,
    *,
    asks: AskStore,
    clock: Callable[[], float] = time.time,
) -> str:
    """Records a gateway approval choice and returns its audit label.

    The gateway uses this for served commands listed under ``approve``
    in app.toml before sending the call to the MCP server. Hermes has
    already asked the person, so the ask row opens and closes in this
    one call. Only ``approved`` returns a label. ``denied`` raises
    ``declined``, and any other choice, such as None after a timeout or
    /yolo, raises ``approval-unavailable``.

    Args:
        command: The tools file name of the command, such as open_link.
        title: The command's title, quoted in refusal messages.
        ctx: The Request naming the person, app and platform.
        choice: The recorded choice, ``approved``, ``denied`` or None.
        asks: The store that records and closes the ask row.
        clock: Returns the current time in seconds.

    Returns:
        The audit label joining platform, person and ask ID with colons.

    Raises:
        Fail: With code ``declined`` or ``approval-unavailable`` and
            write ``NOT_SENT`` when choice is not ``approved``.
    """
    ask_id = f"ask-{uuid.uuid4().hex[:12]}"
    asks._record_ask(ask_id, ctx.person, command, clock())
    if choice == "approved":
        asks._close_ask(ask_id, Outcome.YES.value)
        return f"{ctx.platform}:{ctx.person}:{ask_id}"
    if choice == "denied":
        asks._close_ask(ask_id, Outcome.NO.value)
        message = _build_refusal_message("declined", title=title)
        raise Fail("declined", message, write=NOT_SENT)
    asks._close_ask(ask_id, "unavailable")
    message = _build_refusal_message("approval-unavailable", title=title)
    raise Fail("approval-unavailable", message, write=NOT_SENT)


def ask_for_approval(
    command: dict,
    ctx: "Request",
    args: Mapping[str, object] | None = None,
    *,
    asks: AskStore,
    clock: Callable[[], float],
) -> InputRequiredResult:
    """Records a pending ask and returns the round that asks the person.

    The question is the command's title, such as "Clear all notes?", or
    the title and a one-line argument summary, such as "Send a note:
    body=hi". The ``?`` is added only when the call has no arguments.
    Model text reaches the summary, so it is cut to 200 characters with
    line breaks, markdown and @everyone or @here removed. FastMCP seals
    the request state, so the app cannot change it before the next
    round.

    Args:
        command: The command's dict, with its name and title.
        ctx: The request that makes the ask. Its fields are saved with
            the ask state.
        args: The call's arguments to summarize in the prompt, or None.
        asks: The store that records the pending ask.
        clock: Returns the current time in seconds.

    Returns:
        The round that asks the person, with the question and the state
        that the next round needs.
    """
    ask_id = f"ask-{uuid.uuid4().hex[:12]}"
    asked_at = clock()
    asks._record_ask(ask_id, ctx.person, command["name"], asked_at)
    prompt = format_approval_prompt(command["title"], args or {})
    has_arguments = bool(args)
    question = prompt if has_arguments else f"{prompt}?"
    params = ElicitRequestFormParams(
        message=question, requested_schema=_YES_SCHEMA
    )
    request_state = {
        "ask_id": ask_id,
        "command": command["name"],
        "request": asdict(ctx),
        "asked_at": asked_at,
    }
    return InputRequiredResult(
        result_type="input_required",
        input_requests={
            _ASK_KEY: ElicitRequest(method="elicitation/create", params=params)
        },
        request_state=json.dumps(request_state),
    )


def read_approval(
    command: dict,
    ctx: "Request",
    request_state: str | None,
    answers: Mapping[str, object] | None,
    *,
    asks: AskStore,
    clock: Callable[[], float],
) -> str:
    """Closes the ask with the person's answer and returns its audit label.

    The label looks like ``discord:admin:ask-42``.

    Raises Fail with write NOT_SENT when the person says No, when the answer
    comes ``_ASK_SECONDS`` or more after the ask, or when the asker could
    not reach the person. An answer for another request or command, or one
    whose ask is already closed, is refused the same way.

    Args:
        command: The command's dict, with its name and title.
        ctx: The request that the ask was made for.
        request_state: The JSON state that ask_for_approval saved, or
            None.
        answers: The round's answers by key, or None.
        asks: The store that closes the ask.
        clock: Returns the current time in seconds.

    Returns:
        The audit label, which joins the platform, the person and the
        ask ID with colons.

    Raises:
        Fail: With the code approval-unavailable or declined, and
            write NOT_SENT.
    """
    title = command["title"]
    unavailable = Fail(
        "approval-unavailable",
        _build_refusal_message("approval-unavailable", title=title),
        write=NOT_SENT,
    )
    asked = json.loads(request_state) if request_state else {}
    answer = (answers or {}).get(_ASK_KEY)
    if (
        asked.get("request") != asdict(ctx)
        or asked.get("command") != command["name"]
        or not isinstance(answer, ElicitResult)
    ):
        raise unavailable
    if clock() - asked["asked_at"] >= _ASK_SECONDS:
        status = Outcome.EXPIRED.value
    elif answer.action == "cancel":
        status = "unavailable"
    elif answer.action == "accept" and answer.content == {"approve": True}:
        status = Outcome.YES.value
    else:
        status = Outcome.NO.value
    if not asks._close_ask(asked["ask_id"], status) or status == "unavailable":
        raise unavailable
    if status != Outcome.YES.value:
        message = _build_refusal_message("declined", title=title)
        raise Fail("declined", message, write=NOT_SENT)
    return f"{ctx.platform}:{ctx.person}:{asked['ask_id']}"


def build_elicitation_handler(
    asker: Asker | None, *, person: str, command: str
) -> Callable:
    """Returns a FastMCP elicitation handler that asks person through asker.

    A Yes accepts the ask and a No declines it. A missing asker, an asker
    error or a passed timeout cancels it, which the server reads as
    approval-unavailable, or as expired when the answer is late. Any other
    elicitation is cancelled, so it never gets a Yes it did not ask for.

    Args:
        asker: The asker that puts the question to the person, or None
            when no one can be asked.
        person: The person the question is for.
        command: The name of the command that the question is about.

    Returns:
        The async handler that answers each elicitation request.
    """

    async def ask_person(
        message, response_type, params, context
    ) -> ElicitResult:
        """Returns the person's Yes or No to the server's question.

        A missing asker or a schema other than the Yes-or-No one is
        cancelled, so no other prompt can get a Yes.

        Args:
            message: The question text that the server sends.
            response_type: Not used here.
            params: The elicitation parameters. Only the requested schema
                is checked.
            context: Not used here.

        Returns:
            Accept with a Yes, decline on any other outcome, and cancel
            when the asker is missing, fails or times out.
        """
        if asker is None or params.requested_schema != _YES_SCHEMA:
            return ElicitResult(action="cancel")
        ask = Ask(person=person, command=command, question=message)
        try:
            outcome = await asyncio.wait_for(
                asker.ask(ask), ask.timeout_seconds
            )
        except (ApprovalUnavailable, TimeoutError):
            return ElicitResult(action="cancel")
        except Exception:
            _logger.exception("asking for a yes to %s failed", command)
            return ElicitResult(action="cancel")
        if outcome is Outcome.YES:
            return ElicitResult(action="accept", content={"approve": True})
        return ElicitResult(action="decline")

    return ask_person


def _build_refusal_message(code: str, *, title: str) -> str:
    """Returns the refusal message a refused call gives the model.

    It names only the command's title.

    Example: '"Clear all notes" was not run: the answer was No, so it must
    not be done another way.'

    Args:
        code: The refusal kind, declined or approval-unavailable.
        title: The command's title, which the message quotes.

    Returns:
        The refusal text that the model reads.

    Raises:
        ValueError: When code is any other value.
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


def _format_arg_value(value: object) -> str:
    """Returns one argument value as plain text before sanitization.

    Args:
        value: One value from the call's arguments.

    Returns:
        Strings unchanged, booleans and None as JSON words, numbers as
        text, and containers as JSON.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def _unwrap_link(match: re.Match[str]) -> str:
    """Returns link text and URL without markdown bracket syntax.

    Args:
        match: A regex match with the label in group 1 and URL in group 2.

    Returns:
        The label followed by the URL in parentheses, or only the URL when
        the label is empty.
    """
    label = match.group(1)
    target = match.group(2)
    if not label:
        return target
    return f"{label} ({target})"


def _repeat_until_stable(clean: Callable[[str], str], text: str) -> str:
    """Applies one cleaning pass until the text stops changing.

    One pass can expose a new match. Removing the mention from
    "@every@everyoneone" leaves "@everyone", and removing it from
    "[click]@here(url)" leaves a link.

    Args:
        clean: One cleaning pass over the text.
        text: The text to clean.

    Returns:
        The text once another pass would change nothing.
    """
    while True:
        next_text = clean(text)
        if next_text == text:
            return text
        text = next_text


def _strip_mentions(text: str) -> str:
    """Removes the @everyone and @here mentions that one pass finds.

    Args:
        text: The text to clean.

    Returns:
        The text without those mentions.
    """
    return _MENTIONS.sub("", text)


def _clean_summary_text(text: str) -> str:
    """Turns text into one plain line without markdown or mass mentions.

    Args:
        text: Raw argument text or JSON text from a tool call.

    Returns:
        A single-line string with newlines, markdown formatting, and
        @everyone or @here mentions removed.
    """
    return _repeat_until_stable(_clean_summary_once, text)


def _clean_summary_once(text: str) -> str:
    """Runs each summary cleaning step once, in order.

    Args:
        text: Raw argument text or the result of an earlier pass.

    Returns:
        The text after one pass, which can still hold a new match.
    """
    cleaned = _LINE_PREFIX.sub("", text)
    cleaned = " ".join(cleaned.split())
    cleaned = _ESCAPED_MARKDOWN.sub(r"\1", cleaned)
    cleaned = _MARKDOWN_LINK.sub(_unwrap_link, cleaned)
    cleaned = _MARKDOWN_SYMBOLS.sub("", cleaned)
    cleaned = _MARKDOWN_UNDERSCORE.sub("", cleaned)
    cleaned = _strip_mentions(cleaned)
    return " ".join(cleaned.split())
