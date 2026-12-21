"""Copies a foreign MCP server's tool list into a NeuroKit tools file.

The author runs this against a running foreign server, commits the
file it writes, and fills each command's ``mcp`` policy block before
app.toml points at the server. Each run writes the whole file again,
so edits to an earlier copy are lost. Read ``run_mcp_import_command``
first.
"""

import asyncio
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

import httpx2
from fastmcp import Client
from fastmcp.client.auth import BearerAuth
from mcp.shared.exceptions import MCPError

from neurokit.cli.commands import MCP_IMPORT_USAGE

# Seconds the import waits for the server to open and to list its tools.
_IMPORT_TIMEOUT = 15
# What the fastmcp client raises when the server cannot be reached,
# refuses the token or drops the call. httpx2 is fastmcp's HTTP library.
_IMPORT_ERRORS = (
    OSError,
    RuntimeError,
    ValueError,
    MCPError,
    httpx2.HTTPError,
)


def run_mcp_import_command(
    args: Sequence[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Writes a starting tools file for the foreign server in args.

    The server gets one plain ``tools/list`` call; nothing runs on it.
    Each command's ``mcp`` block is left empty and named on stderr, so
    the author sees the policies still to fill.

    Args:
        args: The words after ``mcp import``: the server's URL, and the
            flags ``--out`` for the file, ``--tool`` to name the tool,
            and ``--token-env`` for a variable holding a token.
        stdout: Where the written file's path and the usage are printed.
        stderr: Where usage mistakes and unfilled commands are printed.

    Returns:
        0 when the file is written; 1 when the server cannot be reached,
        lists no tools, or the file cannot be written; 2 for a usage
        mistake or an unset ``--token-env`` variable.
    """
    if list(args) in (["-h"], ["--help"]):
        print(MCP_IMPORT_USAGE, file=stdout)
        return 0
    out, tool_name, token_env, urls = _parse_import_args(args, stderr)
    if out is None:
        print(MCP_IMPORT_USAGE, file=stderr)
        return 2
    token = ""
    if token_env:
        token = os.environ.get(token_env, "")
        if not token:
            print(
                f"neurokit mcp import: {token_env} is unset or empty",
                file=stderr,
            )
            return 2
    try:
        tools_file = _build_tools_file(urls[0], token, tool_name)
    except _IMPORT_ERRORS as error:
        print(f"neurokit mcp import: {urls[0]}: {error}", file=stderr)
        return 1
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(tools_file, indent=2) + "\n")
    except OSError as error:
        print(f"neurokit mcp import: {error}", file=stderr)
        return 1
    print(f"wrote {out}", file=stdout)
    for entry in tools_file["commands"]:
        print(
            f"neurokit mcp import: {entry['name']}: fill its mcp block,",
            "then check its readOnlyHint",
            file=stderr,
        )
    return 0


def _parse_import_args(
    args: Sequence[str], stderr: TextIO
) -> tuple[Path | None, str | None, str | None, list[str]]:
    """Returns the --out file, --tool name, --token-env name and URLs.

    Every part of the usage is checked here, so the caller only asks
    whether --out came with one URL.

    Args:
        args: The words after ``mcp import``.
        stderr: Where a usage mistake's line is printed.

    Returns:
        The four parsed parts; out is None when the words are a usage
        mistake.
    """
    out, tool_name, token_env, urls = None, None, None, []
    words = list(args)
    while words:
        word = words.pop(0)
        if word in ("--out", "--tool", "--token-env"):
            if not words:
                print(
                    f"neurokit mcp import: {word} needs a value",
                    file=stderr,
                )
                return None, None, None, []
            value = words.pop(0)
            if word == "--out":
                out = Path(value)
            elif word == "--tool":
                tool_name = value
            else:
                token_env = value
        elif word.startswith("-"):
            print(f"neurokit mcp import: unknown flag {word}", file=stderr)
            return None, None, None, []
        else:
            urls.append(word)
    if out is None or len(urls) != 1:
        return None, tool_name, token_env, urls
    return out, tool_name, token_env, urls


def _build_tools_file(url: str, token: str, name: str | None) -> dict:
    """Returns a tools file built from one call to the server.

    Args:
        url: The server's streamable HTTP URL, such as one ending /mcp.
        token: A bearer token to send, or empty when the server takes
            none.
        name: The tool name to write, or None for the server's own name.

    Returns:
        The tools file dict: its tool name and commands sorted by name,
        each with an empty ``mcp`` block.

    Raises:
        ValueError: The server listed no tools. The client's own
            failures, such as an unreachable URL or a refused token,
            raise one of ``_IMPORT_ERRORS``, which the caller catches.
    """

    async def fetch() -> tuple[list, str | None]:
        """Asks the server for its tools in one session.

        Returns:
            The listed tools, and the server's own name or None.
        """
        auth = BearerAuth(token) if token else None
        async with Client(
            url,
            auth=auth,
            timeout=_IMPORT_TIMEOUT,
            init_timeout=_IMPORT_TIMEOUT,
        ) as client:
            tools = await client.list_tools()
            info = client.server_info
        return tools, getattr(info, "name", None)

    tools, server_name = asyncio.run(fetch())
    if not tools:
        raise ValueError("the server listed no tools")
    return {
        "tool": name or server_name or url,
        "commands": [
            _build_tools_entry(tool)
            for tool in sorted(tools, key=lambda t: t.name)
        ],
    }


def _build_tools_entry(tool: object) -> dict:
    """Returns the starting tools file entry for one MCP tool.

    Args:
        tool: The listed tool, with its name, title, description, input
            schema and optional annotations.

    Returns:
        An entry the gateway can offer and load_server_tool can check,
        with an empty ``mcp`` block and readOnlyHint decided for it.
    """
    annotations = getattr(tool, "annotations", None)
    hints = annotations.model_dump(exclude_none=True) if annotations else {}
    # The mcp SDK v2 names this hint read_only_hint, and the older SDK
    # named it readOnlyHint. No hint reads as mutating, since a change
    # marked read-only loses its audit row.
    read_only = hints.get("read_only_hint", hints.get("readOnlyHint", False))
    return {
        "name": tool.name,
        "title": getattr(tool, "title", None) or tool.name,
        "description": tool.description or "",
        "inputSchema": tool.input_schema,
        "annotations": {"readOnlyHint": bool(read_only)},
        "mcp": {},
    }
