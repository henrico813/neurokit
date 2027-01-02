"""The Hermes hooks that tie each tool call to a person in people.toml.

Read ``remember_sender``, ``check_tool_call``, ``record_human_choice``
and ``deliver_turn_files`` first, in the order Hermes calls them on a
turn.
"""

import hashlib
import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from neurokit.app.approvals import format_approval_prompt
from neurokit.app.people import find_person
from neurokit.gateway.profile import PLUGIN_NAME

_RECORD_SECONDS = 3600
# Hermes serves the plugin's skills under the plugin's name.
_SKILL_PREFIX = f"{PLUGIN_NAME}:"
# Starts each rule key. Hermes puts plugin_rule before it in the pattern key.
_RULE_PREFIX = "neurokit:"
_PATTERN_PREFIX = f"plugin_rule:{_RULE_PREFIX}"
_SKILL_TOOLS = frozenset({"skills_list", "skill_view"})
_APPROVED_CHOICES = frozenset({"once", "session", "always"})
_OUTSIDE_APP = "Only the app's tools can be used here."
_SKILL_EDIT = "The app's skills cannot be edited."
_NOT_LISTED = "The person who sent this message is not on the app's list."
# Hermes sends the file that a MEDIA tag names, in any letter case.
_MEDIA_TAG = re.compile(r"MEDIA:\s*\S+", re.IGNORECASE)
# Hermes sends the model's own text when the hook returns an empty one.
_LINK_REMOVED = "A file link was taken out of this reply."


@dataclass(frozen=True)
class TurnInfo:
    """Who sent one turn; conversation is the Hermes session ID.

    remember_sender creates one for each turn with a listed sender. The
    turn stores keep it for an hour.
    """

    person: str
    platform: str
    conversation: str


@dataclass(frozen=True)
class CallRecord:
    """One tool call check_tool_call let through, waiting for its body.

    ``choice`` is "approved" or "denied" once the approval message is
    answered.
    """

    tool_call_id: str
    session_id: str
    turn_id: str
    turn_seq: int
    command: str
    args_digest: str
    turn: TurnInfo
    choice: str | None = None


class TurnStore:
    """The turns, calls, last reads and reply lines stored in the last hour.

    A session's reply lines wait for its turn's end; the next turn's start
    drops any left over. Each turn's last successful read is kept so
    consecutive identical read-only calls can be refused.

    Hermes runs hooks and tool bodies on several agent threads, so each
    method holds one lock.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Starts empty; clock gives the seconds used to drop old entries.

        plugin.py builds the store with the default clock, so entries are
        aged on the monotonic clock.

        Args:
            clock: Returns the current time in seconds. Entries older than
                an hour by this clock are dropped.
        """
        self._clock = clock
        self._lock = threading.Lock()
        self._turns: dict[str, tuple[float, TurnInfo]] = {}
        self._calls: dict[tuple[str, str, str], tuple[float, CallRecord]] = {}
        self._reply_lines: dict[str, list[str]] = {}
        self._last_read: dict[str, tuple[float, tuple[str, str]]] = {}
        self._turn_seq: dict[str, tuple[float, int]] = {}

    def add_turn(self, turn_id: str, turn: TurnInfo) -> None:
        """Stores the sender of the turn.

        remember_sender calls it only for a listed sender. A second call
        with the same turn ID replaces the first.

        Args:
            turn_id: The Hermes turn ID that keys the entry.
            turn: The sender of the turn.
        """
        with self._lock:
            now = self._clock()
            self._drop_old(now)
            self._turns[turn_id] = (now, turn)

    def find_turn(self, turn_id: str) -> TurnInfo | None:
        """Returns the turn's sender, or None for a turn not stored.

        check_tool_call blocks a call whose turn is not found, so an
        unlisted sender's calls never run. Entries over an hour old leave
        only at the next add_turn or add_call.

        Args:
            turn_id: The Hermes turn ID to look up.

        Returns:
            The stored sender, or None when the turn is not stored.
        """
        with self._lock:
            found = self._turns.get(turn_id)
        return None if found is None else found[1]

    def add_call(self, record: CallRecord) -> None:
        """Stores the call, replacing one with the same key.

        The key is the session, the command and the arguments. Hermes runs
        no call after a No or a timeout, and that call's record would
        otherwise refuse the next identical call for an hour.

        Args:
            record: The call to store.
        """
        key = (record.session_id, record.command, record.args_digest)
        with self._lock:
            now = self._clock()
            self._drop_old(now)
            self._calls[key] = (now, record)

    def record_choice(
        self, session_id: str, tool_call_id: str, choice: str
    ) -> None:
        """Sets the choice on the session's call with that ID, if stored.

        record_human_choice calls it with the answer. It changes nothing when
        no stored call matches.

        Args:
            session_id: The Hermes session that made the call.
            tool_call_id: The ID of the call to update.
            choice: The outcome to store, "approved" or "denied".
        """
        with self._lock:
            for key, (stored_at, record) in self._calls.items():
                if (
                    record.session_id == session_id
                    and record.tool_call_id == tool_call_id
                ):
                    chosen = replace(record, choice=choice)
                    self._calls[key] = (stored_at, chosen)
                    return

    def take_call(
        self, session_id: str, command: str, args_digest: str
    ) -> CallRecord | None:
        """Removes and returns the matching call, so it runs only once.

        plugin.py calls it when Hermes runs a tool body.

        Args:
            session_id: The Hermes session that made the call.
            command: The name of the tool that was called.
            args_digest: The digest from digest_call_args.

        Returns:
            The removed CallRecord, or None when no call matches.
        """
        with self._lock:
            found = self._calls.pop((session_id, command, args_digest), None)
        return None if found is None else found[1]

    def add_reply_line(self, session_id: str, line: str) -> None:
        """Queues a line for the end of the session's reply to this turn.

        deliver_files queues one line per returned file.

        Args:
            session_id: The Hermes session whose reply gets the line.
            line: The line, such as ``MEDIA:<path>`` or a too-big line.
        """
        with self._lock:
            self._reply_lines.setdefault(session_id, []).append(line)

    def take_reply_lines(self, session_id: str) -> list[str]:
        """Removes and returns the session's queued lines, oldest first.

        deliver_turn_files takes them for the reply, and remember_sender
        drops them at a turn's start.

        Args:
            session_id: The Hermes session whose lines to take.

        Returns:
            The queued lines, or an empty list when none are queued.
        """
        with self._lock:
            return self._reply_lines.pop(session_id, [])

    def start_turn_call(self, turn_id: str) -> int:
        """Advances the turn's call sequence and clears its last read.

        check_tool_call calls this for each non-repeat app call so a
        slower earlier read that finishes out of order cannot record
        itself after a later call has started. Clearing the last read here
        lets the same read run again after any other call, even a denied
        one whose body never runs.

        Args:
            turn_id: The Hermes turn ID that the call belongs to.

        Returns:
            The new sequence number for this call within the turn.
        """
        with self._lock:
            now = self._clock()
            self._drop_old(now)
            previous = self._turn_seq.get(turn_id)
            seq = 1 if previous is None else previous[1] + 1
            self._turn_seq[turn_id] = (now, seq)
            self._last_read.pop(turn_id, None)
            return seq

    def record_last_read(
        self, turn_id: str, command: str, args_digest: str, turn_seq: int
    ) -> None:
        """Stores the turn's last successful read when no newer call started.

        plugin.py calls it only after a read-only command succeeds, so a
        failed or denied call never blocks a retry. Comparing turn_seq
        skips recording when a later call in the same turn already began.

        Args:
            turn_id: The Hermes turn ID to key the entry under.
            command: The name of the read-only command that succeeded.
            args_digest: The digest from digest_call_args.
            turn_seq: The sequence number from start_turn_call for this call.
        """
        with self._lock:
            current = self._turn_seq.get(turn_id)
            if current is None:
                return
            if current[1] != turn_seq:
                return
            now = self._clock()
            self._drop_old(now)
            self._last_read[turn_id] = (now, (command, args_digest))

    def is_last_read(
        self, turn_id: str, command: str, args_digest: str
    ) -> bool:
        """Tells whether command and args_digest match the turn's last read.

        Args:
            turn_id: The Hermes turn ID to check.
            command: The command name being checked.
            args_digest: The digest from digest_call_args.

        Returns:
            True when the turn's last recorded read-only call had the same
            command and argument digest.
        """
        with self._lock:
            found = self._last_read.get(turn_id)
        if found is None:
            return False
        return found[1] == (command, args_digest)

    def _drop_old(self, now: float) -> None:
        """Drops entries stored over _RECORD_SECONDS ago.

        Writes to the store call it first, so old turns, calls, last reads
        and turn sequences leave as new ones arrive.

        Args:
            now: The current clock reading, in the same units as the
                stored times.
        """
        cutoff = now - _RECORD_SECONDS
        self._turns = {
            turn_id: entry
            for turn_id, entry in self._turns.items()
            if entry[0] >= cutoff
        }
        self._calls = {
            key: entry
            for key, entry in self._calls.items()
            if entry[0] >= cutoff
        }
        self._last_read = {
            turn_id: entry
            for turn_id, entry in self._last_read.items()
            if entry[0] >= cutoff
        }
        self._turn_seq = {
            turn_id: entry
            for turn_id, entry in self._turn_seq.items()
            if entry[0] >= cutoff
        }


@dataclass(frozen=True)
class ServedApp:
    """The one app the plugin serves, as the hooks and tool bodies see it.

    ``titles`` maps each command to its title, ``marked`` holds the
    commands that run only after an approval message, and ``read_only``
    holds the commands whose annotations mark them read-only.
    ``output_dirs`` are the tools' output folders, as mounted in the
    gateway.
    """

    app_name: str
    instructions: str
    people_path: Path
    titles: Mapping[str, str]
    marked: frozenset[str]
    skill_names: tuple[str, ...]
    turns: TurnStore
    output_dirs: tuple[Path, ...] = ()
    read_only: frozenset[str] = frozenset()


def remember_sender(
    served: ServedApp,
    *,
    turn_id: str,
    sender_id: str,
    platform: str,
    session_id: str,
    **_: object,
) -> dict | None:
    """Stores the turn's person and returns the app's instructions.

    An unlisted sender gets None and no stored turn, so check_tool_call
    blocks the turn's calls. Hermes ignores a block from this hook. The
    session's queued reply lines are dropped first, so a turn never
    sends a file from an earlier turn.

    Args:
        served: The app's settings and turn store.
        turn_id: The Hermes turn ID to store the sender under.
        sender_id: The sender's ID on the chat app.
        platform: The chat app's name, such as "discord".
        session_id: The Hermes session ID of the conversation.

    Returns:
        A dict whose context key holds the app's instructions, or None
        for an unlisted sender.
    """
    served.turns.take_reply_lines(session_id)
    person = find_person(served.people_path, platform, sender_id)
    if person is None:
        return None
    served.turns.add_turn(turn_id, TurnInfo(person.name, platform, session_id))
    context = served.instructions
    if served.skill_names:
        names = ", ".join(_SKILL_PREFIX + name for name in served.skill_names)
        context += f"\n\nSkills to read with skill_view: {names}."
    return {"context": context}


def check_tool_call(
    served: ServedApp,
    *,
    tool_name: str,
    args: Mapping[str, object],
    session_id: str,
    tool_call_id: str,
    turn_id: str,
    **_: object,
) -> dict | None:
    """Blocks outside tools or repeat reads, or asks for an approval message.

    The call's record is stored last, after every check that can fail,
    so a body runs only a call this hook let through. Consecutive repeat
    calls to a read-only command with identical arguments in one turn are
    blocked before any approval prompt or tool body runs.

    Args:
        served: The app's settings and turn store.
        tool_name: The name of the tool that Hermes is about to call.
        args: The call's arguments, as Hermes gives them.
        session_id: The Hermes session that made the call.
        tool_call_id: The ID of this call, used in its approval rule key.
        turn_id: The Hermes turn that made the call.

    Returns:
        None to let the call run, or a dict that blocks it with a message
        or asks for an approval.
    """
    if tool_name in _SKILL_TOOLS:
        return None
    if tool_name == "skill_manage":
        return {"action": "block", "message": _SKILL_EDIT}
    if tool_name not in served.titles:
        return {"action": "block", "message": _OUTSIDE_APP}
    turn = served.turns.find_turn(turn_id)
    if turn is None:
        return {"action": "block", "message": _NOT_LISTED}
    coerced = _coerce_like_hermes(tool_name, args)
    args_digest = digest_call_args(coerced)
    is_read_only = tool_name in served.read_only
    is_repeat = served.turns.is_last_read(turn_id, tool_name, args_digest)
    if is_read_only and is_repeat:
        title = served.titles[tool_name]
        return {
            "action": "block",
            "message": (
                f'"{title}" already ran with these arguments in this turn;'
                " reuse the earlier result instead of calling it again."
            ),
        }
    turn_seq = served.turns.start_turn_call(turn_id)
    record = CallRecord(
        tool_call_id=tool_call_id,
        session_id=session_id,
        turn_id=turn_id,
        turn_seq=turn_seq,
        command=tool_name,
        args_digest=args_digest,
        turn=turn,
    )
    served.turns.add_call(record)
    if tool_name not in served.marked:
        return None
    return {
        "action": "approve",
        "message": format_approval_prompt(served.titles[tool_name], coerced),
        "rule_key": _RULE_PREFIX + tool_call_id,
    }


def record_human_choice(
    served: ServedApp,
    *,
    pattern_key: str,
    choice: str,
    session_id: str,
    **_: object,
) -> None:
    """Stores the answer to an approval message for one of the app's calls.

    A timeout or a failed send stores nothing, so the call is refused.

    Args:
        served: The app's settings and turn store.
        pattern_key: The rule key that Hermes stored for the approval. It
            holds the call's tool_call_id after the neurokit prefix.
        choice: The answer the person gave, such as "once" or "deny".
        session_id: The Hermes session that asked for the approval.
    """
    if not pattern_key.startswith(_PATTERN_PREFIX):
        return
    if choice in _APPROVED_CHOICES:
        outcome = "approved"
    elif choice == "deny":
        outcome = "denied"
    else:
        return
    tool_call_id = pattern_key.removeprefix(_PATTERN_PREFIX)
    served.turns.record_choice(session_id, tool_call_id, outcome)


def deliver_turn_files(
    served: ServedApp,
    *,
    response_text: str,
    session_id: str,
    **_: object,
) -> str | None:
    """Adds this turn's file lines, removing the model's MEDIA tags and paths.

    Hermes calls it once on each turn's final text and sends each file a
    ``MEDIA:`` line names. Every ``MEDIA:`` tag and output folder path in
    the model's text is removed first, so only lines that this session's
    tool bodies queued can send a file.

    Args:
        served: The app's output folders and turn store.
        response_text: The model's final text for the turn.
        session_id: The Hermes session of the turn.

    Returns:
        The new text, or None when the text needs no change.
    """
    text = _MEDIA_TAG.sub("", response_text)
    for folder in served.output_dirs:
        # The profile lets Hermes send from the resolved folder, which a
        # path through a symlink reaches too.
        for spelling in {str(folder), str(folder.resolve())}:
            text = re.sub(re.escape(spelling) + r"\S*", "", text)
    lines = served.turns.take_reply_lines(session_id)
    if text == response_text and not lines:
        return None
    parts = [text.strip(), *lines]
    return "\n".join(part for part in parts if part) or _LINK_REMOVED


def digest_call_args(args: Mapping[str, object]) -> str:
    """Returns a sha256 hex digest that is the same for equal arguments.

    Hermes coerces arguments after the hook, such as "1" to 1 or 5 to [5],
    so ``{"number": "1"}`` and ``{"number": 1}`` give the same digest.

    Args:
        args: The call's arguments, as Hermes gives them to the hook.

    Returns:
        A 64-character hex SHA-256 digest of the loosened arguments.
    """
    loose = {key: _loosen_value(value) for key, value in args.items()}
    text = json.dumps(loose, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _coerce_like_hermes(
    tool_name: str, args: Mapping[str, object]
) -> Mapping[str, object]:
    """Returns args as Hermes passes them to the body, such as "1.0" as 1.

    Outside Hermes, as in most tests, returns args as they are, and
    ``digest_call_args`` evens out only "1" against 1 and one-item lists.

    Args:
        tool_name: The name of the tool that is called.
        args: The arguments that the hook received.

    Returns:
        The arguments as Hermes coerces them, or args unchanged outside
        Hermes.
    """
    try:
        from model_tools import coerce_tool_args
    except ImportError:
        return args
    # coerce_tool_args changes the dict it gets.
    return coerce_tool_args(tool_name, dict(args))


def _loosen_value(value: object) -> str:
    """Returns value as text, taking a one-item list as its item.

    digest_call_args calls it once for each argument.

    Args:
        value: One value from the call's arguments.

    Returns:
        The string itself, or the JSON text of any other value.
    """
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
