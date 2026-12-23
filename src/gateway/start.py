"""``neurokit gateway start``: check an app, then run it for a chat app.

start runs inside the Hermes container and runs Hermes's gateway as its
child. Read ``run_gateway_start`` first, then ``_check_app``,
``start_app`` and ``_run_gateway``.
"""

import json
import os
import shutil
import signal
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from neurokit.app.app_tools import load_app_tools
from neurokit.app.config import (
    AppConfig,
    ConfigError,
    InstallConfig,
    People,
    load_app_config,
    load_install_config,
    load_people,
    read_answer_without_mention,
    read_model,
    resolve_default_install,
)
from neurokit.cli.commands import GATEWAY_START_USAGE
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.gateway.profile import CHAT_APP_BLOCKS, CHAT_APPS, GATEWAY_LOG
from neurokit.gateway.profile_writer import write_profile

_PROG = "neurokit gateway start"
_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2
_FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT)
# The model reads the instructions on every turn, so each byte costs
# tokens on every message.
_MAX_INSTRUCTIONS_BYTES = 8 * 1024
# Hermes ends a chat turn after this long with no activity, its
# HERMES_AGENT_TIMEOUT default. A longer call could end there with no
# error from NeuroKit.
_MAX_CALL_SECONDS = 30 * 60


def run_gateway_start(
    args: Sequence[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``neurokit gateway start``; returns its exit code.

    After a check with no refusal, returns the gateway's exit code.

    Args:
        args: The words after ``gateway start``.
        stdout: Where help text is printed.
        stderr: Where check lines and usage mistakes are printed.

    Returns:
        0 for help, 1 for a refusal, 2 for bad arguments, and otherwise
        the gateway's exit code.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(GATEWAY_START_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_PROG}: {error}", file=stderr)
        print(GATEWAY_START_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    report = _check_app(flags.app_dir, flags.install)
    if _print_problems(_PROG, report, stderr):
        return _EXIT_REFUSAL
    return start_app(flags.app_dir, flags.install, stderr)


@dataclass(frozen=True)
class _CheckReport:
    """The lines ``neurokit gateway start`` prints first, split by kind.

    Start refuses when ``refusals`` holds a line, and starts otherwise,
    even with warnings.
    """

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]


def _check_app(app_dir: Path, install_path: Path | None) -> _CheckReport:
    """Returns one line per setup problem, each a refusal or a warning.

    Files are checked in order, and one that does not load ends the check
    with one line naming that file. The admin fixes it and starts
    again. Nothing here checks that Hermes is installed.

    Args:
        app_dir: The app folder that holds app.toml.
        install_path: The install.toml to check, or None for the default
            one under ~/.config/neurokit-apps/<app name>/.

    Returns:
        A _CheckReport with the refusals and the warnings.
    """
    try:
        app = load_app_config(app_dir / "app.toml")
        if install_path is None:
            install_path = resolve_default_install(app.name)
        else:
            install_path = Path(install_path).expanduser()
        install = load_install_config(install_path)
        people = load_people(install.people)
    except ConfigError as error:
        return _CheckReport((str(error),), ())
    refusals = _find_gateway_problems(install_path, install, people)
    refusals += _find_server_problems(app_dir, app)
    refusals += _find_output_folder_problems(
        app_dir, app, install_path, install
    )
    refusals += _find_call_limit_problems(app_dir, app, install_path, install)
    refusals += _find_long_call_limits(install_path, install)
    warnings = []
    size = len(app.instructions.encode())
    if size > _MAX_INSTRUCTIONS_BYTES:
        warnings.append(
            f"{app_dir / 'app.toml'}: instructions are {size} bytes, over "
            f"the {_MAX_INSTRUCTIONS_BYTES}-byte limit; the model reads "
            "them on every turn"
        )
    return _CheckReport(tuple(refusals), tuple(warnings))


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


def _print_problems(prog: str, report: _CheckReport, stderr: TextIO) -> bool:
    """Prints a report's refusals and warnings; tells whether it refused.

    Warnings print but do not count as a refusal.

    Args:
        prog: The name printed before each line.
        report: The check's refusals and warnings.
        stderr: Where the lines are printed.

    Returns:
        True when the report has a refusal, otherwise False.
    """
    for line in report.refusals:
        print(f"{prog}: {line}", file=stderr)
    for line in report.warnings:
        print(f"{prog}: warning: {line}", file=stderr)
    return bool(report.refusals)


def _find_gateway_problems(
    install_path: Path, install: InstallConfig, people: People
) -> list[str]:
    """Returns the refusals about install.toml's [gateway] table.

    It refuses an install.toml with no chat app table, and a chat app that
    is not in CHAT_APPS, has an unset or empty token or channels
    variable, leaves out a setting its CHAT_APP_BLOCKS entry names, or has
    no admin ID in people.toml. It also refuses an
    answer_without_mention_env variable that is not true or false.

    Args:
        install_path: The install.toml path, named in each line.
        install: The parsed install.toml.
        people: The parsed people.toml.

    Returns:
        One refusal line per problem, or an empty list.
    """
    if not install.gateway.chat_apps:
        return [
            f"{install_path}: no [gateway.chat_apps.<name>] table, so no "
            "chat app can reach the app"
        ]
    # A people ID leads with the platform, which is a chat app name.
    admin_platforms = {
        platform_id.partition(":")[0]
        for platform_id, person in people.by_platform_id.items()
        if person.role == "admin"
    }
    problems = []
    for name, chat_app in sorted(install.gateway.chat_apps.items()):
        if name not in CHAT_APPS:
            problems.append(
                f"{install_path}: chat app {name} has no entry in the chat "
                f"app table; this neurokit supports {', '.join(CHAT_APPS)}"
            )
            continue
        if not os.environ.get(chat_app.token_env):
            problems.append(
                f"{install_path}: chat app {name}: {chat_app.token_env} is "
                "unset or empty, so Hermes cannot sign in the bot"
            )
        for key in CHAT_APP_BLOCKS[name].settings_env:
            if not getattr(chat_app, key):
                problems.append(
                    f"{install_path}: chat app {name}: {key} is not set, "
                    "so Hermes cannot sign in the bot"
                )
        channels_env = chat_app.channels_env
        if channels_env is not None and not os.environ.get(channels_env):
            problems.append(
                f"{install_path}: chat app {name}: {channels_env} is "
                "unset or empty, so the bot's channels are unknown"
            )
        if name not in admin_platforms:
            problems.append(
                f"{install.people}: no admin has a {name}: ID, which leaves "
                f"/yolo and /approvals open to everyone on {name}"
            )
    try:
        read_answer_without_mention(install.gateway, os.environ)
    except ConfigError as error:
        problems.append(
            f"{install_path}: gateway.answer_without_mention_env: {error}"
        )
    return problems


def _find_server_problems(app_dir: Path, app: AppConfig) -> list[str]:
    """Returns a refusal for each unset or empty variable of a server entry.

    The app reads its MCP server's URL and token from these variables.

    Args:
        app_dir: The app folder, named in each line.
        app: The parsed app.toml.

    Returns:
        One refusal line per unset variable, or an empty list.
    """
    problems = []
    for index, tool in enumerate(app.tools):
        if tool.path is not None:
            continue
        for name in (tool.server_url_env, tool.server_token_env):
            if not os.environ.get(name):
                problems.append(
                    f"{app_dir / 'app.toml'}: tools.{index}: {name} is "
                    "unset or empty, so the app cannot reach its MCP server"
                )
    return problems


def _find_output_folder_problems(
    app_dir: Path, app: AppConfig, install_path: Path, install: InstallConfig
) -> list[str]:
    """Returns a refusal for each files tool with no output folder.

    The gateway finds a server tool's returned files only in the folder
    that install.toml's ``tool_output_dirs`` names for it. A tools file
    that cannot be read is skipped here, since start refuses it by name.

    Args:
        app_dir: The app folder that each tools file path is relative to.
        app: The parsed app.toml.
        install_path: The install.toml path, named in each line.
        install: The parsed install.toml.

    Returns:
        One refusal line per tool, or an empty list.
    """
    problems = []
    for tool in app.tools:
        if tool.path is not None:
            continue
        try:
            tools_file = json.loads((app_dir / tool.tools_file).read_text())
            name = tools_file["tool"]
            results = {entry["result"] for entry in tools_file["commands"]}
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if "files" in results and name not in install.tool_output_dirs:
            problems.append(
                f"{install_path}: tool_output_dirs: {name} returns files but "
                "has no output folder, so its files cannot reach the chat"
            )
    return problems


def _find_call_limit_problems(
    app_dir: Path, app: AppConfig, install_path: Path, install: InstallConfig
) -> list[str]:
    """Returns a refusal for each tool_call_seconds name with no server tool.

    A misspelt name would leave the real tool at the 120-second default.
    An in-process tool's name is refused too, since only a call to an MCP
    server has this limit. When a tools file cannot be read, this returns
    no lines, since start refuses that file by name.

    Args:
        app_dir: The app folder that each tools file path is relative to.
        app: The parsed app.toml.
        install_path: The install.toml path, named in each line.
        install: The parsed install.toml.

    Returns:
        One refusal line per unknown name, or an empty list.
    """
    server_tools = set()
    for tool in app.tools:
        if tool.path is not None:
            continue
        try:
            tools_file = json.loads((app_dir / tool.tools_file).read_text())
            server_tools.add(tools_file["tool"])
        except (OSError, ValueError, KeyError, TypeError):
            return []
    unknown = sorted(install.tool_call_seconds.keys() - server_tools)
    return [
        f"{install_path}: tool_call_seconds: {name} is not a tool on the "
        "app's MCP servers, so its limit is unused"
        for name in unknown
    ]


def _find_long_call_limits(
    install_path: Path, install: InstallConfig
) -> list[str]:
    """Returns a refusal for each tool_call_seconds limit over 30 minutes.

    Hermes can end a chat turn at 30 minutes, and the person would then
    get no error from NeuroKit.

    Args:
        install_path: The install.toml path, named in each line.
        install: The parsed install.toml.

    Returns:
        One refusal line per limit over _MAX_CALL_SECONDS, or an empty
        list.
    """
    return [
        f"{install_path}: tool_call_seconds: {name} is {seconds} seconds, "
        f"over the {_MAX_CALL_SECONDS}-second limit; Hermes can end a chat "
        f"turn after {_MAX_CALL_SECONDS // 60} minutes, so a longer call "
        "can fail with no error"
        for name, seconds in sorted(install.tool_call_seconds.items())
        if seconds > _MAX_CALL_SECONDS
    ]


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
    if install.model_env is not None:
        if read_model(install, os.environ) is None:
            raise ConfigError(
                f"{install_path}: model_env: {install.model_env} is unset "
                "or empty"
            )
    elif install.model is None:
        raise ConfigError(
            f"{install_path}: model is not set; set model or model_env"
        )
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
