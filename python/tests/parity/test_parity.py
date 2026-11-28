"""Sends every spec 1 case to the Go server and to the Python broker.

This checkout holds both brokers, and the two must answer the same.
Each case sends the same request to a Go server built from this checkout
and to the Python server, on one committed spec 1 manifest, and compares
the HTTP status, the reply bytes and the log entries that followed. The
Go half of each case is also saved under ``golden/``, so the comparison
survives the Go binary's removal, along with each refused manifest's
exit code and start-up reason. The golden-file tests start only the
Python servers, so they keep guarding spec 1 after the Go server is
removed, and they fail when a golden file is missing instead of
skipping the case.

Run ``PARITY_WRITE_GOLDEN=1 python -m pytest python/tests/parity`` once
to write the golden files from a fresh Go build, then commit them; only
that run may write them. The goldens keep their request IDs, times,
durations, version and addr set aside, exactly as the live comparison
does. The CLI cases compare one subcommand's stdout, stderr and exit
code, and save their goldens under ``golden/cli/``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import pytest

PARITY_DIR = Path(__file__).resolve().parent
MANIFESTS = PARITY_DIR / "manifests"
REFUSED = PARITY_DIR / "manifests-refused"
GOLDEN_DIR = PARITY_DIR / "golden"
CLI_GOLDEN_DIR = GOLDEN_DIR / "cli"
TESTS_DIR = PARITY_DIR.parent
PY_DIR = TESTS_DIR.parent
REPO_ROOT = PY_DIR.parent

# Only the PARITY_WRITE_GOLDEN run may write goldens; a normal run fails
# on a missing one. The name keeps clear of the NEUROKIT_ prefix, which a
# case compares between the two servers.
WRITE_GOLDEN = os.environ.get("PARITY_WRITE_GOLDEN") == "1"

PARITY_MANIFESTS = (
    "basic.json",
    "one-slot.json",
    "ready-fail.json",
    "greeter.json",
)
SERVE_IS_REFUSED = (
    "check-fail.json",
    "python-ready.json",
)


class Server:
    """One running broker, its log lines, and how to send it requests."""

    def __init__(self, label: str, argv: list[str], manifest: Path) -> None:
        """Starts the server with argv, listening on a free localhost port."""

        self.label = label
        self.entries: list[dict] = []
        env = build_server_env()
        env["GREETER_DIR"] = str(make_greeter_dir())
        self._process = subprocess.Popen(
            [*argv, "--listen", "127.0.0.1:0", str(manifest)],
            cwd=PARITY_DIR,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=False,
        )
        first = self._process.stderr.readline()
        start = json.loads(first)
        if start["msg"] != "serve_start":
            raise RuntimeError(f"{label} did not start: {first!r}")
        self.addr = start["addr"]
        self.entries.append(start)
        threading.Thread(target=self._read_log, daemon=True).start()
        _wait_until(
            lambda: self._live(), 5.0, f"{label} never answered /livez"
        )

    def _read_log(self) -> None:
        """Keeps every later log line, so a case can read what it added."""

        for line in self._process.stderr:
            self.entries.append(json.loads(line))

    def send(
        self,
        request: Request,
        read_reply: bool = True,
    ) -> tuple[int, bytes] | None:
        """Sends one request over its own connection and reads the reply."""

        body = request.body
        headers = [
            f"{request.method} {request.path} HTTP/1.1",
            f"Host: {self.addr}",
            "Connection: close",
        ]
        if request.spec_header is not None:
            headers.append(f"Neurokit-Spec: {request.spec_header}")
        headers.append("Content-Type: application/json")
        headers.append(f"Content-Length: {len(body)}")
        for name, value in request.headers:
            headers.append(f"{name}: {value}")
        raw = ("\r\n".join(headers) + "\r\n\r\n").encode("utf-8") + body
        host, _, port = self.addr.rpartition(":")
        with socket.create_connection((host, int(port)), timeout=20) as sock:
            sock.sendall(raw)
            if not read_reply:
                sock.shutdown(socket.SHUT_WR)
                return None
            chunks = []
            while True:
                piece = sock.recv(65536)
                if not piece:
                    break
                chunks.append(piece)
        head, _, rest = b"".join(chunks).partition(b"\r\n\r\n")
        status = int(head.split(b" ")[1])
        return status, unwrap_body(head, rest)

    def settle(self, expected_requests: int) -> None:
        """Waits until this server has logged that many request lines and gone quiet.

        A server logs a request's line when its handler ends, so a quiet
        log does not mean the request finished. Waiting for the line also
        leaves the next case a free handler slot.
        """

        deadline = time.monotonic() + 10.0
        stable_since = time.monotonic()
        seen = len(self.entries)
        while time.monotonic() < deadline:
            if len(self.entries) != seen:
                seen = len(self.entries)
                stable_since = time.monotonic()
            elif (
                self.logged_requests >= expected_requests
                and time.monotonic() - stable_since > 0.3
            ):
                return
            time.sleep(0.05)

    @property
    def logged_requests(self) -> int:
        """Returns how many request lines this server has logged so far."""

        return sum(
            1 for entry in self.entries if entry.get("msg") == "request"
        )

    def _live(self) -> bool:
        """Returns whether GET /livez answers."""

        try:
            return (
                self.send(Request("GET", "/livez", spec_header=None))[0] == 200
            )  # type: ignore[index]
        except OSError:
            return False

    def stop(self) -> None:
        """Asks the server to stop, as docker stop does, and waits."""

        if self._process.poll() is None:
            self._process.send_signal(signal.SIGTERM)
        self._process.wait(timeout=15)


def unwrap_body(headers: bytes, rest: bytes) -> bytes:
    """Returns the reply body, undoing chunked framing when it was used.

    Go frames a large body with chunked encoding and no Content-Length,
    while the Python server states the length; the client sees one body
    either way.
    """

    if b"transfer-encoding: chunked" in headers.lower():
        body = bytearray()
        while True:
            size_text, _, rest = rest.partition(b"\r\n")
            size = int(size_text.split(b";")[0], 16)
            if size == 0:
                return bytes(body)
            body += rest[:size]
            rest = rest[size + 2 :]
    return rest


@dataclass(frozen=True)
class Request:
    """One HTTP request a case sends."""

    method: str
    path: str
    body: bytes = b"{}"
    headers: tuple[tuple[str, str], ...] = ()
    # Value for the Neurokit-Spec request header, or None to send no
    # such header.
    spec_header: str | None = "1"
    # Seconds to wait before sending, which starts one request after
    # another.
    delay: float = 0.0
    # True sends the request and closes without reading the reply.
    hang_up: bool = False


@dataclass(frozen=True)
class Case:
    """One case: a manifest, the requests to send, and what to set aside."""

    manifest: Path
    requests: tuple[Request, ...]
    # True replaces the JSON decoder's error message in reply bodies
    # with a marker, since Go and Python word it differently.
    decoder_body: bool = False
    # True makes the same replacement in the request log entries.
    decoder_log: bool = False

    def run(
        self, server: Server
    ) -> tuple[list[tuple[int, bytes]], list[dict]]:
        """Sends the case's requests and returns the replies and new entries.

        Each request runs on its own thread, so a case that needs two
        requests in flight at once gets that, and a case that needs one
        after another asks for it with a delay.
        """

        before = len(server.entries)
        logged = server.logged_requests
        replies: list[tuple[int, bytes] | None] = [None] * len(self.requests)
        threads = [
            threading.Thread(
                target=_send_one, args=(server, request, replies, index)
            )
            for index, request in enumerate(self.requests)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        server.settle(logged + len(self.requests))
        return [
            reply for reply in replies if reply is not None
        ], server.entries[before:]


def _send_one(
    server: Server,
    request: Request,
    replies: list[tuple[int, bytes] | None],
    index: int,
) -> None:
    """Sends one of a case's requests, after its delay, and keeps its reply."""

    if request.delay:
        time.sleep(request.delay)
    if not request.hang_up:
        replies[index] = server.send(request)
    else:
        server.send(request, read_reply=False)


def build_server_env() -> dict[str, str]:
    """Returns the environment both server subprocesses start with."""

    env = dict(os.environ)
    # A case checks that the handler sees environment beyond the NEUROKIT_*
    # ones, so both servers get this extra variable.
    env["PARITY_EXTRA"] = "1"
    # Handlers run python3, which must be this interpreter, with neurokit
    # from python/ and the handler scripts from tests/.
    env["PYTHONPATH"] = os.pathsep.join((str(PY_DIR), str(TESTS_DIR)))
    env["PATH"] = os.pathsep.join(
        (str(Path(sys.executable).parent), env.get("PATH", ""))
    )
    return env


def make_greeter_dir() -> Path:
    """Returns the folder the greeter tool reads its token from."""

    path = Path(tempfile.mkdtemp(prefix="parity-greeter-"))
    (path / "token").write_text("a secret")
    return path


CASES: list[tuple[str, Case]] = [
    (
        "success-echo",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST", "/commands/echo", b'{"text":"hello","count":3}'
                ),
            ),
        ),
    ),
    (
        "echo-symbols-and-unicode",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/echo",
                    b'{"text":"<&>h\\u00e9llo \\u2028 end \\u4f60\\u597d'
                    b' \\u0001 \\u001b[0m \\b \\f \\u007f"}',
                ),
            ),
        ),
    ),
    (
        "echo-optional-args",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/echo",
                    b'{"text":"n","count":-7,"flag":true,"tags":["a","bb"]}',
                ),
            ),
        ),
    ),
    (
        "args-missing-required",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"count":1}'),),
        ),
    ),
    (
        "args-unknown",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"text":"a","extra":1}'),),
        ),
    ),
    (
        "args-wrong-type",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"text":5}'),),
        ),
    ),
    (
        "args-not-a-whole-number",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"text":"a","count":1.5}'),),
        ),
    ),
    (
        "args-list-too-long",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/echo",
                    b'{"text":"a","tags":["one","two","three","four","five","six"]}',
                ),
            ),
        ),
    ),
    (
        "body-empty-object",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/stdin", b"{}"),),
        ),
    ),
    (
        "body-is-null",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/stdin", b"null"),),
        ),
    ),
    (
        "body-trailing-data",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/stdin", b"{} {}"),),
        ),
    ),
    (
        "body-is-a-string",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'"hello"'),),
            decoder_body=True,
        ),
    ),
    (
        "body-duplicate-keys",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"text":"a","text":"b"}'),),
        ),
    ),
    (
        "body-too-large",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/echo",
                    b'{"text":"' + b"x" * 4200 + b'"}',
                ),
            ),
        ),
    ),
    (
        "command-takes-post",
        Case(MANIFESTS / "basic.json", (Request("GET", "/commands/echo"),)),
    ),
    (
        "command-takes-no-query",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo?why=1"),),
        ),
    ),
    (
        "spec-header-missing",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", spec_header=None),),
        ),
    ),
    (
        "spec-header-is-two",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", spec_header="2"),),
        ),
    ),
    (
        "unknown-command",
        Case(MANIFESTS / "basic.json", (Request("POST", "/commands/nope"),)),
    ),
    (
        "unknown-path",
        Case(
            MANIFESTS / "basic.json",
            (Request("GET", "/nope", spec_header=None),),
        ),
    ),
    (
        "health-takes-get",
        Case(MANIFESTS / "basic.json", (Request("POST", "/livez"),)),
    ),
    (
        "livez-answers",
        Case(
            MANIFESTS / "basic.json",
            (Request("GET", "/livez", spec_header=None),),
        ),
    ),
    (
        "livez-ignores-query",
        Case(
            MANIFESTS / "basic.json",
            (Request("GET", "/livez?why=1", spec_header=None),),
        ),
    ),
    (
        "manifest-answers-in-full",
        Case(
            MANIFESTS / "basic.json",
            (Request("GET", "/manifest", spec_header=None),),
        ),
    ),
    (
        "manifest-takes-get",
        Case(MANIFESTS / "basic.json", (Request("POST", "/manifest"),)),
    ),
    (
        "readyz-not-ready",
        Case(
            MANIFESTS / "ready-fail.json",
            (Request("GET", "/readyz", spec_header=None),),
        ),
    ),
    (
        "readyz-answers-without-a-ready-program",
        Case(
            MANIFESTS / "one-slot.json",
            (Request("GET", "/readyz", spec_header=None),),
        ),
    ),
    (
        "handler-sends-a-shared-code",
        Case(MANIFESTS / "basic.json", (Request("POST", "/commands/boom"),)),
    ),
    (
        "handler-sends-a-declared-code",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/declared-error"),),
        ),
    ),
    (
        "handler-sends-an-undeclared-code",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/undeclared"),),
        ),
    ),
    (
        "handler-crashes-with-stderr",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/crash"),),
            decoder_log=True,
        ),
    ),
    (
        "handler-crashes-silently",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/silent-crash"),),
            decoder_log=True,
        ),
    ),
    (
        "handler-exits-zero-with-no-answer",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/empty-answer"),),
            decoder_log=True,
        ),
    ),
    (
        "handler-answer-is-not-json",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/bad-answer"),),
            decoder_log=True,
        ),
    ),
    (
        "killed-at-deadline",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/killed-at-deadline"),),
        ),
    ),
    (
        "answer-over-its-cap",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/over-cap-answer"),),
        ),
    ),
    (
        "one-huge-output-line",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/noise-one-huge-line"),),
        ),
    ),
    (
        "output-lines-past-the-budget",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/noise-past-budget"),),
        ),
    ),
    (
        "one-command-uses-both-output-streams",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/both-streams"),),
        ),
    ),
    (
        "handler-sees-its-environment",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/env-report"),),
        ),
    ),
    (
        "write-verified-with-approval",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/write-verified",
                    b'{"text":"hi","approval":"reviewer@example.com"}',
                ),
            ),
        ),
    ),
    (
        "approval-too-long",
        Case(
            MANIFESTS / "basic.json",
            (
                Request(
                    "POST",
                    "/commands/write-verified",
                    b'{"text":"hi","approval":"' + b"y" * 201 + b'"}',
                ),
            ),
        ),
    ),
    (
        "approval-on-a-command-without-approval",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-sent", b'{"approval":"x"}'),),
        ),
    ),
    (
        "write-sent-on-success",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-sent"),),
        ),
    ),
    (
        "write-missing-on-success",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-missing"),),
        ),
    ),
    (
        "write-not-sent-with-an-error",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-not-sent-error"),),
        ),
    ),
    (
        "write-verified-with-an-error",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-verified-error"),),
        ),
    ),
    (
        "verification-failed-with-write-sent",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-failed-sent"),),
        ),
    ),
    (
        "verification-failed-with-write-not-sent",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-failed-not-sent"),),
        ),
    ),
    (
        "change-unknown-with-write-sent",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/write-change-unknown-sent"),),
        ),
    ),
    (
        "queued-command-runs-after-a-slot-frees",
        Case(
            MANIFESTS / "one-slot.json",
            (
                Request("POST", "/commands/blocker"),
                Request("POST", "/commands/quick", delay=0.3),
            ),
        ),
    ),
    (
        "deadline-passed-before-a-slot-freed",
        Case(
            MANIFESTS / "one-slot.json",
            (
                Request("POST", "/commands/blocker"),
                Request("POST", "/commands/short-deadline", delay=0.2),
            ),
        ),
    ),
    (
        "hung-up-while-queued",
        Case(
            MANIFESTS / "one-slot.json",
            (
                Request("POST", "/commands/blocker"),
                Request("POST", "/commands/quick", delay=0.2, hang_up=True),
            ),
        ),
    ),
    (
        "hung-up-while-its-handler-runs",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/slow", hang_up=True),),
        ),
    ),
    (
        "greeter-greets",
        Case(
            MANIFESTS / "greeter.json",
            (Request("POST", "/commands/greet", b'{"name":"world"}'),),
        ),
    ),
    (
        "greeter-uses-an-optional-argument",
        Case(
            MANIFESTS / "greeter.json",
            (
                Request(
                    "POST", "/commands/greet", b'{"name":"world","title":"Dr"}'
                ),
            ),
        ),
    ),
    (
        "greeter-refuses-an-empty-name",
        Case(
            MANIFESTS / "greeter.json",
            (Request("POST", "/commands/greet", b'{"name":""}'),),
        ),
    ),
    (
        "greeter-saves-and-verifies",
        Case(
            MANIFESTS / "greeter.json",
            (
                Request(
                    "POST",
                    "/commands/save-greeting",
                    b'{"text":"hello there","approval":"friend"}',
                ),
            ),
        ),
    ),
    (
        "greeter-refuses-empty-text-with-write-not-sent",
        Case(
            MANIFESTS / "greeter.json",
            (Request("POST", "/commands/save-greeting", b'{"text":""}'),),
        ),
    ),
]

# JSON edge cases no Go test exercises, kept because a wrong encoder
# would change every reply and a loose decoder would pass what Go
# refuses.
JSON_CASES: list[tuple[str, Case]] = [
    (
        "json-result-number-text-and-html",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-number-html"),),
        ),
    ),
    (
        "json-result-escapes-as-sent",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-escapes"),),
        ),
    ),
    (
        "json-result-line-separators",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-separators"),),
        ),
    ),
    (
        "json-result-is-null",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-null-result"),),
        ),
    ),
    (
        "json-body-nan",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b'{"text":NaN,"count":1}'),),
            decoder_body=True,
        ),
    ),
    (
        "json-answer-infinity",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-infinity"),),
            decoder_log=True,
        ),
    ),
    (
        "json-answer-files-key",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/answer-files-key"),),
        ),
    ),
    (
        "json-body-leading-vertical-tab",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b"\x0b{}"),),
        ),
    ),
    (
        "json-body-leading-unit-separator",
        Case(
            MANIFESTS / "basic.json",
            (Request("POST", "/commands/echo", b"\x1f{}"),),
            decoder_body=True,
        ),
    ),
]

ALL_CASES = CASES + JSON_CASES

REFUSED_MANIFESTS = (
    "check-fail.json",
    "python-ready.json",
    "unknown-field.json",
    "spec-2.json",
    "spec-missing.json",
    "deadline-zero.json",
    "type-error.json",
)


def _normalized(entry: dict) -> dict:
    """Returns a log entry with the fields that cannot match removed."""

    entry = {
        key: value
        for key, value in entry.items()
        if key not in ("time", "duration_ms")
    }
    if entry.get("msg") == "serve_start":
        entry["version"] = "<version>"
        entry["addr"] = "<addr>"
    return {key: mask_ids_in_value(value) for key, value in entry.items()}


def mask_ids_in_value(value: object) -> object:
    """Replaces each request ID in value with a fixed marker."""

    if isinstance(value, str):
        return re.sub(r"req-[0-9a-f]{16}", "<id>", value)
    if isinstance(value, list):
        return [mask_ids_in_value(item) for item in value]
    return value


_ANSWER_DECODER = re.compile(r"(reading its answer: ).*", re.S)
_WHOLE_DECODER = re.compile(
    r"(json: .*|invalid character .*|unexpected EOF|EOF|unexpected end of.*)$",
    re.S,
)


def mask_decoder_in_entries(entries: list[dict]) -> list[dict]:
    """Returns log entries with decoder text in error fields set aside."""

    kept = []
    for entry in entries:
        entry = dict(entry)
        error = entry.get("error")
        if isinstance(error, str):
            error = _ANSWER_DECODER.sub(r"\1<decoder>", error)
            error = _WHOLE_DECODER.sub("<decoder>", error)
            entry["error"] = error
        kept.append(entry)
    return kept


def _grouped(entries: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Splits log entries so each output stream's lines stand on their own.

    Go reads a handler's stdout and stderr on two goroutines, so one
    stream's line may come before or after the other stream's. Every
    other entry keeps its order.
    """

    return (
        [
            entry
            for entry in entries
            if entry.get("msg") == "handler_output"
            and entry.get("stream") == "stdout"
        ],
        [
            entry
            for entry in entries
            if entry.get("msg") == "handler_output"
            and entry.get("stream") == "stderr"
        ],
        [entry for entry in entries if entry.get("msg") != "handler_output"],
    )


@pytest.fixture(scope="session")
def go_binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Builds the Go server from this checkout, once per run."""

    out = tmp_path_factory.mktemp("gobin") / "neurokit-go"
    subprocess.run(
        ["go", "build", "-o", str(out), "./cmd/neurokit"],
        cwd=REPO_ROOT,
        check=True,
    )
    return out


@pytest.fixture(scope="session")
def go_servers(go_binary: Path) -> dict[str, Server]:
    """Starts one Go server per case manifest, once per run."""

    running: dict[str, Server] = {}
    for name in PARITY_MANIFESTS:
        running[name] = Server(
            f"go-{name}", [str(go_binary), "serve"], MANIFESTS / name
        )
    try:
        yield running
    finally:
        for go in running.values():
            go.stop()


@pytest.fixture(scope="session")
def python_servers() -> dict[str, Server]:
    """Starts one Python server per case manifest, needing no Go build."""

    running: dict[str, Server] = {}
    for name in PARITY_MANIFESTS:
        running[name] = Server(
            f"python-{name}",
            [sys.executable, "-m", "neurokit.cli", "serve"],
            MANIFESTS / name,
        )
    try:
        yield running
    finally:
        for python in running.values():
            python.stop()


def _wait_until(test, limit: float, why: str) -> None:
    """Waits up to limit seconds for test to be true, or fails with why."""

    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.05)
    raise AssertionError(why)


class TestServerParity:
    """Each case must answer the same from both servers."""

    @pytest.mark.parametrize(
        ("case_id", "case"), CASES, ids=[case_id for case_id, _ in CASES]
    )
    def test_server_matches_go_on_every_case(
        self,
        go_servers: dict[str, Server],
        python_servers: dict[str, Server],
        case_id: str,
        case: Case,
    ) -> None:
        """Compares status, reply bytes and log entries for one case.

        Tools are built on the Go broker's answers, so the first moved
        field names the spec 1 rule that changed.
        """

        compare_case_with_go(go_servers, python_servers, case_id, case)

    @pytest.mark.parametrize(
        ("case_id", "case"),
        JSON_CASES,
        ids=[case_id for case_id, _ in JSON_CASES],
    )
    def test_json_edge_cases_match_go(
        self,
        go_servers: dict[str, Server],
        python_servers: dict[str, Server],
        case_id: str,
        case: Case,
    ) -> None:
        """Compares one JSON encoder or decoder rule between the servers.

        No Go test exercised these rules, yet a wrong encoder changes
        every reply and a loose decoder passes what Go refuses.
        """

        compare_case_with_go(go_servers, python_servers, case_id, case)


def compare_case_with_go(
    go_servers: dict[str, Server],
    python_servers: dict[str, Server],
    case_id: str,
    case: Case,
) -> None:
    """Runs one case on both servers and fails on the first moved field.

    With WRITE_GOLDEN it also saves the Go result for the golden test.
    """

    go = go_servers[case.manifest.name]
    python = python_servers[case.manifest.name]
    go_replies, go_entries = case.run(go)
    py_replies, py_entries = case.run(python)

    assert len(go_replies) == len(py_replies), f"{case_id}: reply count moved"
    for index, (go_reply, py_reply) in enumerate(zip(go_replies, py_replies)):
        assert go_reply[0] == py_reply[0], (
            f"{case_id}: reply {index} status moved: "
            f"go {go_reply[0]} python {py_reply[0]}"
        )
        if case.decoder_body:
            assert mask_decoder_in_body(go_reply[1]) == mask_decoder_in_body(
                py_reply[1]
            ), f"{case_id}: reply {index} body moved"
        else:
            assert mask_ids_in_body(go_reply[1]) == mask_ids_in_body(
                py_reply[1]
            ), (
                f"{case_id}: reply {index} body moved: "
                f"go {go_reply[1]!r} python {py_reply[1]!r}"
            )

    go_lines = _normalized_lines(case, go_entries)
    py_lines = _normalized_lines(case, py_entries)
    for name in ("stdout", "stderr", "other"):
        assert go_lines[name] == py_lines[name], (
            f"{case_id}: {name} log lines moved\n"
            f"go:     {[json.dumps(line) for line in go_lines[name]]}\n"
            f"python: {[json.dumps(line) for line in py_lines[name]]}"
        )
    if WRITE_GOLDEN:
        _write_golden(case_id, go_replies, go_lines, case)


def _normalized_lines(
    case: Case, entries: list[dict]
) -> dict[str, list[dict]]:
    """Returns a case's log entries, set aside and grouped by output stream."""

    # No case requests "/", so a "/" request entry comes from a client
    # outside the test, such as a port scanner. Drop it from both servers.
    entries = [
        entry
        for entry in entries
        if not (entry.get("msg") == "request" and entry.get("path") == "/")
    ]
    lines = [_normalized(entry) for entry in entries]
    if case.decoder_log:
        lines = mask_decoder_in_entries(lines)
    stdout, stderr, other = _grouped(lines)
    return {"stdout": stdout, "stderr": stderr, "other": other}


def mask_ids_in_body(body: bytes) -> bytes:
    """Returns reply bytes with each request ID replaced by a marker."""

    return re.sub(rb"req-[0-9a-f]{16}", b"<id>", body)


_DECODER_MESSAGE = re.compile(rb'"message":"(?:[^"\\]|\\.)*"')


def mask_decoder_in_body(body: bytes) -> bytes:
    """Returns a reply body whose decoder message is a fixed marker.

    Only the message span is replaced, so the body's key order,
    escaping and trailing newline keep being compared too.
    """

    return _DECODER_MESSAGE.sub(
        b'"message":"<decoder>"', mask_ids_in_body(body)
    )


def _write_golden(
    case_id: str,
    replies: list[tuple[int, bytes]],
    entries: list[dict],
    case: Case,
) -> None:
    """Saves one case's Go result for the golden-file test to read later."""

    GOLDEN_DIR.mkdir(exist_ok=True)
    golden = {
        "statuses": [status for status, _ in replies],
        "bodies": [
            mask_decoder_in_body(body).decode("utf-8")
            if case.decoder_body
            else mask_ids_in_body(body).decode("utf-8")
            for _, body in replies
        ],
        "entries": entries,
    }
    (GOLDEN_DIR / f"{case_id}.json").write_text(
        json.dumps(golden, indent=1) + "\n", encoding="utf-8"
    )


class TestGoldenFiles:
    """The Python broker must still answer as the Go server did."""

    @pytest.mark.parametrize(
        ("case_id", "case"),
        ALL_CASES,
        ids=[case_id for case_id, _ in ALL_CASES],
    )
    def test_golden_files_match_python_server(
        self,
        python_servers: dict[str, Server],
        case_id: str,
        case: Case,
    ) -> None:
        """Compares the Python server's result with the saved Go result.

        This half needs no Go, so it keeps guarding spec 1 after the Go
        binary is gone, and a missing golden fails instead of skipping so
        the guard never goes quiet.
        """

        golden_path = GOLDEN_DIR / f"{case_id}.json"
        if not golden_path.exists():
            if WRITE_GOLDEN:
                pytest.skip("this run writes the golden files first")
            pytest.fail(
                f"{golden_path} is missing; commit it, or write the "
                "goldens with PARITY_WRITE_GOLDEN=1"
            )
        golden = json.loads(golden_path.read_text(encoding="utf-8"))
        python = python_servers[case.manifest.name]
        replies, entries = case.run(python)

        assert [status for status, _ in replies] == golden["statuses"], (
            f"{case_id}: status moved"
        )
        bodies = [
            mask_decoder_in_body(body).decode("utf-8")
            if case.decoder_body
            else mask_ids_in_body(body).decode("utf-8")
            for _, body in replies
        ]
        assert bodies == golden["bodies"], f"{case_id}: reply body moved"
        assert _normalized_lines(case, entries) == golden["entries"], (
            f"{case_id}: log entries moved"
        )


class TestServeStartFailures:
    """serve must stop at start with the same one-line reason as Go."""

    @pytest.mark.parametrize("name", REFUSED_MANIFESTS)
    def test_serve_refuses_the_same_manifest(
        self, go_binary: Path, name: str
    ) -> None:
        """Runs each refused manifest through both servers' start-up.

        A broker that starts on a manifest the other refuses would serve
        a tool under settings its author never meant, so both must stop
        at the same files with the same reason. With WRITE_GOLDEN it
        also saves Go's exit code and reason for the golden test below.
        """

        folder = MANIFESTS if name in SERVE_IS_REFUSED else REFUSED
        rel = str((folder / name).relative_to(PARITY_DIR))
        env = build_server_env()
        go = subprocess.run(
            [str(go_binary), "serve", rel],
            cwd=PARITY_DIR,
            env=env,
            capture_output=True,
            timeout=30,
        )
        python = subprocess.run(
            [sys.executable, "-m", "neurokit.cli", "serve", rel],
            cwd=PARITY_DIR,
            env=env,
            capture_output=True,
            timeout=30,
        )
        assert go.returncode == python.returncode, f"{name}: exit code moved"
        assert mask_times(go.stderr) == mask_times(python.stderr), (
            f"{name}: start-up reason moved\n"
            f"go:     {go.stderr!r}\n"
            f"python: {python.stderr!r}"
        )
        if WRITE_GOLDEN:
            _write_refusal_golden(name, go)

    @pytest.mark.parametrize("name", REFUSED_MANIFESTS)
    def test_serve_refusal_matches_the_saved_reason(self, name: str) -> None:
        """Compares serve's Python refusal with the saved Go one.

        After the Go server is removed this is the only check that a
        refused manifest still stops serve with Go's exit code and
        reason, so it runs without Go and never goes quiet.
        """

        if WRITE_GOLDEN:
            pytest.skip("the write run compares live and saves goldens")
        golden_path = GOLDEN_DIR / f"refused-{name}"
        if not golden_path.exists():
            pytest.fail(
                f"{golden_path} is missing; commit it, or write the "
                "goldens with PARITY_WRITE_GOLDEN=1"
            )
        golden = json.loads(golden_path.read_text(encoding="utf-8"))
        folder = MANIFESTS if name in SERVE_IS_REFUSED else REFUSED
        rel = str((folder / name).relative_to(PARITY_DIR))
        python = subprocess.run(
            [sys.executable, "-m", "neurokit.cli", "serve", rel],
            cwd=PARITY_DIR,
            env=build_server_env(),
            capture_output=True,
            timeout=30,
        )
        assert python.returncode == golden["exit_code"], (
            f"{name}: exit code moved"
        )
        assert mask_times(python.stderr).decode("utf-8") == golden["stderr"], (
            f"{name}: start-up reason moved\npython: {python.stderr!r}"
        )


def _write_refusal_golden(
    name: str, result: subprocess.CompletedProcess
) -> None:
    """Saves one refused manifest's Go exit code and masked stderr."""

    GOLDEN_DIR.mkdir(exist_ok=True)
    golden = {
        "exit_code": result.returncode,
        "stderr": mask_times(result.stderr).decode("utf-8"),
    }
    (GOLDEN_DIR / f"refused-{name}").write_text(
        json.dumps(golden, indent=1) + "\n", encoding="utf-8"
    )


def mask_times(stderr: bytes) -> bytes:
    """Returns serve's stderr with each log line's time replaced."""

    return re.sub(rb'"time":"[^"]*"', b'"time":"<t>"', stderr)


class CliBroker(Enum):
    """Where a CLI case points the manifest's URL variable."""

    LIVE = "the case's server"
    REFUSED = "a port that was just closed"
    DROPS_REPLY = "a listener that reads the request and hangs up"


@dataclass(frozen=True)
class CliCase:
    """One CLI case: one subcommand, one manifest, and what to set aside."""

    # An empty subcommand runs ``neurokit`` with no arguments.
    subcommand: str
    # Manifest under manifests/, or None when the case runs without one,
    # as ``neurokit help`` may.
    manifest: str | None
    args: tuple[str, ...] = ()
    broker: CliBroker = CliBroker.LIVE
    # True replaces each error message span, because Go and Python
    # phrase a transport failure in their own words.
    mask_message: bool = False
    # True sets aside the first line, which holds each binary's own
    # version.
    mask_version: bool = False


CLI_CASES: list[tuple[str, CliCase]] = [
    (
        "no-subcommand",
        CliCase("", None),
    ),
    (
        "run-greets",
        CliCase("run", "greeter.json", ("greet", "--name", "Ada")),
    ),
    (
        "run-refuses-an-unknown-flag",
        CliCase("run", "greeter.json", ("greet", "--named", "Ada")),
    ),
    (
        "run-refuses-a-bad-boolean",
        CliCase("run", "basic.json", ("echo", "--text=hi", "--flag=maybe")),
    ),
    (
        "run-quotes-a-bad-value",
        CliCase("run", "basic.json", ("echo", "--text=hi", '--count=1"')),
    ),
    (
        "call-unknown-command",
        CliCase("call", "greeter.json", ("greet2", "{}")),
    ),
    (
        "read-refused-connection",
        CliCase(
            "call",
            "basic.json",
            ("echo", '{"text":"hi"}'),
            broker=CliBroker.REFUSED,
            mask_message=True,
        ),
    ),
    (
        "mutation-refused-connection",
        CliCase(
            "call",
            "greeter.json",
            ("save-greeting", '{"text":"hi","approval":"policy:test"}'),
            broker=CliBroker.REFUSED,
            mask_message=True,
        ),
    ),
    (
        "mutation-reply-lost",
        CliCase(
            "call",
            "greeter.json",
            ("save-greeting", '{"text":"hi","approval":"policy:test"}'),
            broker=CliBroker.DROPS_REPLY,
            mask_message=True,
        ),
    ),
    (
        "help-lists-commands",
        CliCase("help", "greeter.json", (), mask_version=True),
    ),
    (
        "help-with-no-manifest",
        CliCase("help", None, (), mask_version=True),
    ),
    (
        "health-asks-readyz",
        CliCase("health", "greeter.json", ()),
    ),
]


def run_cli_case(
    case: CliCase,
    binary: list[str],
    servers: dict[str, Server],
) -> tuple[int, bytes, bytes]:
    """Runs one CLI case and returns its exit code, stdout and stderr.

    The manifest's URL variable points where ``case.broker`` says. A
    refused port was just closed. Nothing listens on it unless another
    program takes it in the same instant, which no test machine has
    done, and Go's own CLI test uses the same trick.
    """

    manifest = MANIFESTS / case.manifest if case.manifest else None
    env = build_server_env()
    argv = [*binary, case.subcommand] if case.subcommand else [*binary]
    with contextlib.ExitStack() as stack:
        if manifest is not None:
            argv.append(str(manifest))
            url_env = json.loads(manifest.read_text())["broker_url_env"]
            if case.broker is CliBroker.REFUSED:
                probe = socket.socket()
                probe.bind(("127.0.0.1", 0))
                _, dead_port = probe.getsockname()
                probe.close()
                env[url_env] = f"http://127.0.0.1:{dead_port}"
            elif case.broker is CliBroker.DROPS_REPLY:
                addr = stack.enter_context(serve_without_replies())
                env[url_env] = "http://" + addr
            else:
                env[url_env] = "http://" + servers[case.manifest].addr
        finished = subprocess.run(
            [*argv, *case.args],
            cwd=PARITY_DIR,
            env=env,
            capture_output=True,
            timeout=30,
        )
    return finished.returncode, finished.stdout, finished.stderr


@contextlib.contextmanager
def serve_without_replies() -> Iterator[str]:
    """Yields the address of a listener that reads each request, then hangs up.

    The request reaches it whole, so the client is connected when the
    reply goes missing, which is the lost reply the outcome rules call
    change-unknown for a mutation.
    """

    listener = socket.create_server(("127.0.0.1", 0))

    def drop_each_reply() -> None:
        """Reads one request per connection and closes it unanswered."""

        while True:
            try:
                connection, _ = listener.accept()
            except OSError:  # the listener was shut down
                return
            with connection:
                read_one_request(connection)

    thread = threading.Thread(target=drop_each_reply, daemon=True)
    thread.start()
    try:
        yield "127.0.0.1:%d" % listener.getsockname()[1]
    finally:
        # On Linux, shutdown wakes the accept that close alone leaves
        # blocked.
        listener.shutdown(socket.SHUT_RDWR)
        listener.close()
        thread.join(timeout=5)


def read_one_request(connection: socket.socket) -> None:
    """Reads one HTTP request's head and its Content-Length body."""

    data = b""
    while b"\r\n\r\n" not in data:
        chunk = connection.recv(65536)
        if not chunk:
            return
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    found = re.search(rb"(?im)^content-length:\s*(\d+)", head)
    length = int(found.group(1)) if found else 0
    while len(body) < length:
        chunk = connection.recv(65536)
        if not chunk:
            return
        body += chunk


def find_neurokit_script() -> list[str]:
    """Returns the installed ``neurokit`` console script, by full path.

    The parity cases run the script, so a wrong ``[project.scripts]``
    entry fails here. The Go binary is named neurokit too, so the full
    path keeps the two apart.
    """

    script = Path(sysconfig.get_path("scripts")) / "neurokit"
    if not script.exists():
        pytest.fail(f"{script} is missing; run pip install -e ./python")
    return [str(script)]


def mask_cli(
    case: CliCase, stdout: bytes, stderr: bytes
) -> tuple[bytes, bytes]:
    """Returns CLI output with the parts the versions word apart set aside."""

    if case.mask_message:
        stdout = _DECODER_MESSAGE.sub(
            b'"message":"<lost>"', mask_ids_in_body(stdout)
        )
        stderr = re.sub(
            rb"^(neurokit \S+: \S+: ).*$",
            rb"\1<lost>",
            stderr,
            flags=re.MULTILINE,
        )
    if case.mask_version:
        stdout = re.sub(
            rb"^neurokit [^,\n]+, spec \d+",
            b"neurokit <version>, spec 1",
            stdout,
            count=1,
        )
    return stdout, stderr


def _write_cli_golden(
    case_id: str, exit_code: int, stdout: bytes, stderr: bytes
) -> None:
    """Saves one CLI case's masked Go result for the golden test."""

    CLI_GOLDEN_DIR.mkdir(exist_ok=True)
    golden = {
        "exit_code": exit_code,
        "stdout": stdout.decode("utf-8"),
        "stderr": stderr.decode("utf-8"),
    }
    (CLI_GOLDEN_DIR / f"{case_id}.json").write_text(
        json.dumps(golden, indent=1) + "\n", encoding="utf-8"
    )


class TestCliParity:
    """Both neurokit binaries must print, refuse and exit the same."""

    @pytest.mark.parametrize(
        ("case_id", "case"), CLI_CASES, ids=[name for name, _ in CLI_CASES]
    )
    def test_cli_matches_go_on_every_case(
        self,
        go_binary: Path,
        go_servers: dict[str, Server],
        python_servers: dict[str, Server],
        case_id: str,
        case: CliCase,
    ) -> None:
        """Runs one CLI case through each binary and compares the output.

        Scripts and callers act on the printed reply and the exit
        code, so the port may not move either. The cases include
        broker-unavailable against change-unknown. Both binaries are
        named neurokit, so each runs by its full path. With
        WRITE_GOLDEN this also saves Go's result.
        """

        go = run_cli_case(case, [str(go_binary)], go_servers)
        python = run_cli_case(case, find_neurokit_script(), python_servers)
        go_stdout, go_stderr = mask_cli(case, go[1], go[2])
        python_stdout, python_stderr = mask_cli(case, python[1], python[2])

        assert go[0] == python[0], (
            f"{case_id}: exit code moved: go {go[0]} python {python[0]}"
        )
        assert go_stdout == python_stdout, (
            f"{case_id}: stdout moved\n"
            f"go:     {go_stdout!r}\n"
            f"python: {python_stdout!r}"
        )
        assert go_stderr == python_stderr, (
            f"{case_id}: stderr moved\n"
            f"go:     {go_stderr!r}\n"
            f"python: {python_stderr!r}"
        )
        if WRITE_GOLDEN:
            _write_cli_golden(case_id, go[0], go_stdout, go_stderr)

    @pytest.mark.parametrize(
        ("case_id", "case"), CLI_CASES, ids=[name for name, _ in CLI_CASES]
    )
    def test_golden_files_match_python_cli(
        self,
        python_servers: dict[str, Server],
        case_id: str,
        case: CliCase,
    ) -> None:
        """Compares the port's CLI output with the saved Go result.

        This half needs no Go, so it keeps guarding the CLI after the
        Go binary is removed, and a missing golden fails instead of
        skipping so the guard never goes quiet.
        """

        if WRITE_GOLDEN:
            pytest.skip("the write run compares live and saves goldens")
        golden_path = CLI_GOLDEN_DIR / f"{case_id}.json"
        if not golden_path.exists():
            pytest.fail(
                f"{golden_path} is missing; commit it, or write the "
                "goldens with PARITY_WRITE_GOLDEN=1"
            )
        golden = json.loads(golden_path.read_text(encoding="utf-8"))
        code, stdout, stderr = run_cli_case(
            case, find_neurokit_script(), python_servers
        )
        stdout, stderr = mask_cli(case, stdout, stderr)

        assert code == golden["exit_code"], f"{case_id}: exit code moved"
        assert stdout.decode("utf-8") == golden["stdout"], (
            f"{case_id}: stdout moved\npython: {stdout!r}"
        )
        assert stderr.decode("utf-8") == golden["stderr"], (
            f"{case_id}: stderr moved\npython: {stderr!r}"
        )
