"""Tests for ``neurokit mcp import`` against the fake foreign server.

The server is tests/fake_foreign_server.py, and each test calls
run_mcp_import_command as ``neurokit mcp import`` does.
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
from neurokit.cli.main import main
from neurokit.mcp_import import run_mcp_import_command

FAKE = Path(__file__).parent / "fake_foreign_server.py"
TOKEN = "test-token-not-a-secret"


def _find_free_port() -> int:
    """A local port that no server listens on right now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def foreign_url(tmp_path):
    """The fake server's streamable HTTP URL, up for one test."""
    port = _find_free_port()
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


class TestMcpImport:
    """``neurokit mcp import`` against a plain MCP server."""

    def test_written_file_lists_tools_and_loads(self, foreign_url, tmp_path):
        """The written file lists every tool and loads as kind "mcp".

        The author points app.toml at this file after filling the
        policies, so a file that load_server_tool refuses is useless.
        """
        out = tmp_path / "fake.tools.json"

        code = run_mcp_import_command(
            [foreign_url, "--out", str(out)], sys.stdout, sys.stderr
        )

        assert code == 0
        tools_file = json.loads(out.read_text())
        assert tools_file["tool"] == "fake-foreign"
        assert [e["name"] for e in tools_file["commands"]] == [
            "add_note",
            "boom",
            "read_missing",
            "read_note",
            "read_page",
            "read_via_proxy",
            "save_via_proxy",
            "slow_note",
        ]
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
        assert set(server.policies) == {
            e["name"] for e in tools_file["commands"]
        }

    def test_read_only_hint_reaches_tools_file(self, foreign_url, tmp_path):
        """Each tool's read-only hint is copied, and no hint is mutating.

        A mutating tool written as read-only would lose its audit row,
        and a read tool written as mutating would write one per call.
        """
        out = tmp_path / "fake.tools.json"

        run_mcp_import_command(
            [foreign_url, "--out", str(out)], sys.stdout, sys.stderr
        )

        tools_file = json.loads(out.read_text())
        assert {
            e["name"]: e["annotations"]["readOnlyHint"]
            for e in tools_file["commands"]
        } == {
            "add_note": False,
            "boom": False,
            "save_via_proxy": False,
            "read_via_proxy": True,
            "read_missing": True,
            "read_note": True,
            "read_page": True,
            "slow_note": False,
        }

    def test_import_names_each_unfilled_block(
        self, foreign_url, tmp_path, capsys
    ):
        """The import prints every command whose policy still needs work.

        An empty block answers "a change may have happened" forever;
        that is only honest if an author was told the block is empty.
        """
        code = run_mcp_import_command(
            [foreign_url, "--out", str(tmp_path / "imported.tools.json")],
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
        url = f"http://127.0.0.1:{_find_free_port()}/mcp"

        code = run_mcp_import_command(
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
            code = run_mcp_import_command(words, sys.stdout, sys.stderr)
            assert code == 2, words

        assert "usage: neurokit mcp import" in capsys.readouterr().err

    def test_main_routes_import_past_mcp_serve(self, foreign_url, tmp_path):
        """``neurokit mcp import`` writes the file, not serve's usage.

        ``neurokit mcp`` serves tool files, so a wrong route would send
        the documented import command to the server's flag parser.
        """
        out = tmp_path / "fake.tools.json"

        code = main(["mcp", "import", foreign_url, "--out", str(out)])

        assert code == 0
        assert out.exists()
