"""Runner cases shared with the Go broker's ``internal/runner/runner_test.go``.

The cases cover the process group, the answer pipe, and the shared output
cap.
"""

import errno
import gc
import io
import json
import os
import tempfile
import time
from pathlib import Path

from neurokit.server.audit import JsonLog
from neurokit.server.runner import Process, StopSignal, run_handler

MAX_ANSWER_BYTES = 100


def run_script(tmp_path, script, deadline=None, env=None):
    """Runs one shell script as the handler and returns what the run left."""
    pid_file = tmp_path / "pid"
    buffer = io.StringIO()
    result = run_handler(
        Process(
            argv=["sh", "-c", script],
            env={"PID_FILE": str(pid_file), **(env or {})},
            log=JsonLog(buffer),
            stdin=b'{"query":"abc"}',
            max_answer_bytes=MAX_ANSWER_BYTES,
            deadline=deadline,
        )
    )
    return result, pid_file, buffer.getvalue()


def read_pid(pid_file):
    """Returns the process ID the script saved."""
    return int(Path(pid_file).read_text().strip())


def is_running(pid):
    """Tells whether the process lives; a killed zombie does not."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return False
    state = stat.rpartition(b")")[2].split()[0]
    return state != b"Z"


def wait_for_exit(pid, limit=1.0):
    """Waits for the process to end; SIGKILL takes a moment."""
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if not is_running(pid):
            return True
        time.sleep(0.01)
    return False


def log_entries(text, msg):
    """Returns the captured log entries whose msg is the one asked for."""
    entries = []
    for line in text.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("msg") == msg:
            entries.append(entry)
    return entries


class TestRunHandler:
    """The runner starts and kills processes through Python calls.

    Those calls differ from Go's, which makes the runner the riskiest
    part of the port.
    """

    def test_stdout_noise_keeps_answer_and_logs(self, tmp_path):
        """Noise on stdout stays out of the answer and lands in the log.

        Handlers print progress freely, and a reply mixed with that
        text would make every call fail or crash the decoder. The run
        still ends 0, with the noise logged as one stdout entry.
        """
        result, _, text = run_script(
            tmp_path, 'echo "progress: working"; cat >&3'
        )
        assert result.answer == b'{"query":"abc"}'
        assert result.exit_code == 0
        output = log_entries(text, "handler_output")
        assert len(output) == 1
        assert output[0]["stream"] == "stdout"
        assert output[0]["line"] == "progress: working"

    def test_deadline_kills_group_after_grace_period(self, tmp_path):
        """The group dies after the grace period and reports exit -1.

        The handler ignores SIGTERM, so only the kill after the grace
        period ends it, and its child must die with it. A child left
        running could still write after the caller was told the change
        was not sent.
        """
        start = time.monotonic()
        result, pid_file, _ = run_script(
            tmp_path,
            "trap '' TERM\nsleep 30 &\necho $! >\"$PID_FILE\"\nwait",
            deadline=time.monotonic() + 0.1,
        )
        elapsed = time.monotonic() - start
        assert 2.0 < elapsed < 3.0
        assert result.exit_code == -1
        assert wait_for_exit(read_pid(pid_file)), (
            "the handler's child still runs"
        )

    def test_run_handler_waits_after_streams_close(
        self, tmp_path, monkeypatch
    ):
        """The watch keeps waiting on the leader after its streams close.

        With no os.pidfd_open, stream EOFs alone ended the watch, so a
        handler still running was killed and reported -1 instead of the
        exit code it reached.
        """
        monkeypatch.delattr(os, "pidfd_open", raising=False)
        result, _, _ = run_script(
            tmp_path,
            'echo \'{"result":"ok"}\' >&3; exec >&- 2>&- 3>&-; '
            "sleep 1; exit 3",
        )
        assert result.answer == b'{"result":"ok"}\n'
        assert result.exit_code == 3

    def test_run_handler_ends_when_leader_exits(self, tmp_path, monkeypatch):
        """The run ends when the leader exits, while a child holds pipes.

        With no os.pidfd_open only os.waitid can see that exit. If it
        missed the exit, the run would never end, since the child holds
        the pipes open and only the exit ends the watch.
        """
        monkeypatch.delattr(os, "pidfd_open", raising=False)
        start = time.monotonic()
        result, _, _ = run_script(
            tmp_path, '(sleep 3 &); echo \'{"result":"ok"}\' >&3'
        )
        assert time.monotonic() - start < 1.5
        assert result.exit_code == 0
        assert result.answer == b'{"result":"ok"}\n'

    def test_run_handler_survives_refused_pidfd_open(
        self, tmp_path, monkeypatch
    ):
        """A pidfd_open refused with OSError still gives the handler's answer.

        A seccomp filter in a container can refuse pidfd_open on a kernel
        that has it, and every call there would fail if the runner did
        not fall back to waitid.
        """

        def refuse_pidfd_open(pid):
            """Stands for a pidfd_open that a seccomp filter refuses."""
            raise OSError(errno.ENOSYS, "Function not implemented")

        monkeypatch.setattr(os, "pidfd_open", refuse_pidfd_open, raising=False)
        result, _, _ = run_script(tmp_path, 'echo \'{"result":"ok"}\' >&3')
        assert result.exit_code == 0
        assert result.answer == b'{"result":"ok"}\n'

    def test_run_handler_removes_handler_tmp_dir(self, tmp_path):
        """The folder a handler's private files go in is gone after the run.

        Handlers are told to write scratch files there, and a server that
        ran all day would fill the disk with one folder per call.
        """
        result, _, _ = run_script(
            tmp_path, 'touch "$TMPDIR/scratch"; printf \'"%s"\' "$TMPDIR" >&3'
        )
        tmp_dir = json.loads(result.answer)
        assert tmp_dir.startswith(tempfile.gettempdir() + "/")
        assert not Path(tmp_dir).exists()

    def test_leftover_child_killed_answer_trusted(self, tmp_path):
        """A child outliving a clean handler exit gets killed, answer used.

        A leftover child that kept writing would keep the answer pipe
        open and stall the next part of the request.
        """
        start = time.monotonic()
        result, pid_file, text = run_script(
            tmp_path,
            'sleep 30 &\necho $! >"$PID_FILE"\necho \'{"result":1}\' >&3',
        )
        assert time.monotonic() - start < 1.0
        assert result.answer == b'{"result":1}\n'
        assert not log_entries(text, "handler_pipe_held")
        assert wait_for_exit(read_pid(pid_file)), (
            "the leftover child still runs"
        )

    def test_pipe_holder_is_logged_not_awaited(self, tmp_path):
        """A held pipe ends the watch at once and logs one warning.

        The run ends in under a second with its answer, the daemon
        still runs, and one ``handler_pipe_held`` entry records the
        hold, so a stray process cannot tie up a handler slot.
        """
        start = time.monotonic()
        result, pid_file, text = run_script(
            tmp_path,
            "setsid sh -c 'echo $$ >\"$PID_FILE\"; exec sleep 5' &\n"
            'while [ ! -s "$PID_FILE" ]; do sleep 0.01; done\n'
            "echo '{\"result\":1}' >&3",
        )
        daemon = read_pid(pid_file)
        try:
            assert time.monotonic() - start < 1.0
            assert result.answer == b'{"result":1}\n'
            assert is_running(daemon), "the daemon ended, so no pipe was held"
            assert len(log_entries(text, "handler_pipe_held")) == 1
        finally:
            try:
                os.kill(daemon, 9)
            except ProcessLookupError:
                pass

    def test_last_stderr_line_kept_after_cap(self, tmp_path):
        """The last stderr line survives output far past the cap.

        A caller names that line as the reason a program failed, and
        Go keeps only the last 4096-byte piece of a flooded stream, so
        the reason has to be the last piece rather than a whole line.
        """
        result, _, _ = run_script(
            tmp_path,
            """yes "$(printf '%099d' 0)" | head -n 2000 >&2
            echo 'last error' >&2""",
        )
        assert result.last_stderr_line == "last error"

    def test_run_handler_full_line_precedes_stderr(self, tmp_path):
        """A full 4096-byte stdout line precedes a later stderr line.

        Go's reader stops a line at 4096 bytes, and the newline after a
        full piece closes that piece as one line of its own. If it did
        not, a later stderr line would be logged before the full stdout
        line, and a log reader expects lines in arrival order.
        """
        _, _, text = run_script(
            tmp_path,
            'awk \'BEGIN{for(i=0;i<4096;i++)printf "x"; print ""}\'; '
            "echo second >&2",
        )
        logged = [
            (entry["stream"], entry["line"])
            for entry in log_entries(text, "handler_output")
        ]
        assert logged == [("stdout", "x" * 4096), ("stderr", "second")]


class TestStopSignal:
    """The StopSignal that ``neurokit mcp`` makes for each call."""

    def test_pipe_closes_once_signal_is_dropped(self):
        """Dropping a StopSignal closes both ends of its pipe.

        ``neurokit mcp`` makes one for each call, so a pipe left open
        would use up the server's file descriptors after enough calls.
        """
        # Collect now, so no collection closes another test's leaked
        # file between the two snapshots.
        gc.collect()
        open_before = set(os.listdir("/proc/self/fd"))
        stop = StopSignal()

        del stop

        assert set(os.listdir("/proc/self/fd")) == open_before
