"""Tests for app.toml kind "mcp": tools behind an imported MCP server.

The server is tests/fake_existing_server.py, a plain fastmcp server with
no NeuroKit reply, called through call_server_command over HTTP, as the
plugin would from an app.toml entry of kind "mcp".
"""

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from neurokit.answer import Fail
from neurokit.app.calls import Request
from neurokit.app.config import ToolRef
from neurokit.app.server_calls import call_server_command, load_server_tool
from neurokit.app.state import StateStore

FAKE = Path(__file__).parent / "fake_existing_server.py"
TOKEN = "test-token-not-a-secret"
REQUEST = Request(
    person="person-1",
    app="tv-app",
    platform="discord",
    conversation="chat-1",
    way_in="chat",
)


def _find_free_port() -> int:
    """A local port that no server listens on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for_port(
    port: int, process: subprocess.Popen, log_path: Path
) -> str:
    """Returns the server's URL once port takes connections.

    Fails with the server's stderr when the process dies or never
    listens, since CI shows no other trace of the reason.
    """
    give_up = time.monotonic() + 15
    while time.monotonic() < give_up:
        if process.poll() is not None:
            pytest.fail(
                f"fake server exited with {process.returncode}:\n"
                + log_path.read_text(errors="replace")
            )
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return f"http://127.0.0.1:{port}/mcp"
        except OSError:
            time.sleep(0.1)
    pytest.fail(
        "fake server did not listen:\n" + log_path.read_text(errors="replace")
    )


@contextmanager
def _start_fake_server(tmp_path: Path):
    """Starts the fake server on a free port; yields its URL.

    Args:
        tmp_path: The test's folder, for the server's log.
    """
    port = _find_free_port()
    log_path = tmp_path / "fake.log"
    argv = [sys.executable, str(FAKE), "--port", str(port)]
    with open(log_path, "wb") as log:
        process = subprocess.Popen(argv, env=os.environ, stderr=log)
    try:
        yield _wait_for_port(port, process, log_path)
    finally:
        process.terminate()
        process.wait(10)


@contextmanager
def _start_imported_tool(tmp_path: Path, mcp_blocks: dict | None = None):
    """Yields a kind "mcp" ServerTool for the fake server.

    Args:
        tmp_path: The test's folder, for the tools file and log.
        mcp_blocks: Command name to its mcp block, added to the vendored
            tools file so a test can declare a policy.
    """
    commands = [
        {
            "name": name,
            "title": name,
            "description": f"The fake tool {name}.",
            "inputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": read_only},
        }
        for name, read_only in (
            ("add_note", False),
            ("boom", False),
            ("slow_note", False),
            ("read_note", True),
            ("read_missing", True),
            ("read_page", True),
            ("save_via_proxy", False),
            ("read_via_proxy", True),
        )
    ]
    for entry in commands:
        if mcp_blocks and entry["name"] in mcp_blocks:
            entry["mcp"] = mcp_blocks[entry["name"]]
    tools_file = {"tool": "fake-existing", "commands": commands}
    (tmp_path / "fake.tools.json").write_text(json.dumps(tools_file))
    with _start_fake_server(tmp_path) as url:
        ref = ToolRef(
            kind="mcp",
            path=None,
            server_url_env="FAKE_URL",
            server_token_env="FAKE_TOKEN",
            tools_file=Path("fake.tools.json"),
        )
        yield load_server_tool(
            ref,
            tmp_path,
            {"FAKE_URL": url, "FAKE_TOKEN": TOKEN},
        )


@pytest.fixture
def imported(tmp_path):
    """A kind "mcp" ServerTool for the fake server, no policy declared."""
    with _start_imported_tool(tmp_path) as server:
        yield server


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


class TestCallServerCommand:
    """call_server_command on an imported server: results, Fails, audit rows."""

    def test_read_only_reply_returns_text_unaudited(self, imported, tmp_path):
        """A read-only text reply comes back as its words, with no row.

        Imported servers send text, not NeuroKit's structured reply, so
        the model would get nothing if the text were dropped. Reads
        write no audit row, as for a NeuroKit server.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(imported, "read_note", {"index": 3}, state)

        assert result == "note 3"
        assert _read_audit(tmp_path / "kit.db") == []

    def test_mutating_reply_audited_as_unknown_write(self, imported, tmp_path):
        """A mutating imported reply is Done with write unknown, audited.

        The server never reads its change back, so the person is told
        a change may have happened, and the audit row says the same.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(imported, "add_note", {"text": "a note"}, state)

        assert result.write == "unknown"
        assert result.result == "kept a note"
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "add_note", None, "unknown")
        ]

    def test_failed_read_skips_write_and_audit(self, imported, tmp_path):
        """A read-only command's error carries no write state and no row.

        A write state on a failed read would tell the model a change
        may have happened, and its audit row would disagree with the
        tools file, which says the command changes nothing.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(imported, "read_missing", {}, state)

        assert caught.value.write is None
        assert _read_audit(tmp_path / "kit.db") == []

    def test_mutating_error_audited_with_default_policy(
        self, imported, tmp_path
    ):
        """With no mcp block, a mutating error is unexpected and unknown.

        The author declared nothing, so the only honest answer is that
        the change may have happened, in the Fail and the audit row. The
        server's refusal text stays the message, since it is what the
        person can act on.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(imported, "boom", {}, state)

        assert (caught.value.code, caught.value.write) == (
            "unexpected",
            "unknown",
        )
        assert caught.value.message == "the page refused"
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "boom", "unexpected", "unknown")
        ]

    def test_declared_policy_reaches_fail_and_audit(self, tmp_path):
        """failure_code and failure_write reach the Fail and the audit row.

        A server that checks its arguments before any change can say a
        refused call changed nothing, under the author's own code.
        """
        with _start_imported_tool(
            tmp_path,
            {
                "boom": {
                    "failure_code": "page-refused",
                    "failure_write": "not-sent",
                }
            },
        ) as server:
            state = StateStore(tmp_path / "kit.db")

            with pytest.raises(Fail) as caught:
                _call(server, "boom", {}, state)
            audit = _read_audit(tmp_path / "kit.db")

        assert caught.value.code == "page-refused"
        assert caught.value.write == "not-sent"
        assert audit == [
            ("tv-app", "person-1", "boom", "page-refused", "not-sent")
        ]

    def test_long_reply_cut_at_64_kib(self, imported, tmp_path):
        """A reply over 64 KiB reaches the model cut, with a note.

        An imported server, such as a browser's page snapshot, can send
        megabytes, which would fill the model's context in one reply.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(imported, "read_page", {"size": 100_000}, state)

        assert result == "x" * 65536 + "\n[reply cut at 64 KiB]"

    def test_hung_mutating_call_audited_as_unknown(self, imported, tmp_path):
        """A mutating call the server never answers fails as unknown.

        An imported server is not told the deadline, so the client's
        timeout alone ends the call, and the change may have happened.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(imported, "slow_note", {}, state, seconds=1.0)

        assert (caught.value.code, caught.value.write) == (
            "change-unknown",
            "unknown",
        )
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "slow_note", "change-unknown", "unknown")
        ]

    def test_mutating_502_audited_as_unknown(self, imported, tmp_path):
        """An HTTP 502 on a mutating call fails as change-unknown, audited.

        The call was sent before the proxy failed, so the server may
        have made the change, and a retry could make it twice.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(imported, "save_via_proxy", {}, state)

        assert (caught.value.code, caught.value.write) == (
            "change-unknown",
            "unknown",
        )
        assert _read_audit(tmp_path / "kit.db") == [
            (
                "tv-app",
                "person-1",
                "save_via_proxy",
                "change-unknown",
                "unknown",
            )
        ]

    def test_read_502_skips_write_and_audit(self, imported, tmp_path):
        """An HTTP 502 on a read fails as unexpected, with no write or row.

        A read changes nothing, so a write state would tell the model a
        change may have happened when none could.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(imported, "read_via_proxy", {}, state)

        assert (caught.value.code, caught.value.write) == ("unexpected", None)
        assert _read_audit(tmp_path / "kit.db") == []


class TestLoadServerTool:
    """The tools file's mcp blocks, checked when load_server_tool runs."""

    def _load(self, tmp_path, block):
        """Loads a one-command imported entry whose mcp block is block."""
        entry = {"name": "add_note", "annotations": {"readOnlyHint": False}}
        if block is not None:
            entry["mcp"] = block
        (tmp_path / "fake.tools.json").write_text(
            json.dumps({"tool": "fake-existing", "commands": [entry]})
        )
        ref = ToolRef(
            kind="mcp",
            path=None,
            server_url_env="FAKE_URL",
            server_token_env="FAKE_TOKEN",
            tools_file=Path("fake.tools.json"),
        )
        return load_server_tool(
            ref,
            tmp_path,
            {"FAKE_URL": "http://127.0.0.1:1/mcp", "FAKE_TOKEN": TOKEN},
        )

    def test_unknown_mcp_key_refused_naming_command(self, tmp_path):
        """A key outside the policy is refused at load, not ignored.

        An ignored key would fall back to the default and quietly
        change what the person is told. success_write is one such key,
        since an imported success is always unknown.
        """
        with pytest.raises(ValueError) as caught:
            self._load(tmp_path, {"success_write": "verified"})

        assert "add_note" in str(caught.value)
        assert "success_write" in str(caught.value)

    def test_sent_failure_write_refused(self, tmp_path):
        """An imported command cannot declare its failure_write "sent".

        Only not-sent and unknown are offered, so a guessed state never
        reaches the person or the audit row unchecked.
        """
        with pytest.raises(ValueError) as caught:
            self._load(tmp_path, {"failure_write": "sent"})

        assert "failure_write" in str(caught.value)
