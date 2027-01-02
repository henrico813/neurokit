"""The reply for one handler run, and the refusal before a run.

Read ``build_reply_from_handler_run`` first. ``neurokit mcp`` builds a
Job for each call, runs the handler itself, and gets the reply here.
This module never imports the handler runner or any tool code.
"""

import os
from dataclasses import dataclass, replace
from typing import Optional

from neurokit.server.manifest_checks import (
    Command,
)
from neurokit.server.wire import (
    Reply,
    WriteState,
    decode_reply,
    mark_unclear_change_as_unknown,
    quote_like_go,
)

# Shared codes a handler may send. The rest, such as spec-mismatch,
# report what only the server can know.
_HANDLER_SHARED_CODES = (
    "invalid-request",
    "forbidden",
    "not-found",
    "unexpected",
    "provider-unavailable",
    "provider-rejected",
    "change-unknown",
    "verification-failed",
)


@dataclass(frozen=True)
class Job:
    """One handler run, with the input and limits the runner needs.

    ``neurokit mcp`` builds one Job for each call that passes its checks.
    """

    command: str
    request_id: str
    mutating: bool
    stdin: bytes
    max_response_bytes: int
    deadline: float  # time.monotonic() value


@dataclass(frozen=True)
class RunResult:
    """What one handler run left: its exit code and its answer bytes.

    Exit code -1 means the handler never started or a signal ended it.
    """

    exit_code: int
    answer: bytes


@dataclass(frozen=True)
class CallerReply:
    """The reply before it is written, with a detail kept for the log only.

    The caller gets the message, never the detail.
    """

    result: bytes | None = None
    code: str | None = None
    message: str = ""
    write: WriteState | None = None
    detail: str = ""


def generate_request_id() -> str:
    """Returns ``req-`` and 16 random hex digits.

    The ID goes in each reply and audit line for one request.

    Returns:
        A new request ID, such as req-0123456789abcdef.
    """
    return "req-" + os.urandom(8).hex()


def refuse_before_run(
    command: Command, code: str, message: str
) -> CallerReply:
    """Returns a refusal; a mutating command's says write not-sent.

    No handler has run when a request is refused, so the change
    certainly did not start.

    Args:
        command: The refused command. A mutation gets write not-sent.
        code: The error code that the caller gets.
        message: The message that the caller gets.

    Returns:
        The refusal, with write not-sent for a mutation.
    """
    return CallerReply(
        code=code,
        message=message,
        write=WriteState.NOT_SENT if command.mutating else None,
    )


def build_reply_from_handler_run(
    command: Command, run: RunResult, timed_out: bool
) -> CallerReply:
    """Returns the reply for a handler's exit code and answer.

    The answer is decoded first, then _choose_reply_for_handler_run turns
    the pair into a reply, and a mutation whose code and write do not
    agree becomes change-unknown through mark_unclear_change_as_unknown.

    Args:
        command: The command's entry in the manifest.
        run: What the handler run left: its exit code and answer bytes.
        timed_out: True when the deadline had passed when the run ended.

    Returns:
        The reply to send for this run.
    """
    answer = None
    decode_error: Optional[Exception] = None
    try:
        answer = decode_reply(run.answer, command.max_response_bytes)
    except Exception as exc:
        decode_error = exc
    reply = _choose_reply_for_handler_run(
        command, run, answer, decode_error, timed_out
    )
    if not command.mutating:
        return replace(reply, write=None)
    return _replace_unclear_change(reply)


def _choose_reply_for_handler_run(
    command: Command,
    run: RunResult,
    answer: Optional[Reply],
    decode_error: Optional[Exception],
    timed_out: bool,
) -> CallerReply:
    """Returns the reply a handler's exit code and answer stand for.

    Only exit 0 with a result and no error, or exit 1 with an error and
    no result, is a real answer; anything else is a crash or a timeout.
    An undeclared code becomes unexpected. A crash or an answer that
    breaks the rules gets the detail
    ``handler exited <n>; reading its answer: <error>``, where <error>
    is the decoder's text, or ``<nil>`` when the answer decoded.

    Args:
        command: The command's entry in the manifest, with its error codes.
        run: What the handler run left.
        answer: The decoded answer, or None when decoding failed.
        decode_error: The decoding error, or None when the answer decoded.
        timed_out: True when the deadline had passed when the run ended.

    Returns:
        The reply that the exit code and answer stand for.
    """
    if (
        decode_error is None
        and run.exit_code == 0
        and answer is not None
        and answer.result is not None
        and answer.error is None
    ):
        return CallerReply(result=answer.result, write=answer.write)
    if (
        decode_error is None
        and run.exit_code == 1
        and answer is not None
        and answer.error is not None
        and answer.result is None
    ):
        reply = CallerReply(
            code=answer.error.code,
            message=answer.error.message,
            write=answer.write,
        )
        if not is_allowed_handler_code(command, reply.code or ""):
            return replace(
                reply,
                code="unexpected",
                message="the handler failed; the broker log has details",
                detail=f"handler sent undeclared code "
                f"{quote_like_go(answer.error.code)}",
            )
        return reply
    if timed_out:
        return CallerReply(
            code="deadline-exceeded", message="the command ran out of time"
        )
    err_text = str(decode_error) if decode_error is not None else "<nil>"
    return CallerReply(
        code="unexpected",
        message="the handler failed; the broker log has details",
        detail=f"handler exited {run.exit_code}; reading its answer: {err_text}",
    )


def _replace_unclear_change(reply: CallerReply) -> CallerReply:
    """Returns the change-unknown reply when a mutation's pair is unclear.

    A mutation never answers plain success or not-sent when its outcome
    is unclear. When the pairing changes the code or the write, the
    whole reply is replaced: the result is dropped, the write comes from
    mark_unclear_change_as_unknown, and the message and detail become
    these, the detail trimmed of spaces at both ends::

        message: the change may or may not have reached the provider; read its state before trying again
        detail: was code "<c>" with write "<w>". <old detail>

    Args:
        reply: The reply from the handler run, before this check.

    Returns:
        The reply unchanged, or the change-unknown reply that replaces it.
    """
    code, write = mark_unclear_change_as_unknown(reply.code, reply.write)
    if code == reply.code and write == reply.write:
        return reply
    was = quote_like_go(reply.code or "")
    with_write = quote_like_go(str(reply.write) if reply.write else "")
    return CallerReply(
        code=code,
        message="the change may or may not have reached the provider; "
        "read its state before trying again",
        write=write,
        detail=f"was code {was} with write {with_write}. {reply.detail}".strip(),
    )


def is_allowed_handler_code(command: Command, code: str) -> bool:
    """Tells whether a command may send this Fail code.

    Both ``neurokit mcp`` and the in-app server use this check, allowing
    a shared code the command can know or one its manifest declares.

    Args:
        command: The command's entry in the manifest, with its declared codes.
        code: The error code that the command sent.

    Returns:
        True when the code is shared or declared, else False.
    """
    return code in _HANDLER_SHARED_CODES or code in command.errors
