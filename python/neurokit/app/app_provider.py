"""App provider mode, which runs an app for people in a chat app.

It has four subcommands, ``check``, ``init``, ``start`` and
``write-people``. Read ``main`` and ``_check_app`` first, then
``start_app`` in ``app_runtime``.
"""

import contextlib
import json
import os
import re
from argparse import Namespace
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from neurokit.access.people_file import PeopleFileFormat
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
    read_people_format,
)
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.gateway.profile import CHAT_APP_BLOCKS, CHAT_APPS

_CHECK_PROG = "neurokit app-provider check"
_INIT_PROG = "neurokit app-provider init"
_START_PROG = "neurokit app-provider start"
_WRITE_PEOPLE_PROG = "neurokit app-provider write-people"
_USAGE = """usage: neurokit app-provider check <app folder> [--install <file>]
       neurokit app-provider init <app folder> --chat-app <name>
           --token-env <VAR> --admin-id <id> [--channel <id>]...
           [--install <file>]
       neurokit app-provider start <app folder> [--install <file>]
       neurokit app-provider write-people <people file>
           --chat-app <name> --ids-env <VAR>

Sets up, checks or starts an app people use through a chat app, or
writes its people file.

In app provider mode, neurokit runs an app on Hermes, and people use
the app through a chat app, such as Discord."""
_CHECK_USAGE = """usage: neurokit app-provider check <app folder> [--install <file>]
Checks the app folder's app.toml, the install.toml and the people.toml
that file names, and prints one line per problem. Without --install it
reads ~/.config/neurokit-apps/<app name>/install.toml. It does not
check that Hermes is installed.

In app provider mode, neurokit runs an app on Hermes, and people use
the app through a chat app, such as Discord."""
_INIT_USAGE = """usage: neurokit app-provider init <app folder> --chat-app <name>
           --token-env <VAR> --admin-id <id> [--channel <id>]...
           [--install <file>]
Writes app.toml in the app folder, whose name becomes the app name,
and install.toml under ~/.config/neurokit-apps/<app name>/ or at
--install; a missing app folder is created. When the host has no
people.toml yet, writes one holding the one admin named by
--admin-id; otherwise leaves it untouched. Refuses, writing nothing,
a bad folder name or flag value, an existing app.toml or install.toml,
or an --install that names app.toml or people.toml, so it never
overwrites a setup. Then runs the check and prints its lines."""
_START_USAGE = """usage: neurokit app-provider start <app folder> [--install <file>]
Runs inside the Hermes container. Checks the app as check does, writes
the Hermes profile at <data_dir>/hermes, where data_dir is
install.toml's, and runs the Hermes gateway until it stops, then exits
with the gateway's exit code.

In app provider mode, neurokit runs an app on Hermes, and people use
the app through a chat app, such as Discord."""
_WRITE_PEOPLE_USAGE = """usage: neurokit app-provider write-people <people file>
           --chat-app <name> --ids-env <VAR>
Writes the people file from the comma-separated chat app IDs that the
variable VAR holds, such as 111,222. The first ID becomes the admin
and the others users, each named <chat app>-<id>, such as discord-111.
Replaces the file, so a container can run it before each start.
Refuses an unset or empty VAR, and an ID the chat app cannot have.
Replaces only a format 1 people file, never one that neurokit auth
wrote or one it cannot read.
A refused list writes nothing."""

# The starting files init writes; the admin edits them afterwards. Each
# value, and the chat app key in the table header, goes through
# _quote_toml_string, because TOML rejects some raw text.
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
channels = [{channels}]
"""
_PEOPLE_TOML = """format = 1

[[people]]
name = "admin"
role = "admin"
ids = [{platform_id}]
"""

# The model reads the instructions on every turn, so each byte costs
# tokens on every message.
_MAX_INSTRUCTIONS_BYTES = 8 * 1024

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2


@dataclass(frozen=True)
class _CheckReport:
    """The lines ``neurokit app-provider check`` prints, split by kind.

    The command exits 1 when ``refusals`` holds a line, and 0 otherwise,
    even with warnings.
    """

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]


def _check_app(app_dir: Path, install_path: Path | None) -> _CheckReport:
    """Returns one line per setup problem, each a refusal or a warning.

    Files are checked in order, and one that does not load ends the check
    with one line naming that file. The admin fixes it and runs check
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


def main(argv: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``neurokit app-provider <subcommand>``; returns its exit code.

    A refusal returns 1, and start otherwise returns the gateway's exit
    code. A usage mistake prints the usage on stderr and returns 2;
    ``--help`` prints it on stdout and returns 0.

    Args:
        argv: The arguments after ``app-provider``, starting with the
            subcommand name.
        stdout: Where help text is printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        The exit code of the subcommand.
    """
    args = list(argv)
    if args[:1] == ["check"]:
        return _run_check(args[1:], stdout, stderr)
    if args[:1] == ["init"]:
        return _run_init(args[1:], stdout, stderr)
    if args[:1] == ["start"]:
        return _run_start(args[1:], stdout, stderr)
    if args[:1] == ["write-people"]:
        return _run_write_people(args[1:], stdout, stderr)
    if args[-1:] in (["-h"], ["--help"]):
        print(_USAGE, file=stdout)
        return _EXIT_SUCCESS
    print(_USAGE, file=stderr)
    return _EXIT_USAGE_ERROR


def _run_check(args: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``app-provider check``; returns its exit code.

    The start subcommand runs the same _check_app call before it starts the
    app.

    Args:
        args: The arguments after ``check``.
        stdout: Where help text and the all-clear line are printed.
        stderr: Where refusals, warnings and usage mistakes are printed.

    Returns:
        0 when help is printed or there is no refusal, 1 for a refusal,
        or 2 for bad arguments.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(_CHECK_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_CHECK_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_CHECK_PROG}: {error}", file=stderr)
        print(_CHECK_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    report = _check_app(flags.app_dir, flags.install)
    return _print_report(_CHECK_PROG, flags.app_dir, report, stdout, stderr)


def _run_start(args: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``app-provider start``; returns its exit code.

    After a check with no refusal, returns the gateway's exit code.

    Args:
        args: The arguments after ``start``.
        stdout: Where help text is printed.
        stderr: Where check lines and usage mistakes are printed.

    Returns:
        0 for help, 1 for a refusal, 2 for bad arguments, and otherwise
        the gateway's exit code.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(_START_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_START_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_START_PROG}: {error}", file=stderr)
        print(_START_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    report = _check_app(flags.app_dir, flags.install)
    if _print_problems(_START_PROG, report, stderr):
        return _EXIT_REFUSAL
    return start_app(flags.app_dir, flags.install, stderr)


def _run_init(args: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``app-provider init``; returns its exit code.

    Init writes the files first, then _init_app runs the check on them.

    Args:
        args: The arguments after ``init``.
        stdout: Where help text and the kept-people line are printed.
        stderr: Where refusals, check lines and usage mistakes are printed.

    Returns:
        0 for help, 2 for bad arguments, and otherwise the exit code of
        _init_app.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(_INIT_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_INIT_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--chat-app", required=True)
    parser.add_argument("--token-env", required=True)
    parser.add_argument("--admin-id", required=True)
    parser.add_argument("--channel", action="append", default=[])
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_INIT_PROG}: {error}", file=stderr)
        print(_INIT_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    return _init_app(flags, stdout, stderr)


def _run_write_people(args: list[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``app-provider write-people``; returns its exit code.

    Args:
        args: The arguments after ``write-people``.
        stdout: Where help text and the written-file line are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 for help or a written file, 1 for a refusal or a failed write,
        or 2 for bad arguments.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(_WRITE_PEOPLE_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(_WRITE_PEOPLE_PROG)
    parser.add_argument("people", metavar="<people file>", type=Path)
    parser.add_argument("--chat-app", required=True)
    parser.add_argument("--ids-env", required=True)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{_WRITE_PEOPLE_PROG}: {error}", file=stderr)
        print(_WRITE_PEOPLE_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    try:
        ids = _read_listed_ids(flags.chat_app, flags.ids_env)
    except ValueError as error:
        print(f"{_WRITE_PEOPLE_PROG}: {error}", file=stderr)
        return _EXIT_REFUSAL
    people_path = flags.people.expanduser()
    people_format = read_people_format(people_path)
    # type() rather than ==, since True == 1 and 1.0 == 1 in Python.
    is_typed_ids = (
        type(people_format) is int
        and people_format == PeopleFileFormat.TYPED_IDS
    )
    if people_path.exists() and not is_typed_ids:
        print(
            f"{_WRITE_PEOPLE_PROG}: [no-id-input] {people_path} is not a "
            "format 1 people file, such as one neurokit auth wrote; take "
            "write-people out of the gateway's start command",
            file=stderr,
        )
        return _EXIT_REFUSAL
    try:
        people_path.parent.mkdir(parents=True, exist_ok=True)
        people_path.write_text(
            _render_people_toml(flags.chat_app, ids), encoding="utf-8"
        )
    except OSError as error:
        print(
            f"{_WRITE_PEOPLE_PROG}: cannot write {people_path}: "
            f"{error.strerror}",
            file=stderr,
        )
        return _EXIT_REFUSAL
    print(
        f"{_WRITE_PEOPLE_PROG}: wrote {len(ids)} people to {people_path}",
        file=stdout,
    )
    return _EXIT_SUCCESS


def _init_app(flags: Namespace, stdout: TextIO, stderr: TextIO) -> int:
    """Writes the app's files, then runs the check on what it wrote.

    Refuses and writes nothing when the folder's name or a flag value is
    bad, or app.toml or install.toml already exists. A failed write removes
    what this run created, so the same command can be run again. Returns the
    check's exit code, so an unset token variable returns 1 after the writes.

    Args:
        flags: The parsed init flags: the app folder, ``chat_app``,
            ``token_env``, ``admin_id``, ``channel`` and ``install``.
        stdout: Where the kept-people line and the check's lines go.
        stderr: Where refusals and write failures are printed.

    Returns:
        The check's exit code, or 1 when a refusal or write failure
        stops init.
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
            f"{_INIT_PROG}: --install {install_path} is the file init "
            "writes app.toml or people.toml to; pick another path",
            file=stderr,
        )
        return _EXIT_REFUSAL
    for path in (app_path, install_path):
        if os.path.lexists(path):
            print(f"{_INIT_PROG}: {path} already exists", file=stderr)
            return _EXIT_REFUSAL
    files = [
        (app_path, _APP_TOML.format(name=_quote_toml_string(name))),
        (install_path, _render_install_toml(flags, name)),
    ]
    keeps_people = os.path.lexists(people_path)
    if not keeps_people:
        platform_id = f"{flags.chat_app}:{flags.admin_id}"
        files.append(
            (
                people_path,
                _PEOPLE_TOML.format(
                    platform_id=_quote_toml_string(platform_id)
                ),
            )
        )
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
    if keeps_people:
        print(f"{_INIT_PROG}: keeping {people_path}", file=stdout)
    report = _check_app(app_dir, install_path)
    return _print_report(_INIT_PROG, app_dir, report, stdout, stderr)


def _read_listed_ids(chat_app: str, ids_env: str) -> list[str]:
    """Returns the chat app IDs in the variable ids_env, in their order.

    No message repeats the variable's value, since a mistyped name such
    as DISCORD_TOKEN would point at a secret.

    Args:
        chat_app: The --chat-app value, such as ``discord``.
        ids_env: The --ids-env value, the variable's name.

    Returns:
        The IDs with the spaces around each one removed.

    Raises:
        ValueError: When chat_app is not supported, ids_env is not a
            variable name, the variable is unset or empty, or an item
            is not a valid ID on that chat app.
    """
    if chat_app not in CHAT_APPS:
        raise ValueError(
            f"--chat-app {chat_app}: this neurokit supports "
            f"{', '.join(CHAT_APPS)}"
        )
    if not is_valid_env_variable_name(ids_env):
        raise ValueError(
            "--ids-env is not a variable name, such as DISCORD_USER_IDS"
        )
    value = os.environ.get(ids_env, "")
    if not value.strip():
        raise ValueError(f"{ids_env} is unset or empty")
    ids = [item.strip() for item in value.split(",")]
    for number, chat_id in enumerate(ids, start=1):
        if not re.fullmatch(CHAT_APP_BLOCKS[chat_app].id_pattern, chat_id):
            raise ValueError(
                f"{ids_env}: item {number} is not a valid {chat_app} user ID"
            )
    return ids


def _render_people_toml(chat_app: str, ids: Sequence[str]) -> str:
    """Returns people.toml with one person per ID, the first the admin.

    Each person is named after the ID, such as discord-111, since the
    list holds no names.

    Args:
        chat_app: The chat app the IDs belong to, such as ``discord``.
        ids: The checked IDs, in their listed order.

    Returns:
        The people.toml text.
    """
    blocks = ["format = 1\n"]
    for number, chat_id in enumerate(ids):
        name = _quote_toml_string(f"{chat_app}-{chat_id}")
        role = "admin" if number == 0 else "user"
        platform_id = _quote_toml_string(f"{chat_app}:{chat_id}")
        blocks.append(
            "[[people]]\n"
            f"name = {name}\n"
            f'role = "{role}"\n'
            f"ids = [{platform_id}]\n"
        )
    return "\n".join(blocks)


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
    if not flags.admin_id:
        return "--admin-id is empty"
    if not _is_plain_id(flags.admin_id):
        return "--admin-id must have no space or unprintable character"
    if "" in flags.channel:
        return "--channel is empty"
    if not all(_is_plain_id(channel) for channel in flags.channel):
        return "--channel must have no space or unprintable character"
    return None


def _is_plain_id(value: str) -> bool:
    """Tells whether value has no whitespace or unprintable character.

    Unprintable characters include control and zero-width format
    characters, and a lone surrogate, which no file can store.

    Args:
        value: An admin or channel ID from the command line.

    Returns:
        True when value has no such character, otherwise False.
    """
    return all(char.isprintable() and not char.isspace() for char in value)


def _render_install_toml(flags: Namespace, name: str) -> str:
    """Returns the text of install.toml for the app called name.

    The data folder is ~/.local/state/<name>, and the people file is the
    default one.

    Args:
        flags: The parsed init flags, which give the chat app, the token
            variable and the channels.
        name: The app name, used in the data folder's path.

    Returns:
        The install.toml text.
    """
    return _INSTALL_TOML.format(
        people=_quote_toml_string(DEFAULT_PEOPLE),
        data_dir=_quote_toml_string(f"~/.local/state/{name}"),
        chat_app=_quote_toml_string(flags.chat_app),
        token_env=_quote_toml_string(flags.token_env),
        channels=", ".join(
            _quote_toml_string(channel) for channel in flags.channel
        ),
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


def _quote_toml_string(value: str) -> str:
    """Returns value as a TOML basic string.

    TOML refuses a raw quote, backslash, control character or DEL, so
    those are escaped; every other character, an emoji included, stays.

    Args:
        value: The text to quote.

    Returns:
        The text in double quotes, with the characters TOML refuses
        escaped.
    """
    quoted = ['"']
    for char in value:
        code = ord(char)
        if char in {'"', "\\"}:
            quoted.append(f"\\{char}")
        elif code < 0x20 or code == 0x7F:
            quoted.append(f"\\u{code:04x}")
        else:
            quoted.append(char)
    quoted.append('"')
    return "".join(quoted)


def _print_report(
    prog: str,
    app_dir: Path,
    report: _CheckReport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Prints a report's lines naming prog; returns the exit code.

    The all-clear line is printed only when the report has no warnings
    either.

    Args:
        prog: The name printed before each line.
        app_dir: The app folder, named in the all-clear line.
        report: The check's refusals and warnings.
        stdout: Where the all-clear line is printed.
        stderr: Where refusals and warnings are printed.

    Returns:
        1 when the report has a refusal, otherwise 0.
    """
    if _print_problems(prog, report, stderr):
        return _EXIT_REFUSAL
    if not report.warnings:
        print(f"{prog}: no problems found in {app_dir}", file=stdout)
    return _EXIT_SUCCESS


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
    """Returns the install.toml that check, init and start use by default.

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
