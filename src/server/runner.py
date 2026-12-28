"""Runs one handler and returns only after killing its process group.

A hung handler, or anything it started, cannot outlive the request.
The answer comes on file descriptor 3, and stdout and stderr are held
within one cap and logged as lines after the handler exits. Read
``run_handler`` first.
"""

import os
import select
import shutil
import signal
import tempfile
import threading
import time
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from neurokit.server.audit import JsonLog, Level

# After SIGTERM at the deadline or a stop, the handler has this long
# to exit before SIGKILL.
GRACE_SECONDS = 2.0
# A process that left the group can hold a pipe open for as long as it
# lives, so reading stops this long after the group is killed.
_DRAIN_LIMIT_SECONDS = 0.2
# Without a pidfd, each poll waits at most this long, so the round
# that follows asks waitid whether the leader exited.
_LEADER_POLL_SECONDS = 0.02
_MAX_OUTPUT_BYTES = 64 * 1024
_LINE_PIECE_BYTES = 4096
_READ_BYTES = 65536


class StopSignal(threading.Event):
    """An Event that also wakes a poll, so a cancelled call stops its runner.

    ``set`` also writes one byte to a pipe, and ``read_fd`` is the
    pipe's read end, which is never drained. A runner waiting in poll
    on a handler's pidfd and this descriptor then wakes at once.
    """

    def __init__(self) -> None:
        """Opens the pipe, with a non-blocking write end.

        ``neurokit mcp`` makes one for each call. The pipe closes once
        nothing holds the StopSignal.
        """
        super().__init__()
        self.read_fd, self._write_fd = os.pipe()
        os.set_blocking(self._write_fd, False)
        self._wrote = False
        weakref.finalize(self, os.close, self.read_fd)
        weakref.finalize(self, os.close, self._write_fd)

    def set(self) -> None:
        """Sets the event and writes the byte, once.

        ``neurokit mcp`` calls this when the client cancels the call.
        Setting it again writes no second byte.
        """
        if not self._wrote:
            self._wrote = True
            try:
                os.write(self._write_fd, b"\n")
            except OSError:
                pass
        super().set()


@dataclass(frozen=True)
class Process:
    """One program to run, with its input, its limits and its log.

    ``max_answer_bytes`` caps the bytes read from the answer pipe, plus
    one extra byte that says the program wrote more; the default 0
    leaves room for one byte, which fits the check and ready programs
    that answer nothing. ``deadline`` None means the program runs until
    it exits or stop is set.
    """

    argv: Sequence[str]
    env: Mapping[str, str]
    log: JsonLog
    stdin: bytes = b""
    max_answer_bytes: int = 0
    deadline: float | None = None  # time.monotonic() value
    stop: "StopSignal | None" = None


@dataclass(frozen=True)
class Result:
    """How the program ended, its answer, and its last stderr line.

    ``exit_code`` is -1 when a signal ended the program or it never
    started, as Go reports. ``answer`` holds at most
    ``max_answer_bytes`` plus one bytes; that extra byte is how a
    caller sees an overlong answer.
    """

    exit_code: int
    answer: bytes
    last_stderr_line: str


def run_handler(process: Process) -> Result:
    """Starts the program in its own process group and collects its answer.

    Uses os.posix_spawnp with dup2 file actions for descriptors 0 to 3
    and setpgroup. subprocess cannot put a pipe on descriptor 3 without
    preexec_fn, which is unsafe in a threaded server. The child's
    environment is this process's, then process.env, then a fresh
    TMPDIR, with later values winning. It waits in poll on a pidfd
    and on stop's descriptor, so with a pidfd it wakes at exit, at the
    deadline or at a stop without polling. At the deadline, or when stop
    is set, the group gets SIGTERM, then SIGKILL 2 s later. After any exit
    the group gets SIGKILL, and then the held output is logged. exit_code
    is -1 when a signal ended the program or it never started, as Go
    reports.

    The pidfd shows the exit without reaping the leader. The group kill
    comes first and the reap after it, because a reaped leader frees
    its PID, and a later killpg could reach a new, unrelated group with
    that number. killpg ignores ProcessLookupError, which means the
    group is already empty, as Go ignores that error.

    The spawn passes setsigdef for SIGPIPE and SIGXFSZ. CPython ignores
    both at start, and an ignored signal stays ignored across exec, so
    without this a compiled handler would get EPIPE where under Go it
    got SIGPIPE.

    os.pidfd_open needs Linux 5.3 or newer, and some supported builds
    lack it. Without one, each poll waits at most 20 ms and os.waitid
    with WNOWAIT then reports the exit. It sees the exit without
    reaping too, so the kill-before-reap order stays on both paths.

    Args:
        process: The program to run, with its input, limits and log.

    Returns:
        The exit code, the answer bytes and the last stderr line.
    """
    try:
        tmp_dir = tempfile.mkdtemp(prefix="neurokit-")
    except OSError as exc:
        return _start_failure(process.log, exc)
    try:
        return _run(process, tmp_dir)
    finally:
        # The folder goes only after the group is killed, so a handler's
        # child cannot be writing into it.
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _start_failure(log: JsonLog, exc: OSError) -> Result:
    """Logs and returns a program that never started.

    The error text stands in as the last stderr line, so a caller that
    reports that line names the start error.

    Args:
        log: The log that receives the error entry.
        exc: The OSError that stopped the start. Its text becomes the
            stderr line.

    Returns:
        A Result with exit code -1, no answer, and the error text as its
        last stderr line.
    """
    log.write_entry(Level.ERROR, "handler_start_failed", error=str(exc))
    return Result(exit_code=-1, answer=b"", last_stderr_line=str(exc))


def _kill_group(pid: int, sig: signal.Signals) -> None:
    """Signals the handler's whole group, ignoring an already-empty one.

    The group is empty once its leader is gone, which is not an error.

    Args:
        pid: The group's ID, which is the leader's PID.
        sig: The signal to send, such as SIGTERM or SIGKILL.
    """
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def _spawn(
    process: Process,
    env: Mapping[str, str],
    child_ends: tuple[int, int, int, int],
) -> int:
    """Starts the program in its own group, with the pipes on 0 to 3.

    setsigdef restores SIGPIPE and SIGXFSZ, which CPython ignores; run_handler
    says why.

    Args:
        process: The program to run. Its argv is used.
        env: The environment for the child.
        child_ends: The four pipe ends the child uses: stdin, stdout,
            stderr and the answer pipe, in that order.

    Returns:
        The child's PID.
    """
    stdin_r, stdout_w, stderr_w, answer_w = child_ends
    return os.posix_spawnp(
        process.argv[0],
        list(process.argv),
        env,
        file_actions=[
            (os.POSIX_SPAWN_DUP2, stdin_r, 0),
            (os.POSIX_SPAWN_DUP2, stdout_w, 1),
            (os.POSIX_SPAWN_DUP2, stderr_w, 2),
            (os.POSIX_SPAWN_DUP2, answer_w, 3),
        ],
        setpgroup=0,
        setsigdef={signal.SIGPIPE, signal.SIGXFSZ},
    )


def _run(process: Process, tmp_dir: str) -> Result:
    """Spawns the handler, watches it with _Watch, then logs what it left.

    The caller removes tmp_dir, not this function.

    Args:
        process: The program to run.
        tmp_dir: The private folder that the child gets as TMPDIR.

    Returns:
        The Result of the run, or of the start failure.
    """
    try:
        pipes = _open_pipes(4)
    except OSError as exc:
        return _start_failure(process.log, exc)
    (stdin_r, stdin_w), (stdout_r, stdout_w) = pipes[0], pipes[1]
    (stderr_r, stderr_w), (answer_r, answer_w) = pipes[2], pipes[3]
    env = {**os.environ, **process.env, "TMPDIR": tmp_dir}
    try:
        pid = _spawn(process, env, (stdin_r, stdout_w, stderr_w, answer_w))
    except OSError as exc:
        for pair in pipes:
            for fd in pair:
                os.close(fd)
        return _start_failure(process.log, exc)
    # The child has its own copies now, and a pipe gets EOF only once
    # every parent copy of the child's end is closed.
    for fd in (stdin_r, stdout_w, stderr_w, answer_w):
        os.close(fd)
    watch = _Watch(process, pid, stdin_w, stdout_r, stderr_r, answer_r)
    try:
        watch.watch_until_done()
    finally:
        # A failure at any point still kills the group, closes the
        # pipes and reaps the leader, as Go defers its group kill right
        # after the start.
        status = watch.reap()

    exit_code = os.waitstatus_to_exitcode(status)
    if exit_code < 0:
        exit_code = -1  # a signal ended it, as Go's ExitCode reports

    # Log in Go's order, the held lines first, then the held pipe, then
    # the count of bytes the cap could not log.
    last_stderr_line = watch.held.write_log_and_return_last_stderr(process.log)
    if watch.pipe_held:
        process.log.write_entry(
            Level.WARN,
            "handler_pipe_held",
            error="a process outside the handler's group still holds a pipe",
        )
    dropped = watch.budget.count_dropped()
    if dropped > 0:
        process.log.write_entry(
            Level.WARN, "handler_output_dropped", bytes=dropped
        )
    return Result(
        exit_code=exit_code,
        answer=bytes(watch.answer),
        last_stderr_line=last_stderr_line,
    )


def _open_pipes(count: int) -> list[tuple[int, int]]:
    """Opens count pipes, closing the ones already open if one fails.

    _run calls it with 4 for the handler's stdin, stdout, stderr and answer
    pipes. A failure partway closes the pipes already made, so no
    descriptor leaks.

    Args:
        count: The number of pipes to open.

    Returns:
        A list of (read end, write end) descriptor pairs.

    Raises:
        OSError: A pipe cannot be opened. The pipes already open are
            closed first.
    """
    pipes: list[tuple[int, int]] = []
    try:
        for _ in range(count):
            pipes.append(os.pipe())
    except OSError:
        for pair in pipes:
            for fd in pair:
                os.close(fd)
        raise
    return pipes


def _poll_readable(fds: list[int], timeout: float | None) -> set[int]:
    """Waits up to timeout seconds and returns the descriptors with events.

    poll has no 1024-descriptor limit, unlike select. A hang-up or an
    error counts as readable, so the read that follows sees the end.
    With no descriptors it waits out the whole timeout, which is how
    the fallback round waits without anything to read.

    Args:
        fds: The descriptors to watch for input.
        timeout: Seconds to wait, or None to wait without a limit.

    Returns:
        The descriptors with events, which may be empty.
    """
    poller = select.poll()
    for fd in fds:
        poller.register(fd, select.POLLIN)
    timeout_ms = None if timeout is None else timeout * 1000.0
    return {fd for fd, _ in poller.poll(timeout_ms)}


def _write_stdin(fd: int, data: bytes) -> None:
    """Writes the handler's stdin and closes the pipe, as Go's writer does.

    A write error, such as a closed read end, is ignored.

    Args:
        fd: The write end of the stdin pipe. The function closes it.
        data: The bytes to write to the handler's stdin.
    """
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
    except OSError:
        pass
    finally:
        os.close(fd)


class _Watch:
    """One running handler: its kill schedule, its pipes and its bytes.

    Read ``watch_until_done`` and ``reap`` first. ``reap`` must run even
    when the watch fails, so no descriptor or group member is left over.
    """

    def __init__(
        self,
        process: Process,
        pid: int,
        stdin_w: int,
        stdout_r: int,
        stderr_r: int,
        answer_r: int,
    ) -> None:
        """Keeps the running child and the descriptors to read from it.

        The output budget and the line splitters are made here, so both
        streams share one budget.

        Args:
            process: The program run, with its deadline, stop and log.
            pid: The handler's PID, which is also its group ID.
            stdin_w: The write end of the handler's stdin pipe.
            stdout_r: The read end of the handler's stdout pipe.
            stderr_r: The read end of the handler's stderr pipe.
            answer_r: The read end of the answer pipe on descriptor 3.
        """
        self.process = process
        self.pid = pid
        self.stdin_w = stdin_w
        self.stdout_r = stdout_r
        self.stderr_r = stderr_r
        self.answer_r = answer_r
        self.budget = _OutputBudget()
        self.held = _HeldOutput(self.budget)
        self.splitters = {
            "stdout": _LineSplitter(self.held, "stdout"),
            "stderr": _LineSplitter(self.held, "stderr"),
        }
        self.answer = bytearray()
        self.open_streams = [stdout_r, stderr_r, answer_r]
        self.signalled: float | None = None
        self.killed = False
        self.exited = False
        self.stop_seen = False
        self.drain_ends: float | None = None
        self.pipe_held = False
        self.pidfd: int | None = None
        self.stdin_thread: threading.Thread | None = None

    def watch_until_done(self) -> None:
        """Waits for the exit, a stop and pipe bytes until all are read out.

        At the deadline or a stop the group gets SIGTERM, and SIGKILL
        after the grace period. Once the leader exits, streams are read
        only until the drain limit ends.
        """
        # This thread is not waited for before the kill. Closing the
        # handler's read end by dying ends the write with EPIPE if the
        # handler never read stdin.
        self.stdin_thread = threading.Thread(
            target=_write_stdin,
            args=(self.stdin_w, self.process.stdin),
            daemon=True,
        )
        self.stdin_thread.start()
        # A build without pidfd_open, or a seccomp filter that refuses
        # it, leaves pidfd None, and the waitid path sees the exit.
        try:
            self.pidfd = os.pidfd_open(self.pid)
        except (AttributeError, OSError):
            pass
        while True:
            now = time.monotonic()
            if not self.exited:
                self._send_signals_if_due(now)
            if self.exited and not self.open_streams:
                # The leader exited and no stream is open, so another
                # poll would only wait out the drain limit.
                break
            watch = list(self.open_streams)
            if not self.exited and self.pidfd is not None:
                watch.append(self.pidfd)
            if self.process.stop is not None and not self.stop_seen:
                watch.append(self.process.stop.read_fd)
            if not watch and (self.pidfd is not None or self.exited):
                # In the fallback an empty watch is waited out by the
                # capped poll below, so the exit check still runs.
                break
            timeout = self._poll_timeout(now)
            if self.exited and timeout is not None and timeout <= 0.0:
                break
            if self.pidfd is None and not self.exited:
                # A short poll lets each round check the exit below.
                if timeout is None or timeout > _LEADER_POLL_SECONDS:
                    timeout = _LEADER_POLL_SECONDS
            ready = _poll_readable(watch, timeout)
            if (
                self.process.stop is not None
                and self.process.stop.read_fd in ready
            ):
                self.stop_seen = True
            if not self.exited and self._has_leader_exited(ready):
                self.exited = True
                # Kill before reaping, because a reaped leader frees
                # its PID, and a later killpg could reach an unrelated
                # new group.
                _kill_group(self.pid, signal.SIGKILL)
                self.killed = True
                self.drain_ends = time.monotonic() + _DRAIN_LIMIT_SECONDS
            self.read_ready_streams(ready)
        self.close_streams_after_drain()

    def _has_leader_exited(self, ready: set[int]) -> bool:
        """Tells whether the leader has exited, without reaping it.

        With a pidfd, its becoming readable is the event. Without
        one, waitid with WNOWAIT sees the exit and leaves the child
        for ``reap``.

        Args:
            ready: The descriptors that poll reported as readable.

        Returns:
            True when the leader has exited.
        """
        if self.pidfd is not None:
            return self.pidfd in ready
        waiter = os.waitid(
            os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT
        )
        return waiter is not None

    def _send_signals_if_due(self, now: float) -> None:
        """Sends the group SIGTERM at the deadline or stop, SIGKILL after.

        SIGTERM goes out once. SIGKILL follows GRACE_SECONDS later.

        Args:
            now: The current time.monotonic() value.
        """
        if self.process.stop is not None and self.process.stop.is_set():
            self.stop_seen = True
        out_of_time = (
            self.process.deadline is not None and now >= self.process.deadline
        )
        if self.signalled is None and (self.stop_seen or out_of_time):
            _kill_group(self.pid, signal.SIGTERM)
            self.signalled = now
        if (
            self.signalled is not None
            and now >= self.signalled + GRACE_SECONDS
        ):
            _kill_group(self.pid, signal.SIGKILL)
            self.killed = True

    def _poll_timeout(self, now: float) -> float | None:
        """Returns the seconds the next poll may wait, or None for forever.

        The poll wakes for the drain end, the SIGKILL or the deadline,
        whichever applies.

        Args:
            now: The current time.monotonic() value.

        Returns:
            The seconds to wait, or None when no wake-up time applies.
        """
        if self.exited and self.drain_ends is not None:
            return max(0.0, self.drain_ends - now)
        if not self.exited and self.signalled is not None:
            # Wake for the SIGKILL even if the handler is silent.
            return max(0.0, self.signalled + GRACE_SECONDS - now)
        if not self.exited and self.process.deadline is not None:
            return max(0.0, self.process.deadline - now)
        return None

    def read_ready_streams(self, ready: set[int]) -> None:
        """Reads each ready pipe once, closing it when its end is seen.

        A stream closes on end of file, on a read error, or when the
        answer reaches its cap.

        Args:
            ready: The descriptors that poll reported as ready.
        """
        for fd in list(self.open_streams):
            if fd not in ready:
                continue
            # Ask for no more of the answer than the cap leaves room
            # for, as Go's LimitReader does. Once cap plus one byte has
            # arrived the descriptor closes below, ending the answer.
            want = _READ_BYTES
            if fd == self.answer_r:
                want = min(
                    want, self.process.max_answer_bytes + 1 - len(self.answer)
                )
            try:
                chunk = os.read(fd, want) if want > 0 else b""
            except OSError:
                chunk = b""
            if chunk:
                if fd == self.answer_r:
                    room = self.process.max_answer_bytes + 1 - len(self.answer)
                    self.answer += chunk[:room]
                else:
                    name = "stdout" if fd == self.stdout_r else "stderr"
                    self.splitters[name].feed(chunk)
            if not chunk or (
                fd == self.answer_r
                and len(self.answer) >= self.process.max_answer_bytes + 1
            ):
                os.close(fd)
                self.open_streams.remove(fd)
                if fd in (self.stdout_r, self.stderr_r):
                    self.splitters[
                        "stdout" if fd == self.stdout_r else "stderr"
                    ].finish()

    def close_streams_after_drain(self) -> None:
        """Closes streams still open when the drain ended, then finishes.

        Any such stream sets pipe_held, so the run logs handler_pipe_held.
        """
        # A stream still open when the drain ended means a process
        # outside the group holds it. Close these here, and empty the
        # list, so the reap below cannot close a number a later
        # os.pipe() in another request thread has taken back.
        if self.open_streams:
            self.pipe_held = True
            for fd in self.open_streams:
                os.close(fd)
            self.open_streams.clear()
        for splitter in self.splitters.values():
            splitter.finish()

    def reap(self) -> int:
        """Kills the group, closes leftover descriptors, and reaps the leader.

        Returns the waitpid status. A failure in ``watch_until_done``
        still lands here, as Go's deferred group kill does.

        Returns:
            The status from os.waitpid, which run decodes to an exit code.
        """
        if not self.killed:
            _kill_group(self.pid, signal.SIGKILL)
        leftover = list(self.open_streams)
        if self.pidfd is not None:
            leftover.append(self.pidfd)
        if self.stdin_thread is None:
            leftover.append(self.stdin_w)  # no thread took it over
        for fd in leftover:
            try:
                os.close(fd)
            except OSError:
                pass
        if self.stdin_thread is not None:
            self.stdin_thread.join(timeout=5.0)
        _, status = os.waitpid(self.pid, 0)
        return status


class _LineSplitter:
    """Cuts stream bytes into pieces as Go's bufio.Reader does.

    A piece ends at a newline or after 4096 bytes, so a 100 KiB line
    with no newline arrives as 25 pieces and spends the output budget
    piece by piece, as in Go.
    """

    def __init__(self, held: "_HeldOutput", name: str) -> None:
        """Starts with no bytes held back.

        Bytes after the last newline wait here until more arrive or
        finish is called.

        Args:
            held: The _HeldOutput that receives the pieces.
            name: The stream the pieces come from, stdout or stderr.
        """
        self._held = held
        self._name = name
        self._leftover = b""

    def feed(self, chunk: bytes) -> None:
        """Splits chunk into pieces and passes each to the _HeldOutput.

        A partial line stays held until more bytes or finish arrive.

        Args:
            chunk: The bytes just read from the pipe.
        """
        data = self._leftover + chunk
        while data:
            index = data.find(b"\n")
            if index != -1 and index < _LINE_PIECE_BYTES:
                piece, data = data[: index + 1], data[index + 1 :]
                self._held.add_piece(self._name, piece, True)
            elif len(data) >= _LINE_PIECE_BYTES:
                piece, data = (
                    data[:_LINE_PIECE_BYTES],
                    data[_LINE_PIECE_BYTES:],
                )
                self._held.add_piece(self._name, piece, False)
            else:
                break
        self._leftover = data

    def finish(self) -> None:
        """Ends the open line when the stream closed without a newline.

        feed holds back a partial last line. read_ready_streams and
        close_streams_after_drain call this when a stream ends, so that line
        is still logged.
        """
        if self._leftover:
            self._held.add_piece(self._name, self._leftover, True)
            self._leftover = b""


class _HeldOutput:
    """The stdout and stderr lines of one run, held until the handler exits.

    Lines keep their arrival order across both streams. It holds at most
    the shared budget, so a handler that prints a large file holds no
    more memory than that.
    """

    def __init__(self, budget: "_OutputBudget") -> None:
        """Starts empty; each piece with text spends the shared budget.

        Nothing is logged until write_log_and_return_last_stderr runs.

        Args:
            budget: The _OutputBudget that every piece with text spends from.
        """
        self._budget = budget
        self._lines: list[tuple[str, bytes]] = []
        self._open: dict[str, bytearray] = {}
        self._last_stderr_piece: bytes = b""

    def add_piece(self, name: str, piece: bytes, ends_line: bool) -> None:
        """Adds one read piece to the stream's held output.

        A piece with no text left once its trailing CR and LF bytes are
        trimmed is skipped, except that a newline coming right after a
        4096-byte piece closes that piece as its own line. Any other piece
        spends its full length, the newline included.

        For stderr it also keeps the last piece that holds text, whether
        that piece was kept or dropped. That is Go's ``lastLine``: at
        most 4096 bytes, not a whole joined line.

        Args:
            name: The stream the piece came from, stdout or stderr.
            piece: The bytes of one piece, up to _LINE_PIECE_BYTES long.
            ends_line: True when the piece ends a line, False when it was
                cut at the piece limit.
        """
        text = piece.rstrip(b"\r\n")
        if text == b"":
            if ends_line and self._open.get(name):
                # Go's reader stops a line at 4096 bytes, so this newline
                # begins a line of its own and the full piece before it
                # stands as one line.
                self._lines.append((name, bytes(self._open[name])))
                del self._open[name]
            return
        if name == "stderr":
            self._last_stderr_piece = text
        line = self._open.setdefault(name, bytearray())
        if self._budget.try_spend_bytes(len(piece)):
            line.extend(piece)
            if ends_line:
                self._lines.append((name, bytes(line)))
                del self._open[name]
        elif line:
            # A dropped piece ends this line, so the kept start is
            # logged as it is and the rest of the line is only counted,
            # as Go's piece-by-piece logging does.
            self._lines.append((name, bytes(line)))
            del self._open[name]

    def write_log_and_return_last_stderr(self, log: JsonLog) -> str:
        """Logs held lines as handler_output; returns the last stderr piece.

        add_piece records that piece even when the output budget then
        drops it, so the last stderr line is the same text as Go's
        after 64 KiB of output. A failing program's
        reason usually comes last.

        Args:
            log: The log that receives each held line as handler_output.

        Returns:
            The last stderr piece as text, decoded as UTF-8 with invalid
            bytes replaced. It is empty when no stderr piece arrived.
        """
        for name, line in self._lines:
            for start in range(0, len(line), _LINE_PIECE_BYTES):
                piece = line[start : start + _LINE_PIECE_BYTES].rstrip(b"\r\n")
                if piece:
                    log.write_entry(
                        Level.INFO,
                        "handler_output",
                        stream=name,
                        line=piece.decode("utf-8", errors="replace"),
                    )
        for name, line in self._open.items():
            piece = bytes(line).rstrip(b"\r\n")
            if piece:
                log.write_entry(
                    Level.INFO,
                    "handler_output",
                    stream=name,
                    line=piece.decode("utf-8", errors="replace"),
                )
        return self._last_stderr_piece.decode("utf-8", errors="replace")


class _OutputBudget:
    """The stdout and stderr bytes one run may still log, shared by both.

    _HeldOutput spends from it for each piece. _Watch makes one per run,
    and _run logs its dropped count after the handler exits.
    """

    def __init__(self, limit: int = _MAX_OUTPUT_BYTES) -> None:
        """Starts with limit bytes left and none dropped.

        The lock guards the counts, which both streams share.

        Args:
            limit: The most output bytes one run may log. The default is
                64 KiB.
        """
        self._left = limit
        self._dropped = 0
        self._lock = threading.Lock()

    def try_spend_bytes(self, count: int) -> bool:
        """Spends count output bytes from the shared budget, if they fit.

        Returns True and spends count while the budget lasts. A count
        that pushes past it is dropped whole, counted by
        ``count_dropped``, and every later call returns False too, as
        in Go.

        Args:
            count: The number of bytes to spend.

        Returns:
            True when count fit the budget, False when it was dropped.
        """
        with self._lock:
            self._left -= count
            if self._left >= 0:
                return True
            self._dropped += count
            return False

    def count_dropped(self) -> int:
        """Returns the bytes not logged, for handler_output_dropped.

        The total counts every byte the budget refused, including bytes
        in later pieces.

        Returns:
            The number of bytes that try_spend_bytes dropped.
        """
        with self._lock:
            return self._dropped
