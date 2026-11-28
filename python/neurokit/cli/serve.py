"""``neurokit serve``: start one broker for one manifest, stop it cleanly.

Read ``serve_broker`` first. It loads the manifest, refuses PID 1, runs
the check program, listens, and serves ``BrokerRoutes`` until SIGTERM or
an interrupt. This module joins the routes to the handler runner, so
neither imports the other.
"""

import importlib.metadata
import os
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from neurokit.cli.main import FlagError, FlagSet, HelpRequested
from neurokit.server.audit import JsonLog, Level
from neurokit.server.manifest_checks import (
    Manifest,
    ManifestError,
    read_and_validate,
)
from neurokit.server.routes import (
    BrokerHttpServer,
    BrokerOptions,
    BrokerRequestHandler,
    BrokerRoutes,
    Job,
    RunResult,
)
from neurokit.server.runner import (
    GRACE_SECONDS,
    Process,
    StopSignal,
    run_handler,
)

DEFAULT_LISTEN = "0.0.0.0:8080"
READ_HEADER_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 10.0
READY_LIMIT_SECONDS = 1.0


def run_serve_command(args: Sequence[str]) -> int:
    """Parses the flags, serves, and returns the exit code.

    Returns 2 after ``usage: neurokit serve [--listen <host:port>]
    <manifest>``, 1 after ``neurokit serve: <reason>``, and 0 after a
    clean stop. Signal handlers for SIGTERM and SIGINT set one StopSignal
    in the main thread, and the server runs in a worker thread.
    """

    flags = FlagSet("serve")
    listen_addr = DEFAULT_LISTEN

    def set_listen(value: str) -> None:
        """Keeps the address the --listen flag named, for serve_broker."""

        nonlocal listen_addr
        listen_addr = value

    flags.add_value_flag("listen", set_listen)
    try:
        rest = flags.parse_flags(list(args))
    except (FlagError, HelpRequested):
        rest = None
    if rest is None or len(rest) != 1:
        print(
            "usage: neurokit serve [--listen <host:port>] <manifest>",
            file=sys.stderr,
        )
        return 2
    stop = StopSignal()

    def handle_signal(signum: int, frame: object) -> None:
        """Sets stop when SIGTERM or SIGINT arrives."""

        stop.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    log = JsonLog(sys.stderr)
    address = listen_addr

    def listen() -> socket.socket:
        """Opens the listening socket on the chosen address."""

        sock = open_listen_socket(address)
        return sock

    try:
        serve_broker(stop, Path(rest[0]), listen, log)
    except ServeError as exc:
        print("neurokit serve:", exc, file=sys.stderr)
        return 1
    return 0


def open_listen_socket(address: str) -> socket.socket:
    """Opens a listening TCP socket, as Go's net.Listen("tcp", addr) does."""

    host, _, port = address.rpartition(":")
    infos = socket.getaddrinfo(
        host or None, port or None, 0, socket.SOCK_STREAM
    )
    family, socktype, proto, _, sockaddr = infos[0]
    sock = socket.socket(family, socktype, proto)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(sockaddr)
    sock.listen(socket.SOMAXCONN)
    return sock


def serve_broker(
    stop: StopSignal,
    manifest_path: Path,
    listen: Callable[[], socket.socket],
    log: JsonLog,
    options: BrokerOptions = BrokerOptions(),
) -> None:
    """Serves until stop is set, then returns once every reply is written.

    Raises ServeError before it listens, checking in this order: the
    manifest file, PID 1, the check program, and the listen call when it
    fails with OSError. After stop it waits at most ``GRACE_SECONDS``
    plus 1 s for running handlers, then logs serve_stop_cut_short.
    """

    try:
        manifest, raw_manifest = read_and_validate(manifest_path)
    except ManifestError as exc:
        raise ServeError(str(exc)) from exc
    if os.getpid() == 1:
        raise ServeError(
            "refusing to run as PID 1, where finished handler processes are "
            "never cleaned up; start the container with an init process "
            "(docker run --init, or init: true in Compose)"
        )
    handlers = HandlerRunner(manifest_path, manifest, stop, log)
    # The check runs the way handlers do, so an unwritable /tmp fails
    # here, not on the first request.
    handlers.run_check_program("check", manifest.check, None)
    try:
        listener = listen()
    except OSError as exc:
        raise ServeError(str(exc)) from exc
    # With port 0 the system picks the port, and addr is the only place
    # a caller learns it.
    log.write_entry(
        Level.INFO,
        "serve_start",
        version=read_version(),
        spec=manifest.spec,
        addr=format_addr_text(listener.getsockname()),
    )
    routes = BrokerRoutes(
        manifest,
        raw_manifest,
        handlers,
        handlers.find_not_ready_reason,
        log,
        stop,
        options,
    )
    server = build_http_server(manifest, routes, listener)
    responses = _ResponseCounter()
    server.responses = responses
    worker = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.1}
    )
    worker.start()
    stop.wait()
    # By now stop has dropped requests still waiting to run and is
    # stopping running handlers, so the wait only covers their replies.
    log.write_entry(Level.INFO, "serve_stop")
    deadline = time.monotonic() + GRACE_SECONDS + 1.0
    while responses.active and time.monotonic() < deadline:
        time.sleep(0.02)
    if responses.active:
        log.write_entry(
            Level.WARN,
            "serve_stop_cut_short",
            error="handlers were still running when serve stopped",
        )
    server.shutdown()
    server.server_close()


def format_addr_text(sockname: tuple) -> str:
    """Returns the host:port text used for the serve_start addr field.

    An IPv4 socket name is a (host, port) pair, so it joins with a colon.
    A name with more fields, such as an IPv6 one, is returned as Python
    writes it.
    """

    if isinstance(sockname, tuple) and len(sockname) == 2:
        return f"{sockname[0]}:{sockname[1]}"
    return str(sockname)


class _ResponseCounter:
    """Counts requests from routing until their reply is flushed.

    serve_broker waits on this count at stop, so a request still reading
    its body or waiting for a slot counts too.
    """

    def __init__(self) -> None:
        """Starts with no request in flight."""

        self.active = 0
        self._lock = threading.Lock()

    def started(self) -> None:
        """Counts one more request in flight."""

        with self._lock:
            self.active += 1

    def finished(self) -> None:
        """Ends one request after its reply is flushed."""

        with self._lock:
            self.active -= 1


class ServeError(Exception):
    """One line on why serve cannot start, or why the broker is not ready.

    Before the broker listens, serve prints this and exits 1. After it
    listens, a health check turns it into the not-ready reason.
    """


class HandlerRunner:
    """Starts the manifest's program for each job that BrokerRoutes runs.

    It implements the Runner protocol of ``server/routes.py``. Setting
    stop sends SIGTERM to every running handler's group.
    """

    def __init__(
        self,
        manifest_path: Path,
        manifest: Manifest,
        stop: StopSignal,
        log: JsonLog,
    ) -> None:
        """Keeps what each handler run needs.

        Every run, the check program at start included, watches stop, so
        SIGTERM during the check program ends it too.
        """

        self._manifest_path = manifest_path
        self._manifest = manifest
        self._stop = stop
        self._log = log

    def run_job(self, job: Job) -> RunResult:
        """Runs one handler and returns its exit code and answer."""

        result = run_handler(
            Process(
                argv=self._manifest.program,
                env=build_handler_env(job, self._manifest_path),
                log=self._log.bind(
                    request_id=job.request_id, command=job.command
                ),
                stdin=job.stdin,
                max_answer_bytes=job.max_response_bytes,
                deadline=job.deadline,
                stop=self._stop,
            )
        )
        return RunResult(exit_code=result.exit_code, answer=result.answer)

    def find_not_ready_reason(self) -> str | None:
        """Runs the ready program; returns the not-ready reason, or None.

        The program is stopped after 1 s, since health checks call this
        every few seconds.
        """

        if not self._manifest.ready:
            return None
        try:
            self.run_check_program(
                "ready",
                self._manifest.ready,
                time.monotonic() + READY_LIMIT_SECONDS,
            )
        except ServeError as exc:
            return str(exc)
        return None

    def run_check_program(
        self, name: str, argv: Sequence[str], deadline: float | None
    ) -> None:
        """Runs a check or ready program the way handlers run.

        Raises ServeError with ``<name> failed: <last stderr line>``, or
        ``<name> exited <n> with nothing on stderr``.
        """

        result = run_handler(
            Process(
                argv=argv,
                env={"NEUROKIT_MANIFEST": str(self._manifest_path)},
                log=self._log.bind(command=name),
                deadline=deadline,
                stop=self._stop,
            )
        )
        if result.exit_code == 0:
            return
        if not result.last_stderr_line:
            raise ServeError(
                f"{name} exited {result.exit_code} with nothing on stderr"
            )
        raise ServeError(f"{name} failed: {result.last_stderr_line}")


def build_handler_env(job: Job, manifest_path: Path) -> dict[str, str]:
    """Returns the NEUROKIT_ variables for one handler run.

    Spec 1 sets NEUROKIT_MANIFEST, NEUROKIT_COMMAND, NEUROKIT_REQUEST_ID,
    NEUROKIT_DEADLINE_MS, the time left when the handler starts, and
    NEUROKIT_MUTATING, "0" or "1".
    """

    left_ms = int((job.deadline - time.monotonic()) * 1000)
    return {
        "NEUROKIT_MANIFEST": str(manifest_path),
        "NEUROKIT_COMMAND": job.command,
        "NEUROKIT_REQUEST_ID": job.request_id,
        "NEUROKIT_DEADLINE_MS": str(left_ms),
        "NEUROKIT_MUTATING": "1" if job.mutating else "0",
    }


def build_http_server(
    manifest: Manifest,
    routes: BrokerRoutes,
    listener: socket.socket,
) -> BrokerHttpServer:
    """Returns the threaded server with spec 1's timeouts.

    The write timeout is the longest deadline_ms plus the 2 s grace, the
    10 s read timeout and 1 s, so it never cuts off a reply that confirms
    a change.
    """

    longest_deadline_ms = max(
        (command.deadline_ms for command in manifest.commands.values()),
        default=0,
    )
    server = BrokerHttpServer(
        ("0.0.0.0", 0), BrokerRequestHandler, bind_and_activate=False
    )
    server.routes = routes
    server.read_header_timeout = READ_HEADER_TIMEOUT_SECONDS
    server.read_timeout = READ_TIMEOUT_SECONDS
    server.write_timeout = (
        longest_deadline_ms / 1000.0
        + GRACE_SECONDS
        + READ_TIMEOUT_SECONDS
        + 1.0
    )
    # serve_broker opened the listener already, so the server binds no
    # socket of its own. Its server_address stays the dummy above, so
    # serve_start reads the real port from the listener's getsockname.
    server.socket = listener
    server.server_activate()
    return server


def read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown"."""

    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
