"""Runs an app for people in a chat app: ``neurokit gateway start``.

start runs inside the Hermes container and runs Hermes's gateway as its
child. Read ``start_app`` first, then ``_run_gateway``.
"""

import json
import os
import shutil
import signal
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from neurokit.app.config import (
    AppConfig,
    ConfigError,
    InstallConfig,
    ToolRef,
    load_app_config,
    load_install_config,
    load_people,
)
from neurokit.broker import Broker, Command
from neurokit.gateway.profile_writer import write_profile
from neurokit.tools import _RefusalError, load_tool_broker

if TYPE_CHECKING:
    from neurokit.app.server_calls import ServerTool

_PROG = "neurokit gateway start"
_EXIT_REFUSAL = 1
_FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT)
# Hermes writes its log here, under install.toml's data_dir, rather than
# to the container's output.
GATEWAY_LOG = Path("hermes", "logs", "gateway.log")


def start_app(app_dir: Path, install_path: Path | None, stderr: TextIO) -> int:
    """Writes the app's Hermes profile and runs the gateway until it stops.

    Call it only after ``_check_app`` passes, since it reads the bot token
    without checking it.

    Args:
        app_dir: The app folder that holds app.toml.
        install_path: The install.toml to read. None means the default
            path under ``~/.config/neurokit-apps``.
        stderr: The stream that receives one line for a setup problem.

    Returns:
        The gateway's exit code, or 1 after a setup problem.
    """
    try:
        app = load_app_config(app_dir / "app.toml")
        if install_path is None:
            # The same default as _check_app's.
            install_path = Path(
                "~/.config/neurokit-apps", app.name, "install.toml"
            )
        install_path = Path(install_path).expanduser()
        install = load_install_config(install_path)
        # First, so neurokit restart's poll 3 s after the restart rarely reads
        # the last start's Connected as line.
        _move_gateway_log(install.data_dir / GATEWAY_LOG)
        people = load_people(install.people)
        load_app_tools(app_dir, app, os.environ)
        _check_model(install_path, install)
    except ConfigError as error:
        return _refuse(str(error), stderr)
    hermes = shutil.which("hermes", path=os.environ.get("PATH"))
    if hermes is None:
        return _refuse(
            "hermes is not on PATH; run start inside the Hermes container",
            stderr,
        )
    profile_dir = install.data_dir / "hermes"
    try:
        write_profile(
            profile_dir,
            app_dir=app_dir,
            install_path=install_path,
            app=app,
            install=install,
            people=people,
        )
    except (ConfigError, OSError) as error:
        return _refuse(str(error), stderr)
    server_names = [
        name
        for tool in app.tools
        if tool.path is None
        for name in (tool.server_url_env, tool.server_token_env)
    ]
    return _run_gateway(hermes, profile_dir, server_names)


def _run_gateway(
    hermes: str, profile_dir: Path, passed_names: Iterable[str] = ()
) -> int:
    """Runs ``hermes gateway run`` on the profile; returns its exit code.

    The child gets only PATH, HOME, LANG, HERMES_HOME and each variable in
    passed_names. SIGTERM and SIGINT pass on to it.

    Args:
        hermes: The path of the hermes program.
        profile_dir: The Hermes profile folder, passed to the child as
            HERMES_HOME.
        passed_names: More variables the child gets when they are set,
            such as an MCP server's URL and token variables.

    Returns:
        The child's exit code, or 128 plus the signal number when a signal
        killed it.
    """
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HERMES_HOME": str(profile_dir),
    }
    for name in ("HOME", "LANG", *passed_names):
        if name in os.environ:
            env[name] = os.environ[name]
    # Its own process group, so a Ctrl-C in the terminal reaches the
    # child once, through start, not twice.
    child = subprocess.Popen(
        [hermes, "gateway", "run"], env=env, process_group=0
    )

    def forward_signal(signum: int, _frame: object) -> None:
        """Sends the signal start got on to the gateway.

        _run_gateway installs it for SIGTERM and SIGINT while the child runs,
        so a Ctrl-C reaches the child once.

        Args:
            signum: The number of the signal that arrived.
            _frame: The interrupted stack frame, which is not used.
        """
        child.send_signal(signum)

    old_handlers = {
        signum: signal.signal(signum, forward_signal)
        for signum in _FORWARDED_SIGNALS
    }
    try:
        code = child.wait()
    finally:
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)
    return 128 - code if code < 0 else code


@dataclass(frozen=True)
class AppTools:
    """The app's in-process tools and its commands behind MCP servers.

    ``server_commands`` maps each such command, such as ``open_link``, to
    the server tool that runs it.
    """

    local_tools: list[Broker]
    server_commands: Mapping[str, "ServerTool"]


def load_app_tools(
    app_dir: Path, app: AppConfig, environ: Mapping[str, str]
) -> AppTools:
    """Loads the app's tools, with app.toml's approve marks.

    A tool behind an MCP server loads from its tools file. Each name in
    approve, such as ``clear_notes``, marks that in-process command for
    approval.

    Args:
        app_dir: The app folder that holds app.toml and the tool files.
        app: The parsed app.toml.
        environ: The variables that hold each server's URL and token.

    Returns:
        The in-process tools, in app.toml order, and each command behind
        an MCP server.

    Raises:
        ConfigError: A tool does not load, two tools share a command name,
            an in-process command returns files, or an approve name is no
            in-process command.
    """
    app_toml = app_dir / "app.toml"
    brokers = []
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
            brokers.append(load_tool_broker(app_dir / tool.path))
        except _RefusalError as error:
            raise ConfigError(str(error)) from error
    unknown = set(app.approve)
    for broker in brokers:
        for name, command in broker.commands.items():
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
                broker.commands[name] = Command(command.function, settings)
                unknown.discard(command.function.__name__)
    on_server = sorted(unknown & server_commands.keys())
    if on_server:
        raise ConfigError(
            f"{app_toml}: approve: {', '.join(on_server)} runs behind an "
            "MCP server, which cannot ask for approval"
        )
    if unknown:
        raise ConfigError(
            f"{app_toml}: approve: no command is named "
            f"{', '.join(sorted(unknown))}"
        )
    return AppTools(local_tools=brokers, server_commands=server_commands)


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


def _move_gateway_log(log: Path) -> None:
    """Renames the last start's gateway.log to gateway.log.1.

    neurokit status then reads only this start's "Connected as" line.

    Args:
        log: The gateway.log path.

    Raises:
        ConfigError: When the file exists but cannot be renamed.
    """
    try:
        log.replace(log.with_name("gateway.log.1"))
    except FileNotFoundError:
        pass
    except OSError as error:
        raise ConfigError(f"cannot move {log}: {error.strerror}") from error


def _check_model(install_path: Path, install: InstallConfig) -> None:
    """Raises ConfigError for no model, or an unset variable it names.

    start_app calls it after the config loads and before it looks for
    hermes, so a missing model fails early.

    Args:
        install_path: The install.toml file, named in each error message.
        install: The parsed install.toml.

    Raises:
        ConfigError: The model is not set, or a variable that install.toml
            names is unset or empty.
    """
    if install.model is None:
        raise ConfigError(f"{install_path}: model is not set; start needs one")
    named = (
        ("model_url_env", install.model_url_env),
        ("gateway.model_key_env", install.gateway.model_key_env),
    )
    for field, variable in named:
        if variable is not None and not os.environ.get(variable):
            raise ConfigError(
                f"{install_path}: {field}: {variable} is unset or empty"
            )


def _refuse(line: str, stderr: TextIO) -> int:
    """Prints the refusal line with start's prefix; returns 1.

    start_app calls it for each setup problem, so the user sees one line
    instead of a traceback.

    Args:
        line: The reason for the refusal, without the prefix.
        stderr: The stream that receives the line.

    Returns:
        The exit code for a refusal, which is always 1.
    """
    print(f"{_PROG}: {line}", file=stderr)
    return _EXIT_REFUSAL
