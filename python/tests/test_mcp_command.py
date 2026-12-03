"""Tests for ``neurokit mcp``, run as a real stdio process.

Each test starts the subcommand from this source copy and talks to it
with a FastMCP client, as Hermes would.
"""

import asyncio
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

PYTHON_DIR = Path(__file__).parents[1]
SAMPLE_TOOLS = Path(__file__).parent / "sample_tools"
COUNTER_TOOL = '''
from typing import Annotated

from pydantic import Field

from neurokit import VERIFIED, Broker, Call, Done, Fail

broker = Broker("counter", broker_url_env="COUNTER_URL", max_handlers=1)


@broker.command(
    title="Count a word",
    mutating=True,
    errors=["empty-word"],
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def count_word(
    word: Annotated[str, Field(max_length=50)], call: Call
) -> Done:
    """Counts the letters of word for the calling person."""
    if not word:
        raise Fail("empty-word", "There was no word to count.")
    return Done({"person": call.person, "letters": len(word)}, write=VERIFIED)
'''


def build_mcp_args(tmp_path, *tool_files):
    """The neurokit mcp argument list for tool_files, with a scratch kit.db."""
    return [
        "-m",
        "neurokit.cli",
        "mcp",
        "--person",
        "person-1",
        "--app",
        "hermes",
        "--db",
        str(tmp_path / "kit.db"),
        *map(str, tool_files),
    ]


def call_over_stdio(tmp_path, tool_file, command, args):
    """Starts neurokit mcp for tool_file, calls command once, returns it."""

    async def call():
        """Makes the one call in its own client session."""
        transport = StdioTransport(
            sys.executable,
            build_mcp_args(tmp_path, tool_file),
            env={**os.environ, "PYTHONPATH": str(PYTHON_DIR)},
            cwd=str(PYTHON_DIR),
        )
        async with Client(transport) as client:
            result = await client.call_tool(
                command, args, raise_on_error=False
            )
        return result

    return asyncio.run(call())


class TestMcpCommand:
    """``neurokit mcp`` started as a real stdio process."""

    def test_call_audits_as_flag_person(self, tmp_path):
        """A call over stdio runs as --person and writes its audit row.

        Hermes sends no person, so a call that ran as nobody, or failed to
        audit, would make every chat call unaccountable.
        """
        tool_file = tmp_path / "counter.py"
        tool_file.write_text(COUNTER_TOOL)

        result = call_over_stdio(
            tmp_path, tool_file, "count_word", {"word": "tv"}
        )

        assert not result.is_error
        assert result.structured_content == {
            "result": {"person": "person-1", "letters": 2},
            "write": "verified",
        }
        with closing(sqlite3.connect(tmp_path / "kit.db")) as db:
            rows = db.execute(
                "SELECT app, person, command FROM audit"
            ).fetchall()
        assert rows == [("hermes", "person-1", "count_word")]

    def test_returns_refusal_as_plain_result(self, tmp_path):
        """A Fail comes back as text with its code, not as an error result.

        Hermes stops using a server after a few error results in a row, so a
        refusal sent as an error would cut chat off from every tool.
        """
        tool_file = tmp_path / "counter.py"
        tool_file.write_text(COUNTER_TOOL)

        result = call_over_stdio(
            tmp_path, tool_file, "count_word", {"word": ""}
        )

        assert not result.is_error
        assert result.content[0].text == "There was no word to count."
        assert result.structured_content["code"] == "empty-word"

    def test_refuses_tool_needing_approval(self, tmp_path):
        """The command exits 1 when a tool has a command marked for approval.

        The client's yes would count as the person's yes, so serving such a
        command would let the model approve its own risky call.
        """
        completed = subprocess.run(
            [
                sys.executable,
                *build_mcp_args(tmp_path, SAMPLE_TOOLS / "notes.py"),
            ],
            cwd=PYTHON_DIR,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert completed.returncode == 1
        assert completed.stderr == (
            "neurokit mcp: clear_notes needs approval, which neurokit mcp"
            " cannot ask for\n"
        )
