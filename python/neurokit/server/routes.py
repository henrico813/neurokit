"""The broker's HTTP routes: one reply for every request.

Read ``BrokerRoutes.answer_request`` first, then
``check_and_run_command``. ``cli/serve.py`` builds one BrokerRoutes per
manifest and serves it. Routes never import the handler runner or any
tool code; they get a Runner.
"""

import email.message
import os
import socket
import select
import threading
import time
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import BinaryIO, Optional, Protocol
from urllib.parse import unquote

from neurokit.server.audit import JsonLog, Level, log_audit, log_request
from neurokit.server.limits import (
    HandlerSlots,
    SlotWait,
    count_slots_needed,
    read_capped_body,
    read_content_length,
)
from neurokit.server.manifest_checks import (
    Command,
    Manifest,
    decode_and_validate_args,
)
from neurokit.server.wire import (
    COMMAND_ROUTE_PREFIX,
    LIVEZ_ROUTE,
    MANIFEST_ROUTE,
    READYZ_ROUTE,
    SPEC_HEADER,
    ErrorDetail,
    Reply,
    WriteState,
    decode_reply,
    encode_json_like_go,
    encode_reply,
    get_http_status,
    mark_unclear_change_as_unknown,
    quote_like_go,
)

# Shared codes a handler may send. The rest, such as spec-mismatch,
# report what only the broker or the client can know.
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
class BrokerOptions:
    """What the broker takes besides the manifest. Spec 1 has none.

    BrokerRoutes accepts it as an optional argument and does not read it.
    """


@dataclass(frozen=True)
class Job:
    """One handler run, with the input and limits the runner needs.

    BrokerRoutes builds one Job for each request that passes its checks.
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

    run_and_recover_panic returns this with exit code -1 when the runner
    crashes.
    """

    exit_code: int
    answer: bytes


class Runner(Protocol):
    """Runs one job; _HandlerRunner in ``cli/serve.py`` is the real one.

    BrokerRoutes needs only run_job, so any object with that method works.
    """

    def run_job(self, job: Job) -> RunResult:
        """Runs the handler and returns after its group is killed.

        An exception from this method counts as a crash. See
        BrokerRoutes.run_and_recover_panic.

        Args:
            job: The command, request ID, stdin and limits for the run.

        Returns:
            The exit code and answer bytes that the handler left.
        """


@dataclass(frozen=True)
class CallerReply:
    """The reply before it is written, with a detail kept for the log only.

    _encode_caller_reply writes the message to the caller, never the detail.
    """

    result: bytes | None = None
    code: str | None = None
    message: str = ""
    write: WriteState | None = None
    detail: str = ""


@dataclass(frozen=True)
class CheckedRequest:
    """A request that passed every check, ready to wait for its slots.

    check_or_refuse_command_request returns it only when every check passed.
    """

    stdin: bytes
    approval_label: str


@dataclass
class IncomingRequest:
    """One HTTP request as the routes see it.

    ``close_connection`` starts False; the routes set it when a body was
    not read in full, and the handler closes the connection after the
    reply so the rest is never read as the next request.
    """

    method: str
    path: str  # percent-decoded, as Go's r.URL.Path; "%22" arrives as '"'
    query: str
    headers: Mapping[str, str]
    body: BinaryIO
    is_client_gone: Callable[[], bool]
    close_connection: bool = False


class BrokerRoutes:
    """Checks each request against the manifest and runs its handler once.

    One instance serves one manifest. The HTTP handler calls answer_request
    for each request.
    """

    def __init__(
        self,
        manifest: Manifest,
        raw_manifest: bytes,
        runner: Runner,
        check_ready: Callable[[], Optional[str]],
        log: JsonLog,
        stop: threading.Event,
        options: Optional[BrokerOptions] = None,
    ) -> None:
        """Keeps the parts and makes max_handlers slots.

        Setting stop cancels each request still waiting for its slots.
        Spec 1 defines no options, so options is accepted and unused.

        Args:
            manifest: The manifest, which sets the commands and max_handlers.
            raw_manifest: The manifest bytes, served as they are.
            runner: Runs each command's handler job.
            check_ready: Returns None when the broker is ready, else the
                reason it is not.
            log: Receives the request, audit and crash log lines.
            stop: Set it to cancel requests that wait for slots.
            options: Broker options, unused in spec 1. None is allowed.
        """
        self.manifest = manifest
        self.raw_manifest = raw_manifest
        self.runner = runner
        self.check_ready = check_ready
        self.log = log
        self.stop = stop
        self.slots = HandlerSlots(manifest.max_handlers)

    def answer_request(self, request: IncomingRequest) -> tuple[int, bytes]:
        """Returns the HTTP status and body for one request, and logs it.

        A known command runs. Any other path under /commands/, or a path
        no route serves, is not-found. A non-GET to /livez, /readyz or
        /manifest is method-not-allowed. A successful GET is
        not logged, since health checks arrive every few seconds.

        Args:
            request: One HTTP request, as the handler parsed it.

        Returns:
            The HTTP status and the body bytes to send.
        """
        start = time.monotonic()
        request_id = generate_request_id()
        is_command = request.path.startswith(COMMAND_ROUTE_PREFIX)
        name = request.path[len(COMMAND_ROUTE_PREFIX) :] if is_command else ""
        command = self.manifest.commands.get(name) if is_command else None
        if command is None and _is_body_declared(request.headers):
            # This path never reads a body, so a leftover body must not
            # be read as the next request.
            request.close_connection = True
        if command is not None:
            reply = self.check_and_run_command(
                request, request_id, name, command
            )
        elif is_command or request.path not in (
            LIVEZ_ROUTE,
            READYZ_ROUTE,
            MANIFEST_ROUTE,
        ):
            reply = CallerReply(
                code="not-found",
                message=f"no route {quote_like_go(request.path)}",
            )
        elif request.method != "GET":
            reply = CallerReply(
                code="method-not-allowed",
                message=f"{request.path} takes GET",
            )
        elif request.path == MANIFEST_ROUTE:
            return 200, self.raw_manifest
        elif request.path == READYZ_ROUTE:
            reason = self.check_ready()
            if reason is None:
                reply = CallerReply(result=b'"ok"')
            else:
                reply = CallerReply(
                    code="not-ready",
                    message="the broker is not ready; its log has details",
                    detail=reason,
                )
        else:
            reply = CallerReply(result=b'"ok"')
        status, body = self._encode_caller_reply(request_id, reply)
        if is_command or reply.code:
            log_request(
                self.log,
                request_id=request_id,
                command=name,
                path=request.path,
                code=reply.code or "",
                write=str(reply.write) if reply.write else "",
                duration_ms=int((time.monotonic() - start) * 1000),
                error=reply.detail,
            )
        return status, body

    def check_and_run_command(
        self,
        request: IncomingRequest,
        request_id: str,
        name: str,
        command: Command,
    ) -> CallerReply:
        """Checks the request, takes its slots, runs the handler, audits.

        Waiting for slots counts against the deadline. A client that
        hangs up while waiting cancels the request before anything runs.
        A client that hangs up later does not stop a started handler;
        the command's deadline and a serve stop still end it.

        Args:
            request: The HTTP request to check, whose body is read.
            request_id: The ID that the reply and audit line carry.
            name: The command's name, as the route gives it.
            command: The command's entry in the manifest.

        Returns:
            The reply to send, from the handler run or a refusal.
        """
        checked = self.check_or_refuse_command_request(request, command)
        if isinstance(checked, CallerReply):
            return checked
        needed = count_slots_needed(command.lock, self.manifest.max_handlers)
        deadline = time.monotonic() + command.deadline_ms / 1000.0
        wait = self.slots.acquire_slots(
            needed,
            deadline,
            self.stop.is_set,
            request.is_client_gone,
        )
        if wait is SlotWait.DEADLINE_PASSED:
            return refuse_before_run(
                command,
                "deadline-exceeded",
                "the deadline passed before the command could start",
            )
        if wait is SlotWait.CANCELLED:
            return refuse_before_run(
                command,
                "not-ready",
                "the command did not start: its client hung up or the broker "
                "is stopping",
            )
        try:
            run = self.run_and_recover_panic(
                Job(
                    command=name,
                    request_id=request_id,
                    mutating=command.mutating,
                    stdin=checked.stdin,
                    max_response_bytes=command.max_response_bytes,
                    deadline=deadline,
                )
            )
            reply = build_reply_from_handler_run(
                command,
                run,
                # A stop alone is not a timeout, as in Go, whose run
                # context drops the stop.
                time.monotonic() >= deadline,
            )
            if command.mutating:
                log_audit(
                    self.log,
                    request_id=request_id,
                    command=name,
                    approval=checked.approval_label,
                    code=reply.code or "",
                    write=str(reply.write) if reply.write else "",
                )
            return reply
        finally:
            self.slots.release_slots(needed)

    def run_and_recover_panic(self, job: Job) -> RunResult:
        """Runs one job; an exception counts as a crash, not a lost reply.

        A crash in the runner still replies, so a mutation's caller
        learns the change may have happened, and the audit entry is
        still written.

        Args:
            job: The handler job to run.

        Returns:
            The runner's result, or exit code -1 with no answer on a crash.
        """
        try:
            return self.runner.run_job(job)
        except Exception as exc:
            self.log.write_entry(
                Level.ERROR,
                "runner_panic",
                request_id=job.request_id,
                panic=str(exc),
                stack=traceback.format_exc(),
            )
            return RunResult(exit_code=-1, answer=b"")

    def check_or_refuse_command_request(
        self, request: IncomingRequest, command: Command
    ) -> CheckedRequest | CallerReply:
        """Returns what the handler run needs, or a refusal.

        Checks run in this order: POST, no query string, the spec
        header, the body size, the args. Every refusal comes before a
        slot is taken, through refuse_before_run, so a mutation's says
        write not-sent.

        Args:
            request: The HTTP request to check.
            command: The command's entry in the manifest.

        Returns:
            The checked stdin and approval label, or the refusal to send.
        """
        if request.method != "POST":
            request.close_connection = _is_body_declared(request.headers)
            return refuse_before_run(
                command, "method-not-allowed", "commands take POST"
            )
        if request.query:
            request.close_connection = _is_body_declared(request.headers)
            return refuse_before_run(
                command, "invalid-request", "commands take no query string"
            )
        spec = request.headers.get(SPEC_HEADER, "")
        if spec != str(self.manifest.spec):
            request.close_connection = _is_body_declared(request.headers)
            return refuse_before_run(
                command,
                "spec-mismatch",
                f"client spec {quote_like_go(spec)} does not match broker "
                f"spec {self.manifest.spec}",
            )
        try:
            body = read_capped_body(
                request.body, request.headers, command.max_body_bytes
            )
        except (OSError, ValueError):
            request.close_connection = True
            return refuse_before_run(
                command, "invalid-request", "could not read the body"
            )
        if len(body) > command.max_body_bytes:
            # The rest of the body is still in the socket, so the
            # connection must not carry a second request.
            request.close_connection = True
            return refuse_before_run(
                command,
                "request-too-large",
                f"body is larger than {command.max_body_bytes} bytes",
            )
        try:
            args, approval_label = decode_and_validate_args(command, body)
        except ValueError as exc:
            return refuse_before_run(command, "invalid-request", str(exc))
        try:
            stdin = encode_json_like_go(args, sort_keys=True)
        except ValueError:
            return refuse_before_run(
                command, "unexpected", "could not encode the arguments"
            )
        return CheckedRequest(stdin=stdin, approval_label=approval_label)

    def _encode_caller_reply(
        self, request_id: str, reply: CallerReply
    ) -> tuple[int, bytes]:
        """Turns a CallerReply into the status and body Go would send.

        A reply with a code gets that code's HTTP status and an error body.
        Otherwise the status is 200 and the body holds the result.

        Args:
            request_id: The ID that an error body carries.
            reply: The reply to encode.

        Returns:
            The HTTP status and the encoded JSON body.
        """
        if reply.code:
            status = get_http_status(reply.code)
            body = Reply(
                error=ErrorDetail(
                    code=reply.code,
                    message=reply.message,
                    request_id=request_id,
                ),
                write=reply.write,
            )
        else:
            status = 200
            body = Reply(result=reply.result, write=reply.write)
        return status, encode_reply(body)


class BrokerHttpServer(ThreadingHTTPServer):
    """A threaded HTTP server whose request threads serve one BrokerRoutes.

    The routes attribute starts as None, so the caller sets it after
    construction.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, **kwargs) -> None:
        """Passes on the standard arguments; routes and timeouts attach later.

        The timeouts default to 5, 10 and 18 seconds for reading headers,
        reading a body and writing a reply.

        Args:
            *args: Positional arguments for ThreadingHTTPServer.
            **kwargs: Keyword arguments for ThreadingHTTPServer.
        """
        super().__init__(*args, **kwargs)
        self.routes: Optional[BrokerRoutes] = None
        self.read_header_timeout = 5.0
        self.read_timeout = 10.0
        self.write_timeout = 18.0


class BrokerRequestHandler(BaseHTTPRequestHandler):
    """Hands every request, whatever its method, to answer_request.

    It also sets the socket timeout that each phase of a request needs.
    """

    protocol_version = "HTTP/1.1"

    def handle_one_request(self) -> None:
        """Reads one request and writes the routes' reply as JSON.

        BaseHTTPRequestHandler answers 501 for a method with no do_
        method, but Go's server routes every method, so this override
        does too.
        """
        try:
            # StreamRequestHandler puts its timeout on the socket only in
            # setup, before this method runs, so each phase must set the
            # timeout on the connection itself.
            self.connection.settimeout(self.server.read_header_timeout)
            self.raw_requestline = self.rfile.readline(65537)
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            self.connection.settimeout(self.server.read_timeout)
            path, _, query = self.path.partition("?")
            request = IncomingRequest(
                method=self.command,
                path=unquote(path),
                query=query,
                headers=_strip_header_values(self.headers),
                body=self.rfile,
                is_client_gone=self._is_client_gone,
            )
            counter = getattr(self.server, "responses", None)
            if counter is not None:
                counter.started()
            # The count covers the write too, so serve cannot exit while
            # a reply is half sent.
            try:
                status, body = self.server.routes.answer_request(request)
                if request.close_connection:
                    self.close_connection = True
                self.connection.settimeout(self.server.write_timeout)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if self.close_connection:
                    self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    # Go's server drops the body of a HEAD reply. Writing
                    # it would make a keep-alive client read it as the
                    # start of the next reply.
                    self.wfile.write(body)
                self.wfile.flush()
            finally:
                if counter is not None:
                    counter.finished()
        except (TimeoutError, socket.timeout):
            self.close_connection = True
        except OSError:
            self.close_connection = True

    def log_message(self, fmt, *args):
        """Stays quiet: the routes write every log line the broker needs.

        The default method would print each request to stderr.

        Args:
            fmt: The format string from BaseHTTPRequestHandler. Unused.
            *args: The values for fmt. Unused.
        """

    def _is_client_gone(self) -> bool:
        """Peeks the socket, since Python does not cancel a request thread.

        A readable socket with no bytes means the client hung up; a
        socket with no poll event is still open.

        Returns:
            True when the client has hung up or the socket fails.
        """
        poller = select.poll()
        poller.register(self.connection, select.POLLIN)
        try:
            if not poller.poll(0):
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True


def _is_body_declared(headers: Mapping[str, str]) -> bool:
    """Tells whether the headers declare a body, without reading it.

    True for a chunked Transfer-Encoding, or a Content-Length that is
    positive or malformed.

    Args:
        headers: The request headers.

    Returns:
        True when the headers declare a body, else False.
    """
    if "chunked" in str(headers.get("Transfer-Encoding", "")).lower():
        return True
    try:
        return read_content_length(headers) > 0
    except ValueError:
        return True


def _strip_header_values(
    headers: email.message.Message,
) -> email.message.Message:
    """Returns a copy of headers with spaces and tabs cut from each value.

    HTTP ignores that whitespace, so ``Neurokit-Spec: 1 `` means spec 1
    and ``Content-Length: 2 `` means 2.

    Args:
        headers: The request headers to copy.

    Returns:
        A new Message with the same names and stripped values.
    """
    stripped = email.message.Message()
    for name, value in headers.items():
        stripped[name] = value.strip(" \t")
    return stripped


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
        if not _is_allowed_handler_code(command, reply.code or ""):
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


def _is_allowed_handler_code(command: Command, code: str) -> bool:
    """Tells whether a handler may send this code.

    A shared code the handler can know, or one its manifest declares.

    Args:
        command: The command's entry in the manifest, with its declared codes.
        code: The error code that the handler sent.

    Returns:
        True when the code is shared or declared, else False.
    """
    return code in _HANDLER_SHARED_CODES or code in command.errors
