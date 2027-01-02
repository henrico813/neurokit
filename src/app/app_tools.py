"""Loads the tools an app lists in app.toml.

Read ``load_app_tools`` first. ``neurokit gateway start`` calls it to
check the tools, and the gateway plugin calls it to offer them.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from neurokit.app.config import AppConfig, ConfigError, ToolRef
from neurokit.tool import Command, Tool
from neurokit.tools import _RefusalError, load_tool

if TYPE_CHECKING:
    from neurokit.app.server_calls import ServerTool


@dataclass(frozen=True)
class AppTools:
    """The app's in-process tools and its commands behind MCP servers.

    ``server_commands`` maps each such command, such as ``open_link``, to
    the server tool that runs it. ``approved_server_commands`` holds the
    server command names listed under ``approve`` in app.toml.
    """

    local_tools: list[Tool]
    server_commands: Mapping[str, "ServerTool"]
    approved_server_commands: frozenset[str] = frozenset()


def load_app_tools(
    app_dir: Path, app: AppConfig, environ: Mapping[str, str]
) -> AppTools:
    """Loads the app's tools, with app.toml's approve marks.

    A tool behind an MCP server loads from its tools file. Each name in
    approve, such as ``clear_notes`` or ``open_link``, marks that
    in-process or server command for approval.

    Args:
        app_dir: The app folder that holds app.toml and the tool files.
        app: The parsed app.toml.
        environ: The variables that hold each server's URL and token.

    Returns:
        The in-process tools, in app.toml order, each command behind an
        MCP server, and the server commands listed in approve.

    Raises:
        ConfigError: A tool does not load, two tools share a command name,
            an in-process command returns files, or an approve name is no
            command of the app.
    """
    app_toml = app_dir / "app.toml"
    local_tools = []
    server_commands: dict[str, ServerTool] = {}
    for index, tool in enumerate(app.tools):
        if tool.path is None:
            server_tool = _load_server_tool(app_dir, index, tool, environ)
            for name in server_tool.commands:
                if name in server_commands:
                    raise ConfigError(
                        f"{app_toml}: tools.{index}: {name} is in an "
                        "earlier tool too; rename one"
                    )
                server_commands[name] = server_tool
            continue
        try:
            local_tools.append(load_tool(app_dir / tool.path))
        except _RefusalError as error:
            raise ConfigError(str(error)) from error
    unknown = set(app.approve)
    for local_tool in local_tools:
        for name, command in local_tool.commands.items():
            if command.function.__name__ in server_commands:
                raise ConfigError(
                    f"{app_toml}: {command.function.__name__} is in process "
                    "and behind an MCP server; rename one"
                )
            if command.settings["returns_files"]:
                raise ConfigError(
                    f"{app_toml}: {command.function.__name__} returns files, "
                    "so it must run behind an MCP server"
                )
            if command.function.__name__ in app.approve:
                settings = {**command.settings, "approval": True}
                local_tool.commands[name] = Command(command.function, settings)
                unknown.discard(command.function.__name__)
    approved_server = frozenset(unknown & server_commands.keys())
    unknown -= approved_server
    if unknown:
        raise ConfigError(
            f"{app_toml}: approve: no command is named "
            f"{', '.join(sorted(unknown))}"
        )
    return AppTools(
        local_tools=local_tools,
        server_commands=server_commands,
        approved_server_commands=approved_server,
    )


def _load_server_tool(
    app_dir: Path, index: int, tool: ToolRef, environ: Mapping[str, str]
) -> "ServerTool":
    """Loads one server entry of app.toml.

    Args:
        app_dir: The app folder that holds app.toml.
        index: The entry's place in app.toml's tools, named in errors.
        tool: The entry, with its tools file and variable names.
        environ: The variables that hold the server's URL and token.

    Returns:
        The server's URL, token and commands.

    Raises:
        ConfigError: The tools file is missing or malformed, or a variable
            is unset or empty. The message names the tools entry.
    """
    # Imported here, so check and init run without the mcp extra.
    from neurokit.app.server_calls import load_server_tool

    where = f"{app_dir / 'app.toml'}: tools.{index}"
    try:
        return load_server_tool(tool, app_dir, environ)
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ConfigError(
            f"{where}: {tool.tools_file} is not a tools file"
        ) from error
    except (OSError, ValueError) as error:
        raise ConfigError(f"{where}: {error}") from error
