"""A stand-in for an existing MCP server: plain fastmcp, no NeuroKit reply.

The imported-server tests start this as a process and call it through
call_server_command, as an app.toml entry of kind "mcp" would. Unlike
``neurokit mcp`` it has no token and answers in plain MCP.

Run: python tests/fake_existing_server.py --port <n>
"""

import argparse
import asyncio
import json

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import TextContent
from starlette.middleware import Middleware


def build_server() -> FastMCP:
    """Returns the server holding the tools the imported-server tests call.

    Returns:
        The FastMCP server with every tool below.
    """
    server = FastMCP("fake-existing")

    @server.tool(annotations={"read_only_hint": True})
    def read_note(index: int) -> ToolResult:
        """Answer with text only, as an SDK-built server does."""
        return ToolResult(
            content=[TextContent(type="text", text=f"note {index}")]
        )

    @server.tool(annotations={"read_only_hint": True})
    def read_missing() -> ToolResult:
        """Fail a read with error text, as a server does for a lost page."""
        return ToolResult(
            content=[TextContent(type="text", text="no such note")],
            is_error=True,
        )

    @server.tool(annotations={"read_only_hint": True})
    def read_page(size: int) -> ToolResult:
        """Answer with size letters x, as a large page snapshot would."""
        return ToolResult(content=[TextContent(type="text", text="x" * size)])

    @server.tool
    def add_note(text: str) -> ToolResult:
        """Answer with text only, changing nothing."""
        return ToolResult(
            content=[TextContent(type="text", text=f"kept {text}")]
        )

    @server.tool
    def boom() -> ToolResult:
        """Fail with error text only, the way MCP servers refuse."""
        return ToolResult(
            content=[TextContent(type="text", text="the page refused")],
            is_error=True,
        )

    @server.tool
    async def slow_note() -> ToolResult:
        """Never answer in time, as a hung server does."""
        await asyncio.sleep(60)
        return ToolResult(content=[TextContent(type="text", text="late")])

    @server.tool
    def save_via_proxy() -> ToolResult:
        """Never runs; _BadGateway answers its call with HTTP 502."""
        return ToolResult(content=[TextContent(type="text", text="kept")])

    @server.tool(annotations={"read_only_hint": True})
    def read_via_proxy() -> ToolResult:
        """Never runs; _BadGateway answers its call with HTTP 502."""
        return ToolResult(content=[TextContent(type="text", text="note")])

    return server


class _BadGateway:
    """ASGI middleware that answers a _via_proxy tool's call with HTTP 502.

    A proxy in front of a real server answers this way when the server
    behind it is down, after the client's session has started.
    """

    def __init__(self, app):
        """Wraps app, the server's own ASGI app."""
        self.app = app

    async def __call__(self, scope, receive, send):
        """Answers 502 for a _via_proxy call; passes every other request on."""
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        body = await _read_body(receive)
        if _calls_proxy_tool(body):
            await send({"type": "http.response.start", "status": 502})
            await send({"type": "http.response.body", "body": b"bad gateway"})
            return
        replayed = False

        async def replay_body():
            """Gives the app the body already read, then the real stream."""
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay_body, send)


async def _read_body(receive) -> bytes:
    """Returns the whole request body from an ASGI receive callable."""
    body, more = b"", True
    while more:
        message = await receive()
        body += message.get("body", b"")
        more = message.get("more_body", False)
    return body


def _calls_proxy_tool(body: bytes) -> bool:
    """Returns True when body is a tools/call of a _via_proxy tool."""
    try:
        request = json.loads(body)
    except ValueError:
        return False
    if not isinstance(request, dict) or request.get("method") != "tools/call":
        return False
    return str(request["params"]["name"]).endswith("_via_proxy")


def main() -> None:
    """Serve the fake tools over streamable HTTP on the --port given."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    build_server().run(
        transport="http",
        host="127.0.0.1",
        port=args.port,
        show_banner=False,
        middleware=[Middleware(_BadGateway)],
    )


if __name__ == "__main__":
    main()
