"""What a command returns or raises, and how one request is answered."""

import json
import os
import sys
from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass
from pathlib import Path

UNKNOWN, NOT_SENT, SENT, VERIFIED = "unknown", "not-sent", "sent", "verified"
# The shared codes, sent by neurokit or by any tool. A failure with any
# other code came from the command's own errors list.
SHARED_CODES = frozenset(
    {
        "invalid-request",
        "forbidden",
        "not-found",
        "method-not-allowed",
        "request-too-large",
        "unexpected",
        "provider-unavailable",
        "provider-rejected",
        "change-unknown",
        "verification-failed",
        "spec-mismatch",
        "not-ready",
        "deadline-exceeded",
        "broker-unavailable",
    }
)


@dataclass(frozen=True)
class Done:
    """A mutating command's result, with how far its change got.

    ``write`` has no default, so a forgotten one is a crash, which the
    caller gets as change-unknown. A success with ``write=SENT`` reaches the
    caller as change-unknown too.

    Example::

        return Done({"id": "w1"}, write=VERIFIED)
    """

    result: object
    _: KW_ONLY
    write: str


@dataclass(frozen=True)
class Files:
    """A ``returns_files`` command's result and the files it wrote.

    Each path must name a file directly in ``call.output_dir``, or
    ``neurokit mcp`` refuses the whole answer as unexpected. The caller
    gets each file's size and sha256 beside the result.

    Example::

        page = call.output_dir / "page.txt"
        page.write_text(text)
        return Files({"pages": 1}, paths=[page])
    """

    result: object
    _: KW_ONLY
    paths: Sequence[Path]


class Fail(Exception):  # noqa: N818
    """A known failure, which the caller gets as a code and a message.

    On the caller's side, ``request_id`` finds the request in the broker's
    log.
    """

    def __init__(self, code: str, message: str, *, write: str | None = None):
        """Stores the code, message and write state of one failure.

        answer_request reads these attributes when it writes the answer.

        Args:
            code: A shared code such as ``invalid-request``, or one the
                command lists in ``errors``.
            message: Plain words for the caller; never a secret.
            write: For a mutation, ``NOT_SENT`` or ``SENT``. Without it, or
                with ``VERIFIED``, the broker reports change-unknown.
        """
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.write = write
        self.request_id: str | None = None


def answer_request(broker, call=None):
    """Runs the command named by NEUROKIT_COMMAND and writes its answer.

    The arguments arrive as JSON on stdin, and the answer goes to file 3,
    the answer pipe. The process exits 0 after a result and 1 after a Fail.
    Any other exception exits 1 with nothing written, so the broker reports
    a crash and the traceback stays in its log. A Files result adds a
    ``files`` key that lists its paths.

    Args:
        broker: The Broker whose commands hold the named command.
        call: The Call for a command that takes one, or None when the
            caller gives none, as serve does.
    """
    # Imported here, since manifest needs pydantic and health, which
    # imports this module, uses only the standard library.
    from neurokit.manifest import find_call_parameter

    function = broker.commands[os.environ["NEUROKIT_COMMAND"]].function
    status = 0
    try:
        args = json.load(sys.stdin)
        call_parameter = find_call_parameter(function)
        if call is not None and call_parameter is not None:
            args[call_parameter] = call
        value = function(**args)
        if isinstance(value, Done):
            body = {"result": value.result, "write": value.write}
        elif isinstance(value, Files):
            paths = [str(path) for path in value.paths]
            body = {"result": value.result, "files": paths}
        else:
            body = {"result": value}
    except Fail as failure:
        status = 1
        body = {"error": {"code": failure.code, "message": failure.message}}
        if failure.write is not None:
            body["write"] = failure.write
    # Built before the pipe opens, so a result that is not JSON writes
    # nothing, not half an answer.
    text = json.dumps(body)
    with os.fdopen(3, "w") as answer:
        answer.write(text)
    sys.exit(status)
