"""Tests for ``neurokit tools-pull`` against the fake foreign server.

The server is tests/fake_foreign_server.py. Each test calls
run_tools_pull_command, then loads the written file with
load_server_tool the way an app.toml entry of kind "mcp" would.
"""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from neurokit.app.config import ToolRef
from neurokit.app.server_calls import load_server_tool
from neurokit.tools_pull import run_tools_pull_command

FAKE = Path(__file__).parent / "fake_foreign_server.py"
TOKEN = "test-token-not-a-secret"


def _free_port() -> int:
    """A local port that no server listens on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def foreign_url(tmp_path):
    """The fake server's streamable HTTP URL, up for one test."""
    port = _free_port()
    log_path = tmp_path / "fake.log"
    argv = [sys.executable, str(FAKE), "--port", str(port)]
    with open(log_path, "wb") as log:
        process = subprocess.Popen(argv, env=os.environ, stderr=log)
    give_up = time.monotonic() + 15
    url = f"http://127.0.0.1:{port}/mcp"
    while time.monotonic() < give_up:
        if process.poll() is not None:
            pytest.fail(
                "fake server exited:\n" + log_path.read_text(errors="replace")
            )
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        pytest.fail(
            "fake server did not listen:\n"
            + log_path.read_text(errors="replace")
        )
    try:
        yield url
    finally:
        process.terminate()
        process.wait(10)


class TestToolsPull:
    """``neurokit tools-pull`` against a plain MCP server."""

    def test_pull_writes_a_loadable_file(self, foreign_url, tmp_path):
        """The written file loads as kind "mcp" and lists every tool.

        The author points app.toml at this file after filling the
        policies; one load_server_tool refuses makes the pull useless.
        The server's read-only hint reaches the file too, or every call
        to a read tool writes an audit row.
        """
        out = tmp_path / "fake.tools.json"

        code = run_tools_pull_command(
            [foreign_url, "--out", str(out)], sys.stdout, sys.stderr
        )

        assert code == 0
        tools_file = json.loads(out.read_text())
        assert tools_file["tool"] == "fake-foreign"
        assert [e["name"] for e in tools_file["commands"]] == [
            "add_note",
            "boom",
            "read_note",
        ]
        assert {
            e["name"]: e["annotations"]["readOnlyHint"]
            for e in tools_file["commands"]
        } == {"add_note": False, "boom": False, "read_note": True}
        assert all(e["mcp"] == {} for e in tools_file["commands"])
        ref = ToolRef(
            kind="mcp",
            path=None,
            server_url_env="FAKE_URL",
            server_token_env="FAKE_TOKEN",
            tools_file=Path("fake.tools.json"),
        )
        server = load_server_tool(
            ref,
            tmp_path,
            {"FAKE_URL": foreign_url, "FAKE_TOKEN": TOKEN},
        )
        assert set(server.policies) == {"add_note", "boom", "read_note"}

    def test_pull_names_each_unfilled_block(
        self, foreign_url, tmp_path, capsys
    ):
        """The pull prints every command whose policy still needs work.

        An empty block answers "a change may have happened" forever;
        that is only honest if an author was told the block is empty.
        """
        code = run_tools_pull_command(
            [foreign_url, "--out", str(tmp_path / "pulled.tools.json")],
            sys.stdout,
            sys.stderr,
        )

        err = capsys.readouterr().err
        assert code == 0
        for name in ("add_note", "boom", "read_note"):
            assert f"{name}: fill its mcp block" in err

    def test_closed_port_refuses_naming_url(self, tmp_path, capsys):
        """An unreachable server gives exit 1 and names the URL.

        Authors run this by hand; a traceback would hide which URL was
        mistyped or which server was down.
        """
        url = f"http://127.0.0.1:{_free_port()}/mcp"

        code = run_tools_pull_command(
            [url, "--out", str(tmp_path / "x.json")],
            sys.stdout,
            sys.stderr,
        )

        assert code == 1
        assert url in capsys.readouterr().err

    def test_usage_mistakes_return_two(self, tmp_path, capsys):
        """A missing URL, missing --out or unknown flag prints the usage.

        The usage names the flags, so a one-letter mistake is fixed
        from the terminal without opening the reference.
        """
        cases = (
            [],
            ["http://127.0.0.1:1/mcp"],
            ["--out"],
            ["--nope", "http://127.0.0.1:1/mcp", "--out", "x.json"],
        )

        for words in cases:
            code = run_tools_pull_command(words, sys.stdout, sys.stderr)
            assert code == 2, words

        assert "usage: neurokit tools-pull" in capsys.readouterr().err

    def test_unset_token_env_refused(self, tmp_path, monkeypatch):
        """--token-env naming an unset variable is refused before asking.

        The pull would then send no token to a server that needs one
        and fail with a confusing refusal.
        """
        monkeypatch.delenv("NKIT_UNSET_TOKEN", raising=False)

        code = run_tools_pull_command(
            [
                "http://127.0.0.1:1/mcp",
                "--out",
                str(tmp_path / "x.json"),
                "--token-env",
                "NKIT_UNSET_TOKEN",
            ],
            sys.stdout,
            sys.stderr,
        )

        assert code == 2
