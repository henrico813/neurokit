"""``python -m neurokit.cli.serve``: start one broker, stop it cleanly.

Read ``serve_broker`` first. It loads the manifest, refuses PID 1, runs
the check program, listens, and serves ``BrokerRoutes`` until SIGTERM or
an interrupt. This module joins the routes to the handler runner, so
neither imports the other. Its messages keep the 1.x name
``neurokit serve``, which the parity goldens record.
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

from neurokit.cli.flags import FlagError, FlagParser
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

_DEFAULT_LISTEN = "0.0.0.0:8080"
READ_HEADER_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 10.0
_READY_LIMIT_SECONDS = 1.0


def run_serve_command(args: Sequence[str]) -> int:
    """Parses the flags, serves, and returns the exit code.

    Returns 2 after ``usage: neurokit serve [--listen <host:port>]
    <manifest>``, 1 after ``neurokit serve: <reason>``, and 0 after a
    clean stop. Signal handlers for SIGTERM and SIGINT set one StopSignal
    in the main thread, and the server runs in a worker thread.

    Args:
        args: The flags and manifest path to parse.

    Returns:
        The exit code: 0, 1 or 2, as the summary above describes.
    """
    parser = FlagParser("neurokit serve")
    parser.add_argument("--listen", default=_DEFAULT_LISTEN)
    parser.add_argument("manifest")
    try:
        flags = parser.parse_args(list(args))
    except FlagError:
        print(
            "usage: neurokit serve [--listen <host:port>] <manifest>",
            file=sys.stderr,
        )
        return 2
    stop = StopSignal()

    def handle_signal(signum: int, frame: object) -> None:
        """Sets stop when SIGTERM or SIGINT arrives.

        The main thread waits on stop, then shuts the server down.

        Args:
            signum: The signal number that arrived.
            frame: The stack frame, which the handler does not use.
        """
        stop.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    log = JsonLog(sys.stderr)
    address = flags.listen

    def listen() -> socket.socket:
        """Opens the listening socket on the chosen address.

        serve_broker calls this once the start checks pass.

        Returns:
            The socket that listens on the chosen address.
        """
        sock = open_listen_socket(address)
        return sock

    try:
        serve_broker(stop, Path(flags.manifest), listen, log)
    except ServeError as exc:
        print("neurokit serve:", exc, file=sys.stderr)
        return 1
    return 0


def open_listen_socket(address: str) -> socket.socket:
    """Opens a listening TCP socket on host:port.

    An empty host, as in ``:8080``, listens on every address, so a
    broker in a container can be reached. An IPv6 host goes in
    brackets, as in ``[::1]:8080``.

    Args:
        address: The host and port, such as ``:8080`` or ``[::1]:8080``.

    Returns:
        A listening TCP socket on the chosen address.
    """
    host, _, port = address.rpartition(":")
    host = host.removeprefix("[").removesuffix("]")
    if not host:
        host = "::" if socket.has_dualstack_ipv6() else "0.0.0.0"
    infos = socket.getaddrinfo(
        host, port or None, 0, socket.SOCK_STREAM, 0, socket.AI_PASSIVE
    )
    family, _, _, _, sockaddr = infos[0]
    dualstack = sockaddr[0] == "::" and socket.has_dualstack_ipv6()
    return socket.create_server(
        sockaddr,
        family=family,
        backlog=socket.SOMAXCONN,
        dualstack_ipv6=dualstack,
    )


def serve_broker(
    stop: StopSignal,
    manifest_path: Path,
    listen: Callable[[], socket.socket],
    log: JsonLog,
    options: BrokerOptions = BrokerOptions(),
) -> None:
    """Serves until stop is set, then returns once every reply is written.

    The start checks run in this order: the manifest file, PID 1, the
    check program, and the listen call when it fails with OSError. After
    stop it waits at most ``GRACE_SECONDS`` plus 1 s for running handlers,
    then logs serve_stop_cut_short if any still run.

    Args:
        stop: The signal state that ends serving when set.
        manifest_path: The manifest file to load and validate.
        listen: Opens the listening socket once the start checks pass.
        log: Where the serve log entries are written.
        options: Settings for the broker routes.

    Raises:
        ServeError: When the manifest is invalid, the process runs as
            PID 1, or the listen call fails.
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
    handlers = _HandlerRunner(manifest_path, manifest, stop, log)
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
        version=_read_version(),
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
    server = _build_http_server(manifest, routes, listener)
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

    An IPv6 host goes in brackets, as in ``[::]:8080``.

    Args:
        sockname: The address tuple that ``getsockname`` returns.

    Returns:
        The host and port as one text value.
    """
    host, port = sockname[0], sockname[1]
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


class _ResponseCounter:
    """Counts requests from routing until their reply is flushed.

    serve_broker waits on this count at stop, so a request still reading
    its body or waiting for a slot counts too.
    """

    def __init__(self) -> None:
        """Starts with no request in flight.

        The lock guards the count, since requests run on several threads.
        """
        self.active = 0
        self._lock = threading.Lock()

    def started(self) -> None:
        """Counts one more request in flight.

        The routes call this when a request enters routing.
        """
        with self._lock:
            self.active += 1

    def finished(self) -> None:
        """Ends one request after its reply is flushed.

        A request that is never finished keeps serve_broker waiting until
        its grace time ends, then logs serve_stop_cut_short.
        """
        with self._lock:
            self.active -= 1


class ServeError(Exception):
    """One line on why serve cannot start, or why the broker is not ready.

    Before the broker listens, serve prints this and exits 1. After it
    listens, a health check turns it into the not-ready reason.
    """


class _HandlerRunner:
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

        Args:
            manifest_path: The manifest file, passed to each handler.
            manifest: The parsed manifest, which names the handler program
                and the ready program.
            stop: The signal state that ends every running handler.
            log: Where each run writes its log entries.
        """
        self._manifest_path = manifest_path
        self._manifest = manifest
        self._stop = stop
        self._log = log

    def run_job(self, job: Job) -> RunResult:
        """Runs one handler and returns its exit code and answer.

        BrokerRoutes calls this for each job it accepts.

        Args:
            job: The request to run, with its stdin and deadline.

        Returns:
            The handler's exit code and answer.
        """
        result = run_handler(
            Process(
                argv=self._manifest.program,
                env=_build_handler_env(job, self._manifest_path),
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

        Returns:
            The failure text from the ready program, or None when the
            broker is ready or the manifest names no ready program.
        """
        if not self._manifest.ready:
            return None
        try:
            self.run_check_program(
                "ready",
                self._manifest.ready,
                time.monotonic() + _READY_LIMIT_SECONDS,
            )
        except ServeError as exc:
            return str(exc)
        return None

    def run_check_program(
        self, name: str, argv: Sequence[str], deadline: float | None
    ) -> None:
        """Runs a check or ready program the way handlers run.

        serve_broker runs the check program before it listens, and
        find_not_ready_reason runs the ready program for each health check.

        Args:
            name: The label used in log entries and error messages, such
                as ``check``.
            argv: The program and its arguments, from the manifest.
            deadline: The time.monotonic value to finish by, or None when
                the program has no limit.

        Raises:
            ServeError: With ``<name> failed: <last stderr line>``, or
                ``<name> exited <n> with nothing on stderr``, when the
                program exits with a non-zero code.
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


def _build_handler_env(job: Job, manifest_path: Path) -> dict[str, str]:
    """Returns the NEUROKIT_ variables for one handler run.

    Spec 1 sets NEUROKIT_MANIFEST, NEUROKIT_COMMAND, NEUROKIT_REQUEST_ID,
    NEUROKIT_DEADLINE_MS, the time left when the handler starts, and
    NEUROKIT_MUTATING, "0" or "1".

    Args:
        job: The request that the handler run serves.
        manifest_path: The manifest file path, passed to the handler.

    Returns:
        The variables for the handler's environment.
    """
    left_ms = int((job.deadline - time.monotonic()) * 1000)
    return {
        "NEUROKIT_MANIFEST": str(manifest_path),
        "NEUROKIT_COMMAND": job.command,
        "NEUROKIT_REQUEST_ID": job.request_id,
        "NEUROKIT_DEADLINE_MS": str(left_ms),
        "NEUROKIT_MUTATING": "1" if job.mutating else "0",
    }


def _build_http_server(
    manifest: Manifest,
    routes: BrokerRoutes,
    listener: socket.socket,
) -> BrokerHttpServer:
    """Returns the threaded server with spec 1's timeouts.

    The write timeout is the longest deadline_ms plus the 2 s grace, the
    10 s read timeout and 1 s, so it never cuts off a reply that confirms
    a change.

    Args:
        manifest: The manifest whose commands set the longest deadline.
        routes: The routes that answer each request.
        listener: The socket that serve_broker already opened.

    Returns:
        The server, which uses the listener and no socket of its own.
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


def _read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown".

    serve_broker writes this version in its serve_start log entry.

    Returns:
        The version text, or ``unknown`` when the package is not installed.
    """
    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


if __name__ == "__main__":
    sys.exit(run_serve_command(sys.argv[1:]))
