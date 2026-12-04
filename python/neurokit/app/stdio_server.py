"""``neurokit mcp``: serve tool files to one trusted MCP client over stdio.

A client such as Hermes sends no person with its calls, so every call runs
as the one Request that the flags give. Read ``run_mcp_command`` first,
then ``build_stdio_server``.
"""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from fastmcp import FastMCP
from fastmcp.tools import Tool, ToolResult
from mcp.types import TextContent, ToolAnnotations
from pydantic import PrivateAttr

from neurokit.answer import Done, Fail
from neurokit.app.approvals import AskStore
from neurokit.app.calls import Request, call_command
from neurokit.app.mcp_server import ToolSet, build_server
from neurokit.app.state import StateStore
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.tools import _RefusalError, load_tool_broker

USAGE = (
    "usage: neurokit mcp --person <name> --app <name> --db <kit.db>"
    " <tool file>..."
)


def run_mcp_command(args: Sequence[str], stderr: TextIO) -> int:
    """Serves the tool files until the client closes stdin.

    Each call runs as --person through --app, marked as made in a chat,
    and keeps tool state and audit rows in --db. Only trusted config,
    never model text, may set these flags. Returns 2 after USAGE and 1
    after ``neurokit mcp: <reason>``, such as a tool that needs approval.
    """
    parser = FlagParser("neurokit mcp")
    parser.add_argument("--person", required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("tool_files", nargs="+", type=Path)
    try:
        flags = parser.parse_args(list(args))
    except FlagError:
        print(USAGE, file=stderr)
        return 2
    request = Request(
        person=flags.person,
        app=flags.app,
        platform="mcp",
        conversation="mcp",
        way_in="chat",
    )
    try:
        tools = ToolSet(load_tool_broker(path) for path in flags.tool_files)
        inner = build_server(
            tools, state=StateStore(flags.db), asks=AskStore(flags.db)
        )
        outer = build_stdio_server(tools, request, server=inner)
    except (_RefusalError, ValueError) as error:
        print(f"neurokit mcp: {error}", file=stderr)
        return 1
    asyncio.run(outer.run_stdio_async(show_banner=False))
    return 0


def build_stdio_server(
    tools: ToolSet, request: Request, *, server: FastMCP
) -> FastMCP:
    """Returns a server whose tools run server's commands as request.

    server is what ``build_server`` returns for tools. Raises ValueError
    when a command needs approval, since a yes from the client would count
    as the yes of request's person.

    Example::

        outer = build_stdio_server(tools, request, server=inner)
        asyncio.run(outer.run_stdio_async(show_banner=False))
    """
    names = sorted(tools._commands)
    marked = [name for name in names if tools._requires_approval(name)]
    if marked:
        raise ValueError(
            f"{', '.join(marked)} needs approval, which neurokit mcp"
            " cannot ask for"
        )
    outer = FastMCP("neurokit")
    for name in names:
        definition = tools._find_definition(name)
        tool = _ForwardedTool(
            name=name,
            title=definition["title"],
            description=definition["description"],
            parameters=definition["inputSchema"],
            annotations=ToolAnnotations(**definition["annotations"]),
        )
        tool._request = request
        tool._server = server
        outer.add_tool(tool)
    return outer


class _ForwardedTool(Tool):
    """One command, run through the in-process server as one Request.

    A Fail comes back as an ordinary result whose text is its message.
    Hermes stops using a server for a while after a few error results in a
    row, and a refusal is an answer, not a broken server.
    """

    _request: Request | None = PrivateAttr(default=None)
    _server: FastMCP | None = PrivateAttr(default=None)

    async def run(self, arguments: dict[str, object]) -> ToolResult:
        """Runs the command and returns its result or its refusal."""
        try:
            result = await call_command(
                self.name, arguments, self._request, None, server=self._server
            )
        except Fail as failure:
            return ToolResult(
                content=[TextContent(type="text", text=failure.message)],
                structured_content={
                    "code": failure.code,
                    "write": failure.write,
                },
            )
        if isinstance(result, Done):
            content = {"result": result.result, "write": result.write}
        else:
            content = {"result": result}
        text = json.dumps(content, ensure_ascii=False)
        return ToolResult(
            content=[TextContent(type="text", text=text)],
            structured_content=content,
        )
