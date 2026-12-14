"""Tests for the operator commands, with a fake compose project.

The fake answers each compose call as a test sets it, including a
non-zero exit and a failed ssh connection. No docker or ssh runs.
"""

import io
import json

import pytest

from neurokit import restart
from neurokit.auth import command as auth
from neurokit.cli.main import run_host_command
from neurokit.cli.transport import AppEntry, TransportError, compose_argv

_APP = AppEntry(ssh="myserver", compose_project="ai", service="gateway")
_CONFIG = json.dumps({"services": {"gateway": {"depends_on": {"mcp": {}}}}})
# A gateway that waits for a one-shot job, such as one that makes its
# model key, to finish.
_CONFIG_WITH_ONE_SHOT_JOB = json.dumps(
    {
        "services": {
            "gateway": {
                "depends_on": {
                    "mcp": {"condition": "service_started"},
                    "key-init": {
                        "condition": "service_completed_successfully"
                    },
                }
            }
        }
    }
)
_CONNECTED = json.dumps({"connected_as": "notes#1", "servers": ["Home"]})
_UNCONNECTED = json.dumps({"connected_as": None, "servers": []})
_OLDER_COMPOSE_PS = json.dumps(
    [
        {"Service": "gateway", "State": "running"},
        {"Service": "mcp", "State": "running"},
    ]
)


def _make_ps_line(service: str, state: str, exit_code: int = 0) -> str:
    """One line of ``compose ps --format json`` for service."""
    return json.dumps(
        {"Service": service, "State": state, "ExitCode": exit_code}
    )


class _FakeCompose:
    """A compose project whose answers each test sets; it records calls.

    ``codes`` maps a call's first word to its exit code, and ``lines``
    maps it to its output lines or a TransportError to raise. ``runs``
    keeps each ``run`` call with its terminal flag.
    """

    def __init__(self, codes=None, lines=None) -> None:
        """Keeps the answers; unset calls exit 0 with no output."""
        self.calls: list[list[str]] = []
        self.runs: list[tuple[list[str], bool]] = []
        self._codes = codes or {}
        self._lines = lines or {}

    def run(self, words, tty=False) -> int:
        """Records the call and returns its set exit code."""
        self.calls.append(list(words))
        self.runs.append((list(words), tty))
        return self._codes.get(words[0], 0)

    def read_output_lines(self, words) -> list[str]:
        """Records the call and returns or raises its set answer."""
        self.calls.append(list(words))
        answer = self._lines.get(words[0], [])
        if isinstance(answer, TransportError):
            raise answer
        return answer


class _Clock:
    """A clock that moves only when the command sleeps."""

    def __init__(self) -> None:
        """Starts at 0 s."""
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        """Moves the clock forward by seconds."""
        self.now += seconds

    def read_seconds(self) -> float:
        """Returns the current time in seconds."""
        return self.now


_RUN_ON_HOST = {"auth": auth.run_on_host, "restart": restart.run_on_host}


def _run(command, args, compose, clock=None) -> int:
    """Runs auth or restart on the fake and returns its exit code."""
    clock = clock or _Clock()
    return _RUN_ON_HOST[command](
        args,
        _APP,
        compose,
        io.StringIO(),
        io.StringIO(),
        clock.sleep,
        clock.read_seconds,
    )


@pytest.mark.parametrize(
    ("forward_code", "running", "expected_code", "restarts"),
    [
        pytest.param(1, ["abc"], 1, False, id="forward-fails"),
        pytest.param(0, [], 0, False, id="gateway-stopped"),
        pytest.param(0, ["abc"], 0, True, id="gateway-running"),
    ],
)
def test_auth_forwards_then_restarts_running_gateway(
    forward_code, running, expected_code, restarts
) -> None:
    """Auth forwards its words, then restarts only after a success.

    A restart after a refused change drops every chat for nothing, and
    a missed restart leaves the bot on the old places and people.
    """
    compose = _FakeCompose(
        codes={"run": forward_code},
        lines={"ps": running, "run": [_CONNECTED]},
    )

    code = _run("auth", ["grant", "alice"], compose)

    assert compose.calls[0][-4:] == ["neurokit", "auth", "grant", "alice"]
    assert code == expected_code
    assert (["restart", "gateway"] in compose.calls) is restarts


def test_auth_forward_gets_ssh_terminal() -> None:
    """Auth runs the image's command with a terminal, which ssh gives as -t.

    The image's auth asks its questions at a terminal and refuses
    without one, so every auth command on an ssh app would fail.
    """
    compose = _FakeCompose()

    _run("auth", ["place"], compose)

    words, tty = compose.runs[0]
    assert words[-3:] == ["neurokit", "auth", "place"]
    assert compose_argv(_APP, words, tty)[:2] == ["ssh", "-t"]


@pytest.mark.parametrize(
    ("command", "args"),
    [
        pytest.param("restart", [], id="restart"),
        pytest.param("auth", ["grant", "alice"], id="auth-grant"),
    ],
)
def test_restart_fails_when_compose_restart_fails(command, args) -> None:
    """A failed compose restart exits 1, though the old log says connected.

    The gateway keeps its old log when the restart fails, so a poll
    would read the last start's Connected as line. Restart, and auth
    after a change, would then report a restart that never happened.
    """
    compose = _FakeCompose(
        codes={"restart": 1},
        lines={"ps": ["abc"], "run": [_CONNECTED]},
    )

    assert _run(command, args, compose) == 1


def test_host_commands_reach_image_through_run() -> None:
    """Status, logs and restart run the image's neurokit in a new container.

    compose exec runs in the gateway's existing container and skips the
    image's entrypoint, the script that runs first. When that script
    loads the bot token from a file, a command run by exec gets no
    token, so status and restart never see the bot connected.
    """
    compose = _FakeCompose(
        lines={
            "config": [_CONFIG],
            "ps": [_OLDER_COMPOSE_PS],
            "run": [_CONNECTED],
        }
    )
    out = io.StringIO()

    run_host_command("status", [], _APP, compose, out, io.StringIO())
    run_host_command("logs", ["-n", "5"], _APP, compose, out, io.StringIO())
    _run("restart", [], compose)

    image_calls = [call[:2] for call in compose.calls if "neurokit" in call]
    assert image_calls == [["run", "--rm"]] * 3


def test_restart_gives_up_after_time_limit() -> None:
    """Restart exits 1 once 120 s pass with no Connected as line.

    A restart that waits forever hangs the operator's terminal and
    every auth command after it.
    """
    compose = _FakeCompose(lines={"run": [_UNCONNECTED]})
    clock = _Clock()

    code = _run("restart", [], compose, clock)

    assert code == 1
    assert 120 <= clock.now < 130


@pytest.mark.parametrize(
    ("lines", "expected_code"),
    [
        pytest.param(
            {
                "config": [_CONFIG],
                "ps": [
                    _make_ps_line("gateway", "running"),
                    _make_ps_line("mcp", "running"),
                ],
                "run": [_CONNECTED],
            },
            0,
            id="all-up",
        ),
        pytest.param(
            {
                "config": [_CONFIG],
                "ps": [_OLDER_COMPOSE_PS],
                "run": [_CONNECTED],
            },
            0,
            id="older-compose-array",
        ),
        pytest.param(
            {
                "config": [_CONFIG],
                "ps": [
                    _make_ps_line("gateway", "running"),
                    _make_ps_line("mcp", "exited"),
                ],
                "run": [_CONNECTED],
            },
            1,
            id="tool-server-down",
        ),
        pytest.param(
            {
                "config": [_CONFIG_WITH_ONE_SHOT_JOB],
                "ps": [
                    _make_ps_line("gateway", "running"),
                    _make_ps_line("mcp", "running"),
                    _make_ps_line("key-init", "exited", 0),
                ],
                "run": [_CONNECTED],
            },
            0,
            id="one-shot-job-completed",
        ),
        pytest.param(
            {
                "config": [_CONFIG],
                "ps": [
                    _make_ps_line("gateway", "running"),
                    _make_ps_line("mcp", "running"),
                ],
                "run": [_UNCONNECTED],
            },
            1,
            id="not-connected",
        ),
        pytest.param(
            {"config": TransportError("ssh exited 255: no route")},
            1,
            id="ssh-fails",
        ),
    ],
)
def test_status_exits_zero_only_when_healthy(lines, expected_code) -> None:
    """Status exits 0 only when every service runs and the bot signed in.

    Scripts and the operator read the exit code. A 0 for a stopped
    tool server, no sign-in or no host would report a bot that cannot
    answer as healthy, and a 1 for a healthy app hides real outages.
    Older compose prints ``ps`` as one JSON array, which must read the
    same as the newer one object per line. A one-shot job the gateway
    waits on stops once it is done, so its clean exit counts as up.
    """
    compose = _FakeCompose(lines=lines)

    code = run_host_command(
        "status", [], _APP, compose, io.StringIO(), io.StringIO()
    )

    assert code == expected_code
