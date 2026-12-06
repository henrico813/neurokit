"""The ``neurokit init`` and ``neurokit gateway start`` commands.

Read ``run_gateway_start`` and ``_check_app`` first, then ``start_app``
in ``app_runtime``.
"""

import contextlib
import json
import os
from argparse import Namespace
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from neurokit.app.app_runtime import start_app
from neurokit.app.config import (
    AppConfig,
    DEFAULT_PEOPLE,
    ConfigError,
    InstallConfig,
    People,
    is_valid_app_or_person_name,
    is_valid_env_variable_name,
    load_app_config,
    load_install_config,
    load_people,
    quote_toml_string,
)
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.main import GATEWAY_START_USAGE, INIT_USAGE
from neurokit.gateway.profile import CHAT_APPS

_INIT_PROG = "neurokit init"
_START_PROG = "neurokit gateway start"
_NEXT_STEPS = """The app starts once it has channels and an admin. Next, run:
  neurokit auth place
  neurokit auth grant <person>
  neurokit auth admin <person>"""

# The starting files init writes; the admin edits them afterwards. Each
# value, and the chat app key in the table header, goes through
# quote_toml_string, because TOML rejects some raw text.
_APP_TOML = """format = 1
name = {name}
instructions = "Describe what this app does."
tools = []
"""
_INSTALL_TOML = """format = 1
people = {people}
data_dir = {data_dir}

[gateway.chat_apps.{chat_app}]
token_env = {token_env}
channels = []
"""

# The model reads the instructions on every turn, so each byte costs
# tokens on every message.
_MAX_INSTRUCTIONS_BYTES = 8 * 1024

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2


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
            install_path = _resolve_default_install(app.name)
        else:
            install_path = Path(install_path).expanduser()
        install = load_install_config(install_path)
        people = load_people(install.people)
    except ConfigError as error:
        return _CheckReport((str(error),), ())
    refusals = _find_chat_app_problems(install_path, install, people)
    refusals += _find_server_problems(app_dir, app)
    refusals += _find_output_folder_problems(
        app_dir, app, install_path, install
    )
    warnings = []
    size = len(app.instructions.encode())
    if size > _MAX_INSTRUCTIONS_BYTES:
        warnings.append(
            f"{app_dir / 'app.toml'}: instructions are {size} bytes, over "
            f"the {_MAX_INSTRUCTIONS_BYTES}-byte limit; the model reads "
            "them on every turn"
        )
    return _CheckReport(tuple(refusals), tuple(warnings))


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
    parser = FlagParser(_START_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_START_PROG}: {error}", file=stderr)
        print(GATEWAY_START_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    report = _check_app(flags.app_dir, flags.install)
    if _print_problems(_START_PROG, report, stderr):
        return _EXIT_REFUSAL
    return start_app(flags.app_dir, flags.install, stderr)


def run_init(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``neurokit init``; returns its exit code.

    Args:
        args: The words after ``init``.
        stdout: Where help text and the next steps are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 for help, 2 for bad arguments, and otherwise the exit code of
        _init_app.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(INIT_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_INIT_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--chat-app", required=True)
    parser.add_argument("--token-env", required=True)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_INIT_PROG}: {error}", file=stderr)
        print(INIT_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    return _init_app(flags, stdout, stderr)


def _init_app(flags: Namespace, stdout: TextIO, stderr: TextIO) -> int:
    """Writes app.toml and install.toml, then prints the auth steps.

    Refuses and writes nothing when the folder's name or a flag value is
    bad, or app.toml or install.toml already exists. A failed write removes
    what this run created, so the same command can be run again. No check
    runs, since the app has no admin until ``neurokit auth admin``.

    Args:
        flags: The parsed init flags: the app folder, ``chat_app``,
            ``token_env`` and ``install``.
        stdout: Where the written paths and the next steps go.
        stderr: Where refusals and write failures are printed.

    Returns:
        0 once both files are written, or 1 when a refusal or write
        failure stops init.
    """
    # resolve() names the real folders for "init ." and "init ..".
    app_dir = flags.app_dir.resolve()
    name = app_dir.name
    refusal = _find_flag_refusal(flags, name)
    if refusal is not None:
        print(f"{_INIT_PROG}: {refusal}", file=stderr)
        return _EXIT_REFUSAL
    app_path = app_dir / "app.toml"
    people_path = Path(DEFAULT_PEOPLE).expanduser()
    install_path = (
        _resolve_default_install(name)
        if flags.install is None
        else Path(flags.install).expanduser()
    )
    if install_path.resolve() in (app_path.resolve(), people_path.resolve()):
        print(
            f"{_INIT_PROG}: --install {install_path} is app.toml or the "
            "people file; pick another path",
            file=stderr,
        )
        return _EXIT_REFUSAL
    for path in (app_path, install_path):
        if os.path.lexists(path):
            print(f"{_INIT_PROG}: {path} already exists", file=stderr)
            return _EXIT_REFUSAL
    files = [
        (app_path, _APP_TOML.format(name=quote_toml_string(name))),
        (install_path, _render_install_toml(flags, name)),
    ]
    try:
        _write_new_files(files)
    except FileExistsError as error:
        print(f"{_INIT_PROG}: {error.filename} already exists", file=stderr)
        return _EXIT_REFUSAL
    except OSError as error:
        print(
            f"{_INIT_PROG}: cannot write {error.filename}: {error.strerror}",
            file=stderr,
        )
        return _EXIT_REFUSAL
    print(f"{_INIT_PROG}: wrote {app_path} and {install_path}", file=stdout)
    print(_NEXT_STEPS, file=stdout)
    return _EXIT_SUCCESS


def _find_flag_refusal(flags: Namespace, name: str) -> str | None:
    """Returns the first line refusing the app name or a flag, else None.

    No line repeats a --token-env value, which may be a pasted token.

    Args:
        flags: The parsed init flags.
        name: The app name, which is the app folder's name.

    Returns:
        The refusal text, or None when every value is acceptable.
    """
    if not is_valid_app_or_person_name(name):
        return (
            f"app name {name} must start with a lowercase letter and use "
            "only a-z, 0-9 and -"
        )
    if flags.chat_app not in CHAT_APPS:
        return (
            f"--chat-app {flags.chat_app}: this neurokit supports "
            f"{', '.join(CHAT_APPS)}"
        )
    if not is_valid_env_variable_name(flags.token_env):
        return "--token-env is not a variable name, such as NOTES_BOT_TOKEN"
    return None


def _render_install_toml(flags: Namespace, name: str) -> str:
    """Returns the text of install.toml for the app called name.

    The data folder is ~/.local/state/<name>, and the people file is the
    default one.

    Args:
        flags: The parsed init flags, which give the chat app and the
            token variable.
        name: The app name, used in the data folder's path.

    Returns:
        The install.toml text.
    """
    return _INSTALL_TOML.format(
        people=quote_toml_string(DEFAULT_PEOPLE),
        data_dir=quote_toml_string(f"~/.local/state/{name}"),
        chat_app=quote_toml_string(flags.chat_app),
        token_env=quote_toml_string(flags.token_env),
    )


def _write_new_files(files: Sequence[tuple[Path, str]]) -> None:
    """Creates each file and its missing folders, in order.

    Each file is created only when absent. When any step fails, it removes
    the files and folders this call created, never one that existed before,
    and raises the error again, naming the current file when it names none.

    Args:
        files: Pairs of a file path and the text to write to it.

    Raises:
        BaseException: The error from the failed step, raised again.
    """
    created_files: list[Path] = []
    created_folders: list[Path] = []
    try:
        for path, text in files:
            for folder in _list_missing_folders(path.parent):
                folder.mkdir()
                created_folders.append(folder)
            with open(path, "x", encoding="utf-8") as file:
                # Listed before the write, so a partial file is removed too.
                created_files.append(path)
                file.write(text)
    except BaseException as error:
        _remove_created(created_files, created_folders)
        # A failure at close, such as a full disk, names no file.
        if isinstance(error, OSError) and error.filename is None:
            error.filename = path
        raise


def _list_missing_folders(folder: Path) -> list[Path]:
    """Returns folder and its missing parents, the topmost first.

    The walk stops at the first folder that exists, so folders above it
    are never listed.

    Args:
        folder: The folder that should exist after creation.

    Returns:
        The missing folders, topmost first.
    """
    missing: list[Path] = []
    while not os.path.lexists(folder):
        missing.append(folder)
        folder = folder.parent
    return missing[::-1]


def _remove_created(files: list[Path], folders: list[Path]) -> None:
    """Removes the files and folders just created, newest first.

    A folder that now holds another file stays.

    Args:
        files: The files that _write_new_files created.
        folders: The folders that _write_new_files created, topmost first.
    """
    for path in reversed(files):
        with contextlib.suppress(OSError):
            path.unlink()
    for folder in reversed(folders):
        with contextlib.suppress(OSError):
            folder.rmdir()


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


def _resolve_default_install(name: str) -> Path:
    """Returns the install.toml that init and start use by default.

    Each app has its own folder under ~/.config/neurokit-apps.

    Args:
        name: The app name.

    Returns:
        The path with ``~`` expanded.
    """
    return Path("~/.config/neurokit-apps", name, "install.toml").expanduser()


def _find_chat_app_problems(
    install_path: Path, install: InstallConfig, people: People
) -> list[str]:
    """Returns the refusals about install.toml's chat apps.

    It refuses an install.toml with no chat app table, and a chat app that
    is not in CHAT_APPS, has an unset or empty token or channels
    variable, or has no admin ID in people.toml.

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
