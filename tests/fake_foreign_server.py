"""A stand-in foreign MCP server: plain fastmcp, no NeuroKit reply.

The foreign-server tests start this as a process and call it through
call_server_command, as an app.toml entry of kind "mcp" would. Unlike
``neurokit mcp`` it has no token and answers in plain MCP.

Run: python tests/fake_foreign_server.py --port <n>
"""

import argparse

from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.types import TextContent


def build_server() -> FastMCP:
    """Returns the server holding the tools the foreign tests call.

    Returns:
        The FastMCP server, with read_note, add_note and boom.
    """
    server = FastMCP("fake-foreign")

    @server.tool(annotations={"read_only_hint": True})
    def read_note(index: int) -> ToolResult:
        """Answer with text only, as an SDK-built server does."""
        return ToolResult(
            content=[TextContent(type="text", text=f"note {index}")]
        )

    @server.tool
    def add_note(text: str) -> ToolResult:
        """Answer with text only; the change itself is a kept flag."""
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

    return server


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
    )


if __name__ == "__main__":
    main()
