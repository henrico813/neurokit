"""Runs an app for people in a chat app: ``neurokit app-provider start``.

start runs inside the Hermes container and runs Hermes's gateway as its
child. Read ``start_app`` first, then ``run_gateway``.
"""

import os
import shutil
import signal
import subprocess
from pathlib import Path
from typing import TextIO

from neurokit.app.config import (
    AppConfig,
    ConfigError,
    InstallConfig,
    load_app_config,
    load_install_config,
    load_people,
)
from neurokit.broker import Broker, Command
from neurokit.gateway.profile_writer import write_profile
from neurokit.tools import _RefusalError, load_tool_broker

_PROG = "neurokit app-provider start"
_EXIT_REFUSAL = 1
_FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT)


def start_app(app_dir: Path, install_path: Path | None, stderr: TextIO) -> int:
    """Writes the app's Hermes profile and runs the gateway until it stops.

    Call it only after ``check_app`` passes, since it reads the bot token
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
            # The same default as check_app's.
            install_path = Path(
                "~/.config/neurokit-apps", app.name, "install.toml"
            )
        install_path = Path(install_path).expanduser()
        install = load_install_config(install_path)
        people = load_people(install.people)
        load_app_brokers(app_dir, app)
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
    return run_gateway(hermes, profile_dir)


def run_gateway(hermes: str, profile_dir: Path) -> int:
    """Runs ``hermes gateway run`` on the profile; returns its exit code.

    The child gets only PATH, HOME, LANG and HERMES_HOME, and SIGTERM and
    SIGINT pass on to it. A child killed by signal N gives 128 + N.

    Args:
        hermes: The path of the hermes program.
        profile_dir: The Hermes profile folder, passed to the child as
            HERMES_HOME.

    Returns:
        The child's exit code, or 128 plus the signal number when a signal
        killed it.
    """
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HERMES_HOME": str(profile_dir),
    }
    for name in ("HOME", "LANG"):
        if name in os.environ:
            env[name] = os.environ[name]
    # Its own process group, so a Ctrl-C in the terminal reaches the
    # child once, through start, not twice.
    child = subprocess.Popen(
        [hermes, "gateway", "run"], env=env, process_group=0
    )

    def forward_signal(signum: int, _frame: object) -> None:
        """Sends the signal start got on to the gateway.

        run_gateway installs it for SIGTERM and SIGINT while the child runs,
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


def load_app_brokers(app_dir: Path, app: AppConfig) -> list[Broker]:
    """Loads the app's in-process tools, with app.toml's approve marks.

    Each name in approve, such as ``clear_notes``, marks that command for
    approval.

    Args:
        app_dir: The app folder that holds app.toml and the tool files.
        app: The parsed app.toml.

    Returns:
        One Broker for each tool, in app.toml order.

    Raises:
        ConfigError: A tool is behind an MCP server, a tool file does not
            load, or an approve name is no command.
    """
    app_toml = app_dir / "app.toml"
    brokers = []
    for index, tool in enumerate(app.tools):
        if tool.path is None:
            raise ConfigError(
                f"{app_toml}: tools.{index}: tools behind an MCP server are "
                "not supported by start yet"
            )
        try:
            brokers.append(load_tool_broker(app_dir / tool.path))
        except _RefusalError as error:
            raise ConfigError(str(error)) from error
    unknown = set(app.approve)
    for broker in brokers:
        for name, command in broker.commands.items():
            if command.function.__name__ in app.approve:
                settings = {**command.settings, "approval": True}
                broker.commands[name] = Command(command.function, settings)
                unknown.discard(command.function.__name__)
    if unknown:
        raise ConfigError(
            f"{app_toml}: approve: no command is named "
            f"{', '.join(sorted(unknown))}"
        )
    return brokers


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
