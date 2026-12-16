"""Tests for app.toml kind "mcp": tools behind a foreign MCP server.

The server is tests/fake_foreign_server.py, a plain fastmcp server with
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

FAKE = Path(__file__).parent / "fake_foreign_server.py"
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
def _fake_server(tmp_path: Path):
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
def _foreign(tmp_path: Path, mcp_blocks: dict | None = None):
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
            ("read_note", True),
        )
    ]
    for entry in commands:
        if mcp_blocks and entry["name"] in mcp_blocks:
            entry["mcp"] = mcp_blocks[entry["name"]]
    tools_file = {"tool": "fake-foreign", "commands": commands}
    (tmp_path / "fake.tools.json").write_text(json.dumps(tools_file))
    (tmp_path / "env").mkdir(exist_ok=True)
    with _fake_server(tmp_path) as url:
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
def foreign(tmp_path):
    """A kind "mcp" ServerTool for the fake server, no policy declared."""
    with _foreign(tmp_path) as server:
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


class TestForeignReply:
    """The fake server answered; the gateway turns it into a result."""

    def test_plain_text_result_replaces_the_keyerror(self, foreign, tmp_path):
        """A text-only reply comes back as its words, not a crash.

        Foreign servers send no structuredContent, so reading
        content["result"] raised KeyError and the person saw unexpected.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(foreign, "read_note", {"index": 3}, state)

        assert result == "note 3"
        assert _read_audit(tmp_path / "kit.db") == []

    def test_mutating_text_reply_is_done_unknown(self, foreign, tmp_path):
        """A mutating foreign reply is a Done whose write is unknown.

        The server never confirms the change landed, so the honest
        answer is unknown until the author declares otherwise.
        """
        state = StateStore(tmp_path / "kit.db")

        result = _call(foreign, "add_note", {"text": "a note"}, state)

        assert result.write == "unknown"
        assert result.result == "kept a note"
        assert _read_audit(tmp_path / "kit.db") == [
            ("tv-app", "person-1", "add_note", None, "unknown")
        ]

    def test_declared_success_write_is_used(self, tmp_path):
        """An author who declares verified gets verified, not unknown.

        A server that answers only after the change lands is worth
        trusting, and the audit row should say so.
        """
        with _foreign(
            tmp_path, {"add_note": {"success_write": "verified"}}
        ) as server:
            state = StateStore(tmp_path / "kit.db")

            result = _call(server, "add_note", {"text": "x"}, state)

        assert result.write == "verified"

    def test_error_reply_becomes_fail_with_server_words(
        self, foreign, tmp_path
    ):
        """An is_error reply becomes a Fail carrying the server's words.

        Refusal text from the server is what the person can act on;
        dropping it to a protocol error hides the reason.
        """
        state = StateStore(tmp_path / "kit.db")

        with pytest.raises(Fail) as caught:
            _call(foreign, "boom", {}, state)

        assert caught.value.message == "the page refused"
        assert caught.value.code == "unexpected"
        assert caught.value.write == "unknown"

    def test_declared_failure_policy_refuses_cleanly(self, tmp_path):
        """failure_code and failure_write turn foreign errors into ours.

        A refusal from a server that checks its arguments before any
        change is a not-sent refusal, and can name its own code.
        """
        with _foreign(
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


class TestForeignPolicyLoading:
    """The tools file's mcp blocks, checked when load_server_tool runs."""

    def _load(self, tmp_path, block):
        """Loads a one-command foreign entry whose mcp block is block."""
        entry = {"name": "add_note", "annotations": {"readOnlyHint": False}}
        if block is not None:
            entry["mcp"] = block
        (tmp_path / "fake.tools.json").write_text(
            json.dumps({"tool": "fake-foreign", "commands": [entry]})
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

    def test_unknown_block_key_refuses_naming_it(self, tmp_path):
        """A typo in an mcp block is refused at load, not ignored.

        A silently ignored key would fall back to unknown and quietly
        change what the person is told.
        """
        with pytest.raises(ValueError) as caught:
            self._load(tmp_path, {"succes_write": "verified"})

        assert "add_note" in str(caught.value)
        assert "succes_write" in str(caught.value)

    def test_sent_write_refused(self, tmp_path):
        """A foreign command cannot declare its write state "sent".

        "sent" belongs to NeuroKit's own answer wire; a foreign reply
        has no way to mean it, so it is always a mistake.
        """
        with pytest.raises(ValueError) as caught:
            self._load(tmp_path, {"failure_write": "sent"})

        assert "failure_write" in str(caught.value)

    def test_empty_block_loads_with_unknown_defaults(self, tmp_path):
        """An empty mcp block loads: unknown everywhere is still honest.

        Pulling a schema in and leaving every policy empty should load,
        so an author can attach a server before reviewing each command.
        """
        server = self._load(tmp_path, {})

        policy = server.policies["add_note"]
        assert (policy.success_write, policy.failure_code) == (
            "unknown",
            "unexpected",
        )
        assert policy.failure_write == "unknown"
