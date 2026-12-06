"""The broker's JSON log lines on stderr, in the Go binary's key order.

Each line is one object: time, level, msg, then the bound attributes,
then the entry's own. Entries: serve_start, serve_stop,
serve_stop_cut_short, request, audit, runner_panic, handler_output,
handler_pipe_held, handler_output_dropped, handler_start_failed.

Start with JsonLog, which writes every line.
"""

import json
import threading
from datetime import datetime
from enum import StrEnum
from typing import TextIO


class Level(StrEnum):
    """The level names slog writes.

    Callers pass these to write_entry, so the level field holds only these
    names.
    """

    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class JsonLog:
    """Writes one JSON object per line to a stream.

    cli/serve.py creates one on stderr, and the request handlers write
    entries through it.
    """

    def __init__(
        self,
        stream: TextIO,
        bound: dict[str, object] | None = None,
        lock: "threading.Lock | None" = None,
    ) -> None:
        """Writes to stream, usually stderr, adding bound to every line.

        A log made by bind shares lock with this one, so entries from
        two bound logs never mix lines.

        Args:
            stream: The text stream to write to, usually stderr.
            bound: The attributes added after msg on every line. None adds
                none.
            lock: The lock that guards writes. None makes a new lock.
        """
        self._stream = stream
        self._bound = dict(bound) if bound else {}
        self._lock = lock or threading.Lock()

    def bind(self, **attrs: object) -> "JsonLog":
        """Returns a log that adds attrs to every line, as slog's With does.

        The attrs come after msg and before the entry's own attributes.

        Args:
            **attrs: The attributes to add to each line of the new log.

        Returns:
            A new JsonLog that shares this log's stream and lock.
        """
        return JsonLog(self._stream, {**self._bound, **attrs}, self._lock)

    def write_entry(self, level: Level, msg: str, **attrs: object) -> None:
        """Writes one line under a lock, so two threads never mix lines.

        The entry's own attributes follow the bound ones; an attribute with
        a bound name replaces that value in place.

        Args:
            level: The level written in the line's level field.
            msg: The message written in the line's msg field.
            **attrs: The entry's own attributes, after the bound ones.
        """
        entry = {"time": _format_now_text(), "level": str(level), "msg": msg}
        entry.update(self._bound)
        entry.update(attrs)
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        # slog escapes no HTML, but it does escape the two line separators
        # that are valid JSON but not valid JavaScript.
        line = line.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        with self._lock:
            self._stream.write(line + "\n")
            self._stream.flush()


def _format_now_text() -> str:
    """Returns the local time as slog's RFC3339Nano, to the microsecond.

    write_entry calls it for each line, so each entry has the time it was
    written.

    Returns:
        The time with its offset, written as Z for a zero offset.
    """
    now = datetime.now().astimezone()
    offset = now.strftime("%z")
    offset = f"{offset[:-2]}:{offset[-2:]}"
    if offset == "+00:00":
        offset = "Z"  # Go writes a zero offset as Z
    fraction = f".{now.microsecond:06d}".rstrip("0")
    if fraction == ".":
        fraction = ""
    return f"{now.strftime('%Y-%m-%dT%H:%M:%S')}{fraction}{offset}"


def log_request(
    log: JsonLog,
    *,
    request_id: str,
    command: str,
    path: str,
    code: str,
    write: str,
    duration_ms: int,
    error: str,
) -> None:
    """Writes the request entry, writing an empty value as "".

    routes.py calls it after each command request, with the reply's fields.

    Args:
        log: The log to write to.
        request_id: The ID of the request.
        command: The name of the command that ran.
        path: The path of the request.
        code: The reply's code, or "" when there is none.
        write: The reply's write value as text, or "" when there is none.
        duration_ms: How long the request took, in whole milliseconds.
        error: The reply's detail text.
    """
    log.write_entry(
        Level.INFO,
        "request",
        request_id=request_id,
        command=command,
        path=path,
        code=code,
        write=write,
        duration_ms=duration_ms,
        error=error,
    )


def log_audit(
    log: JsonLog,
    *,
    request_id: str,
    command: str,
    approval: str,
    code: str,
    write: str,
) -> None:
    """Writes the audit entry for one mutating command.

    routes.py calls it after a command runs, with the command's reply.

    Args:
        log: The log to write to.
        request_id: The ID of the request.
        command: The name of the command that ran.
        approval: The body's approval label, or empty.
        code: The reply's code, or "" when there is none.
        write: The reply's write value as text, or "" when there is none.
    """
    log.write_entry(
        Level.INFO,
        "audit",
        request_id=request_id,
        command=command,
        approval=approval,
        code=code,
        write=write,
    )
