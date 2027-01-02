"""Tests for ``neurokit mcp`` and ``call_server_command``.

Most tests start the server from this source copy as a real process and
call it over HTTP, as the NeuroKit plugin would from another container.
"""

import asyncio
import hashlib
import io
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from fastmcp import Client

from neurokit.answer import Fail
from neurokit.app.calls import REQUEST_META_KEY, Request
from neurokit.app.config import ToolRef
from neurokit.app.server_calls import call_server_command, load_server_tool
from neurokit.app.state import StateStore
from neurokit.mcp import run_mcp_command
from neurokit.server.runner import GRACE_SECONDS
from neurokit.tools import build_tools_file, load_tool

SAMPLE_TOOLS = Path(__file__).parent / "sample_tools"
TOKEN = "test-token-not-a-secret"
REQUEST = Request(
    person="person-1",
    app="tv-app",
    platform="discord",
    conversation="chat-1",
    way_in="chat",
)
TV_TOOL = '''
import os
import time
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from neurokit import VERIFIED, Done, Tool

tool = Tool("tv", max_handlers=2)


@tool.command(
    title="Read the environment",
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def read_env() -> dict:
    """Returns the key, and whether the token shows here or in the server."""
    try:
        server_env = Path(f"/proc/{os.getppid()}/environ").read_bytes()
    except OSError:
        server_env = b""
    return {
        "key": os.environ.get("TV_KEY"),
        "token_seen": "TV_SERVER_TOKEN" in os.environ
        or b"TV_SERVER_TOKEN=" in server_env,
    }


@tool.command(
    title="Set the volume",
    mutating=True,
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def set_volume(level: Annotated[int, Field(ge=0, le=100)]) -> Done:
    """Pretends to set the volume."""
    return Done({"level": level}, write=VERIFIED)


@tool.command(
    title="Hang",
    lock="write",
    deadline_ms=10_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def hang(pid_file: Annotated[str, Field(max_length=500)]) -> str:
    """Writes its process ID to pid_file, then sleeps past any deadline."""
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(60)
    return "woke"


@tool.command(
    title="Change slowly",
    mutating=True,
    deadline_ms=10_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def change_slowly(pid_file: Annotated[str, Field(max_length=500)]) -> Done:
    """Writes its process ID to pid_file, then sleeps past any deadline."""
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(60)
    return Done("woke", write=VERIFIED)


@tool.command(
    title="Tune a channel",
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def tune(
    source: Literal["hdmi", "air"] = "hdmi",
    label: Annotated[str, Field(max_length=20)] | None = None,
) -> dict:
    """Returns the chosen source and label."""
    return {"source": source, "label": label}
'''
APPROVAL_TOOL = '''
from neurokit import Tool

tool = Tool("lights", max_handlers=1)


@tool.command(
    title="Dim the lights",
    mutating=True,
    approval=True,
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def dim() -> str:
    """Dims the lights."""
    return "dimmed"
'''
WHO_TOOL = '''
from neurokit import Call, Tool

tool = Tool("who", max_handlers=1)


@tool.command(
    title="Say who asked",
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def who_asked(call: Call) -> dict:
    """Returns the person and app the call runs as."""
    return {"person": call.person, "app": call.app}
'''


def _find_free_port() -> int:
    """A local port that no server listens on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for_port(
    port: int, process: subprocess.Popen, log_path: Path
) -> None:
    """Returns once port takes connections; fails if the server exits.

    The failure message holds the server's stderr from log_path, since CI
    shows no other trace of why the server stopped.
    """
    give_up = time.monotonic() + 15
    while time.monotonic() < give_up:
        if process.poll() is not None:
            pytest.fail(
                f"neurokit mcp exited with {process.returncode}:\n"
                + log_path.read_text(errors="replace")
            )
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    pytest.fail(
        "neurokit mcp did not start listening:\n"
        + log_path.read_text(errors="replace")
    )


@pytest.fixture
def tv_process(tmp_path):
    """A running neurokit mcp for TV_TOOL, and its port."""
    tool_file = tmp_path / "tv.py"
    tool_file.write_text(TV_TOOL)
    port = _find_free_port()
    env = {
        **os.environ,
        "TV_SERVER_TOKEN": TOKEN,
        "TV_KEY": "key-only-on-server",
    }
    argv = [
        sys.executable,
        "-m",
        "neurokit.cli",
        "mcp",
        "--port",
        str(port),
        "--token-env",
        "TV_SERVER_TOKEN",
        str(tool_file),
    ]
    log_path = tmp_path / "server.log"
    with open(log_path, "wb") as log:
        process = subprocess.Popen(argv, cwd=tmp_path, env=env, stderr=log)
    try:
        _wait_for_port(port, process, log_path)
        yield process, port
    finally:
        process.terminate()
        process.wait(10)


@pytest.fixture
def tv_server(tv_process, tmp_path):
    """The server of tv_process, loaded as from an app.toml server entry."""
    _, port = tv_process
    tools_file = build_tools_file(load_tool(tmp_path / "tv.py"))
    (tmp_path / "tv.tools.json").write_text(json.dumps(tools_file))
    ref = ToolRef(
        path=None,
        server_url_env="TV_URL_VAR",
        server_token_env="TV_TOKEN_VAR",
        tools_file=Path("tv.tools.json"),
    )
    environ = {
        "TV_URL_VAR": f"http://127.0.0.1:{port}/mcp",
        "TV_TOKEN_VAR": TOKEN,
    }
    return load_server_tool(ref, tmp_path, environ)


@pytest.fixture
def fetch_server(tmp_path):
    """The sample fetch tool behind a running neurokit mcp, as a ServerTool.

    The server's output folder is tmp_path / "out".
    """
    tool_file = SAMPLE_TOOLS / "fetch.py"
    tools_file = build_tools_file(load_tool(tool_file))
    (tmp_path / "fetch.tools.json").write_text(json.dumps(tools_file))
    (tmp_path / "out").mkdir()
    port = _find_free_port()
    env = {
        **os.environ,
        "FETCH_SERVER_TOKEN": TOKEN,
    }
    argv = [
        sys.executable,
        "-m",
        "neurokit.cli",
        "mcp",
        "--port",
        str(port),
        "--token-env",
        "FETCH_SERVER_TOKEN",
        "--output-dir",
        str(tmp_path / "out"),
        str(tool_file),
    ]
    log_path = tmp_path / "fetch-server.log"
    with open(log_path, "wb") as log:
        process = subprocess.Popen(argv, cwd=tmp_path, env=env, stderr=log)
    try:
        _wait_for_port(port, process, log_path)
        ref = ToolRef(
            path=None,
            server_url_env="FETCH_URL_VAR",
            server_token_env="FETCH_TOKEN_VAR",
            tools_file=Path("fetch.tools.json"),
        )
        environ = {
            "FETCH_URL_VAR": f"http://127.0.0.1:{port}/mcp",
            "FETCH_TOKEN_VAR": TOKEN,
        }
        yield load_server_tool(ref, tmp_path, environ)
    finally:
        process.terminate()
        process.wait(10)


def _call(server, command, args, state, *, seconds=5.0):
    """Calls command through call_server_command with seconds to finish."""
    return asyncio.run(
        call_server_command(
            command,
            args,
            REQUEST,
            tool=server,
            deadline=time.monotonic() + seconds,
            state=state,
        )
    )


def _read_audit(db_path):
    """The audit rows in db_path, as app, person, command, code and write."""
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute(
            "SELECT app, person, command, code, write FROM audit"
        ).fetchall()


def _start_hang(server, pid_file, state):
    """Starts a hang call with 10 s to finish, as a task to cancel."""
    return asyncio.create_task(
        call_server_command(
            "hang",
            {"pid_file": str(pid_file)},
            REQUEST,
            tool=server,
            deadline=time.monotonic() + 10,
            state=state,
        )
    )


async def _wait_for_handler(pid_file, task):
    """Returns once the call's handler wrote pid_file; fails if task ends."""
    while not pid_file.exists():
        assert not task.done(), "the call ended before its handler ran"
        await asyncio.sleep(0.05)


async def _cancel_and_wait(task):
    """Cancels task, as a client that gives up on a call does, and waits."""
    task.cancel()
    await asyncio.wait([task])


async def _wait_for_log_entry(log_path, msg):
    """Returns once log_path holds an entry with msg; fails after 5 s."""
    entry_text = f'"msg":"{msg}"'
    give_up = time.monotonic() + 5
    while entry_text not in log_path.read_text(errors="replace"):
        assert time.monotonic() < give_up, f"the server never logged {msg}"
        await asyncio.sleep(0.05)


def _wait_for_exit(pid, limit):
    """True once pid is gone, or False if it still runs after limit seconds."""
    give_up = time.monotonic() + limit
    while time.monotonic() < give_up:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


class TestMcpCommand:
    """``neurokit mcp`` called through ``call_server_command``."""

    def test_handler_sees_secret_but_not_token(self, tv_server, tmp_path):
        """A handler gets the server's secret, but not its token.

        The secret is why the server exists. A handler that could read the
        token, even from the server's /proc environ, could call any command.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(tv_server, "read_env", {}, state)

        assert result == {"key": "key-only-on-server", "token_seen": False}

    def test_mutating_call_is_done_and_audited(self, tv_server, tmp_path):
        """A mutating call returns Done and writes one row naming its person.

        Without the row, a change made through the server would have no
        record of who asked for it.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(tv_server, "set_volume", {"level": 3}, state)

        assert (result.result, result.write) == ({"level": 3}, "verified")
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "set_volume", None, "verified")
        ]

    def test_stale_tools_file_still_audits_change(self, tv_server, tmp_path):
        """A change is audited even when the tools file marks it read-only.

        The caller's tools file can be older than the server's tool, and a
        change it misses would have no record of who asked for it.
        """
        state = StateStore(tmp_path / "kit.db")
        entry = tv_server.commands["set_volume"]
        read_only = {**entry["annotations"], "readOnlyHint": True}
        commands = {
            **tv_server.commands,
            "set_volume": {**entry, "annotations": read_only},
        }
        stale = replace(tv_server, commands=commands)

        result = _call(stale, "set_volume", {"level": 3}, state)

        assert result.write == "verified"
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "set_volume", None, "verified")
        ]

    def test_missing_command_gives_audited_change_unknown(
        self, tv_server, tmp_path
    ):
        """A changing call the server fails with no code is change-unknown.

        Such an error says nothing of the change, so reporting it as
        unexpected with no write would invite a retry that changes twice.
        """
        state = StateStore(tmp_path / "kit.db")
        entry = {**tv_server.commands["set_volume"], "name": "removed"}
        stale = replace(
            tv_server, commands={**tv_server.commands, "removed": entry}
        )

        with pytest.raises(Fail) as refused:
            _call(stale, "removed", {"level": 3}, state)

        assert (refused.value.code, refused.value.write) == (
            "change-unknown",
            "unknown",
        )
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "removed", "change-unknown", "unknown")
        ]

    def test_server_refusal_carries_write_to_audit(self, tv_server, tmp_path):
        """A refused changing call says write not-sent, and so does its row.

        Without the write, a person told of a refused change could not tell
        whether it was made, and the audit row would not say either.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as refused:
            _call(tv_server, "set_volume", {"level": 101}, state)

        assert (refused.value.code, refused.value.write) == (
            "invalid-request",
            "not-sent",
        )
        assert _read_audit(tmp_path / "kit.db") == [
            (
                "tv-app",
                "person-1",
                "set_volume",
                "invalid-request",
                "not-sent",
            )
        ]

    def test_wrong_token_gives_unsent_not_ready(self, tv_server, tmp_path):
        """A call with the wrong token is refused, and says write not-sent.

        Anyone who can reach the server's port could otherwise run its
        commands with its secret.
        """
        state = StateStore(tmp_path / "kit.db")
        wrong = replace(tv_server, token="wrong-token")

        with pytest.raises(Fail) as refused:
            _call(wrong, "set_volume", {"level": 3}, state)

        assert (refused.value.code, refused.value.write) == (
            "not-ready",
            "not-sent",
        )

    def test_caller_deadline_kills_handler_and_refuses(
        self, tv_server, tmp_path
    ):
        """A deadline sooner than the command's kills the handler in time.

        The caller's deadline must bound the call, or a hung tool would
        hold the chat turn and a handler slot for the command's whole
        deadline.
        """
        state = StateStore(tmp_path / "kit.db")
        pid_file = tmp_path / "hang.pid"
        started = time.monotonic()

        with pytest.raises(Fail) as refused:
            _call(
                tv_server,
                "hang",
                {"pid_file": str(pid_file)},
                state,
                seconds=3,
            )

        assert refused.value.code == "deadline-exceeded"
        assert time.monotonic() - started < 3 + GRACE_SECONDS
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text()), 0)

    def test_killed_handler_frees_its_slots(self, tv_server, tmp_path):
        """A handler killed at its deadline gives back its handler slots.

        hang takes every slot, so a leaked slot would refuse every later
        call to this tool until the server restarts.
        """
        state = StateStore(tmp_path / "kit.db")
        pid_file = tmp_path / "hang.pid"
        with pytest.raises(Fail):
            _call(
                tv_server,
                "hang",
                {"pid_file": str(pid_file)},
                state,
                seconds=3,
            )
        assert pid_file.exists(), "hang was refused before it ran"

        result = _call(tv_server, "read_env", {}, state)

        assert result["key"] == "key-only-on-server"

    def test_write_lock_makes_other_calls_wait(self, tv_server, tmp_path):
        """A call waits while a write-lock command runs, up to its deadline.

        A tool marks a command lock="write" so that nothing else reaches its
        provider meanwhile; without the wait, two writes could interleave.
        """
        state = StateStore(tmp_path / "kit.db")
        pid_file = tmp_path / "hang.pid"

        async def call_while_hang_runs():
            """Calls read_env with 1 s left while hang holds the lock."""
            # hang takes the write lock and runs until its 3 s deadline.
            hang = asyncio.create_task(
                call_server_command(
                    "hang",
                    {"pid_file": str(pid_file)},
                    REQUEST,
                    tool=tv_server,
                    deadline=time.monotonic() + 3,
                    state=state,
                )
            )
            while not pid_file.exists():
                assert not hang.done(), "hang ended before its handler ran"
                await asyncio.sleep(0.05)
            # read_env must wait for the lock, so its 1 s runs out first.
            with pytest.raises(Fail) as refused:
                await call_server_command(
                    "read_env",
                    {},
                    REQUEST,
                    tool=tv_server,
                    deadline=time.monotonic() + 1,
                    state=state,
                )
            with pytest.raises(Fail):
                await hang
            return refused.value

        refused = asyncio.run(call_while_hang_runs())

        assert refused.code == "deadline-exceeded"

    def test_lost_reply_gives_audited_change_unknown(
        self, tv_process, tv_server, tmp_path
    ):
        """A changing call whose reply is lost is change-unknown, and audited.

        Its handler may have made the change, so reporting it as not sent
        would invite a retry that makes the change twice.
        """
        process, _ = tv_process
        state = StateStore(tmp_path / "kit.db")
        pid_file = tmp_path / "change.pid"

        async def call_then_kill_server():
            """Starts the call, then kills the server once its handler runs."""
            call = asyncio.create_task(
                call_server_command(
                    "change_slowly",
                    {"pid_file": str(pid_file)},
                    REQUEST,
                    tool=tv_server,
                    deadline=time.monotonic() + 8,
                    state=state,
                )
            )
            while not pid_file.exists():
                assert not call.done(), "the call ended before its handler ran"
                await asyncio.sleep(0.05)
            process.kill()
            return await call

        try:
            with pytest.raises(Fail) as refused:
                asyncio.run(call_then_kill_server())
        finally:
            # The killed server leaves its handler running.
            if pid_file.exists():
                os.kill(int(pid_file.read_text()), signal.SIGKILL)

        assert (refused.value.code, refused.value.write) == (
            "change-unknown",
            "unknown",
        )
        assert _read_audit(tmp_path / "kit.db") == [
            (
                "tv-app",
                "person-1",
                "change_slowly",
                "change-unknown",
                "unknown",
            )
        ]

    def test_null_and_literal_args_reach_handler(self, tv_server, tmp_path):
        """JSON null and a Literal choice reach the handler as sent.

        The values cross MCP HTTP and handler stdin, so both checks and
        JSON decoding must pass None and the chosen word to the command.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(
            tv_server, "tune", {"source": "air", "label": None}, state
        )

        assert result == {"source": "air", "label": None}


class TestMcpCancel:
    """A call the client cancels before it ends."""

    def test_cancelled_call_stops_running_handler(self, tv_server, tmp_path):
        """Cancelling a call ends its running handler within seconds.

        Without the stop, a hung handler would keep running, and hold
        every slot, until the command's 10 s deadline.
        """
        state = StateStore(tmp_path / "kit.db")
        pid_file = tmp_path / "hang.pid"

        async def cancel_running_hang():
            """Cancels hang once its handler runs."""
            hang = _start_hang(tv_server, pid_file, state)
            await _wait_for_handler(pid_file, hang)
            await _cancel_and_wait(hang)

        asyncio.run(cancel_running_hang())
        stopped = _wait_for_exit(int(pid_file.read_text()), GRACE_SECONDS + 2)

        assert stopped

    def test_cancelled_waiting_call_leaves_slot_queue(
        self, tv_server, tmp_path
    ):
        """A cancelled call that waits for slots leaves their line at once.

        It then never takes slots or starts its handler, so it acts on
        nothing the person gave up, and calls behind it are not held up.
        """
        state = StateStore(tmp_path / "kit.db")
        server_log = tmp_path / "server.log"
        holder_pid = tmp_path / "holder.pid"
        waiting_pid = tmp_path / "waiting.pid"

        async def cancel_waiting_hang_then_read():
            """Cancels a hang that waits for slots, then calls read_env."""
            # change_slowly holds one of the two slots, and hang needs both.
            holder = asyncio.create_task(
                call_server_command(
                    "change_slowly",
                    {"pid_file": str(holder_pid)},
                    REQUEST,
                    tool=tv_server,
                    deadline=time.monotonic() + 10,
                    state=state,
                )
            )
            await _wait_for_handler(holder_pid, holder)
            waiting = _start_hang(tv_server, waiting_pid, state)
            # The server logs nothing while a call waits, so this pause
            # lets hang reach its slot wait.
            await asyncio.sleep(1)
            await _cancel_and_wait(waiting)
            # run logs this only once the cancel reached the server, just
            # after it sets hang's stop.
            await _wait_for_log_entry(server_log, "call cancelled")
            try:
                # Slots go out in order, so read_env gets the free slot
                # before its 3 s run out only if hang left the line.
                return await call_server_command(
                    "read_env",
                    {},
                    REQUEST,
                    tool=tv_server,
                    deadline=time.monotonic() + 3,
                    state=state,
                )
            finally:
                await _cancel_and_wait(holder)

        result = asyncio.run(cancel_waiting_hang_then_read())

        assert result["key"] == "key-only-on-server"
        assert not waiting_pid.exists()


class TestMcpFiles:
    """A command behind ``neurokit mcp`` that sees its caller and files."""

    def test_fetch_page_returns_file_with_digest(self, fetch_server, tmp_path):
        """The caller gets the page with its path, size and sha256.

        The chat side finds the file by its path and checks it by these
        facts before it sends it.
        """
        state = StateStore(tmp_path / "kit.db")

        reply = _call(fetch_server, "fetch_page", {"name": "page.txt"}, state)

        [returned] = reply.files
        page = (tmp_path / "out" / returned.path).read_bytes()
        assert (returned.name, returned.size) == ("page.txt", len(page))
        assert returned.sha256 == hashlib.sha256(page).hexdigest()

    def test_file_outside_call_folder_is_refused(self, fetch_server, tmp_path):
        """A file the tool writes outside its call's folder never goes out.

        A tool that could name any path could hand the chat any file the
        server can read, such as another call's file.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as refused:
            _call(fetch_server, "fetch_page", {"name": "../out.txt"}, state)

        assert refused.value.code == "unexpected"
        assert "outside the folder" in refused.value.message

    def test_fetch_page_names_each_concurrent_caller(
        self, fetch_server, tmp_path
    ):
        """Two calls at the same time each get a page for their own person.

        Friends use one app at once, and a caller mixed up between two
        calls would hand one friend's file to the other.
        """
        state = StateStore(tmp_path / "kit.db")
        friend = replace(REQUEST, person="person-2")

        async def call_both():
            """Starts both calls together and waits for both replies."""
            calls = [
                call_server_command(
                    "fetch_page",
                    {"name": "page.txt"},
                    request,
                    tool=fetch_server,
                    deadline=time.monotonic() + 5,
                    state=state,
                )
                for request in (REQUEST, friend)
            ]
            return await asyncio.gather(*calls)

        first, second = asyncio.run(call_both())

        assert first.result == {"person": "person-1", "app": "tv-app"}
        assert second.result == {"person": "person-2", "app": "tv-app"}


@pytest.fixture
def owner_server_url(tmp_path):
    """The URL of a running neurokit mcp for WHO_TOOL, fixed to person owner."""
    tool_file = tmp_path / "who.py"
    tool_file.write_text(WHO_TOOL)
    port = _find_free_port()
    env = {**os.environ, "WHO_SERVER_TOKEN": TOKEN}
    argv = [
        sys.executable,
        "-m",
        "neurokit.cli",
        "mcp",
        "--port",
        str(port),
        "--token-env",
        "WHO_SERVER_TOKEN",
        "--person",
        "owner",
        "--app",
        "hermes",
        str(tool_file),
    ]
    log_path = tmp_path / "who-server.log"
    with open(log_path, "wb") as log:
        process = subprocess.Popen(argv, cwd=tmp_path, env=env, stderr=log)
    try:
        _wait_for_port(port, process, log_path)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(10)


class TestMcpFixedPerson:
    """``neurokit mcp --person`` called by an MCP client with no plugin."""

    @pytest.mark.parametrize(
        "meta",
        [
            pytest.param(None, id="no-meta"),
            pytest.param(
                {REQUEST_META_KEY: asdict(REQUEST)}, id="other-person-in-meta"
            ),
        ],
    )
    def test_call_runs_as_fixed_person(self, owner_server_url, meta):
        """A call with the token runs as --person through --app.

        An agent such as Hermes sends no NeuroKit meta, so it could not
        call a tool otherwise. A person named in the meta is ignored, so
        the token cannot act as anyone else.
        """

        async def call_who_asked():
            """Calls who_asked as a plain MCP client, with meta as given."""
            async with Client(owner_server_url, auth=TOKEN) as client:
                return await client.call_tool("who_asked", {}, meta=meta)

        result = asyncio.run(call_who_asked())

        assert result.structured_content == {
            "result": {"person": "owner", "app": "hermes"}
        }


class TestMcpStart:
    """``neurokit mcp`` refusing to start."""

    @pytest.mark.parametrize(
        ("token", "tool_file", "reason"),
        [
            pytest.param(
                "", "tv.py", "TV_SERVER_TOKEN is unset or empty", id="no-token"
            ),
            pytest.param(
                TOKEN,
                str(SAMPLE_TOOLS / "notes.py"),
                "notes sets state, which neurokit mcp does not keep",
                id="tool-with-state",
            ),
            pytest.param(
                TOKEN,
                "lights.py",
                "dim needs approval, which neurokit mcp cannot ask for",
                id="approval-command",
            ),
            pytest.param(
                TOKEN,
                str(SAMPLE_TOOLS / "fetch.py"),
                "fetch_page returns files, so neurokit mcp needs --output-dir",
                id="files-without-output-dir",
            ),
        ],
    )
    def test_start_refused_with_reason(
        self, token, tool_file, reason, tmp_path, monkeypatch
    ):
        """The server exits 1 with the reason instead of serving.

        A server with no token would let anyone in. One serving state would
        drop it, one serving an approval command would run it unasked, and
        one serving a files command with no folder would lose its files.
        """
        monkeypatch.chdir(tmp_path)
        (tmp_path / "tv.py").write_text(TV_TOOL)
        (tmp_path / "lights.py").write_text(APPROVAL_TOOL)
        monkeypatch.setenv("TV_SERVER_TOKEN", token)
        stderr = io.StringIO()

        code = run_mcp_command(
            ["--port", "1", "--token-env", "TV_SERVER_TOKEN", tool_file],
            stderr,
        )

        assert code == 1
        assert stderr.getvalue() == f"neurokit mcp: {reason}\n"
