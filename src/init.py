"""``neurokit init``: write a new app's app.toml and install.toml.

Read ``run_init`` first, then ``_init_app``.
"""

import contextlib
import os
import re
from argparse import Namespace
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from neurokit.app.config import (
    DEFAULT_PEOPLE,
    is_valid_app_or_person_name,
    is_valid_env_variable_name,
    quote_toml_string,
    resolve_default_install,
)
from neurokit.cli.commands import INIT_USAGE
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.gateway.profile import CHAT_APPS

_INIT_PROG = "neurokit init"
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
{settings}channels = []
"""
# init checks only the shape of the Matrix settings, since it signs in to
# no homeserver.
_HOMESERVER_PATTERN = r"https?://[^\s/?#]+\S*"
_MATRIX_ID_PATTERN = r"@[^\s:,]+:\S+"

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2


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
    parser.add_argument("--homeserver")
    parser.add_argument("--bot-id")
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
            ``token_env``, ``install``, ``homeserver`` and ``bot_id``.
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
        resolve_default_install(name)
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

    No line repeats a --token-env, --homeserver or --bot-id value, which
    may be a pasted token.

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
    return _find_matrix_flag_refusal(flags)


def _find_matrix_flag_refusal(flags: Namespace) -> str | None:
    """Returns a line refusing --homeserver or --bot-id, else None.

    Matrix needs both flags, and the other chat apps take neither.

    Args:
        flags: The parsed init flags, with a supported chat app.

    Returns:
        The refusal text, or None when the two flags are acceptable.
    """
    given = flags.homeserver is not None or flags.bot_id is not None
    if flags.chat_app != "matrix":
        if given:
            return "--homeserver and --bot-id are only for --chat-app matrix"
        return None
    if flags.homeserver is None or flags.bot_id is None:
        return "--chat-app matrix needs --homeserver and --bot-id"
    if not re.fullmatch(_HOMESERVER_PATTERN, flags.homeserver):
        return (
            "--homeserver is not an http or https URL, such as "
            "https://matrix.example.org"
        )
    if not re.fullmatch(_MATRIX_ID_PATTERN, flags.bot_id):
        return "--bot-id is not a Matrix ID, such as @notes:example.org"
    return None


def _render_install_toml(flags: Namespace, name: str) -> str:
    """Returns the text of install.toml for the app called name.

    The data folder is ~/.local/state/<name>, and the people file is the
    default one.

    Args:
        flags: The parsed init flags, which give the chat app, the token
            variable and any Matrix settings.
        name: The app name, used in the data folder's path.

    Returns:
        The install.toml text.
    """
    settings = "".join(
        f"{key} = {quote_toml_string(value)}\n"
        for key, value in (
            ("homeserver", flags.homeserver),
            ("bot_id", flags.bot_id),
        )
        if value is not None
    )
    return _INSTALL_TOML.format(
        people=quote_toml_string(DEFAULT_PEOPLE),
        data_dir=quote_toml_string(f"~/.local/state/{name}"),
        chat_app=quote_toml_string(flags.chat_app),
        token_env=quote_toml_string(flags.token_env),
        settings=settings,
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
