"""App provider mode, which runs an app for people in a chat app.

This version has one subcommand, ``neurokit app-provider check``. Read
``check_app`` first.
"""

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from neurokit.app.config import (
    ConfigError,
    InstallConfig,
    People,
    load_app_config,
    load_install_config,
    load_people,
)
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.hermes.profile import CHAT_APPS

_PROG = "neurokit app-provider check"
_USAGE = """usage: neurokit app-provider check <app folder> [--install <file>]
Checks the app folder's app.toml, the install.toml and the people.toml
that file names, and prints one line per problem. Without --install it
reads ~/.config/neurokit-apps/<app name>/install.toml. It does not
check that Hermes is installed.

In app provider mode, neurokit runs an app on Hermes, and people use
the app through a chat app, such as Discord."""
# The model reads the instructions on every turn, so each byte costs
# tokens on every message.
_MAX_INSTRUCTIONS_BYTES = 8 * 1024

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2


@dataclass(frozen=True)
class CheckReport:
    """The lines ``neurokit app-provider check`` prints, split by kind.

    The command exits 1 when ``refusals`` holds a line, and 0 otherwise,
    even with warnings.
    """

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]


def check_app(app_dir: Path, install_path: Path | None) -> CheckReport:
    """Returns one line per setup problem, each a refusal or a warning.

    Files are checked in order, and one that does not load ends the check
    with one line naming that file. The admin fixes it and runs check
    again. Nothing here checks that Hermes is installed.
    """

    try:
        app = load_app_config(app_dir / "app.toml")
        if install_path is None:
            install_path = Path(
                "~/.config/neurokit-apps", app.name, "install.toml"
            )
        install_path = Path(install_path).expanduser()
        install = load_install_config(install_path)
        people = load_people(install.people)
    except ConfigError as error:
        return CheckReport((str(error),), ())
    refusals = _find_chat_app_problems(install_path, install, people)
    warnings = []
    size = len(app.instructions.encode())
    if size > _MAX_INSTRUCTIONS_BYTES:
        warnings.append(
            f"{app_dir / 'app.toml'}: instructions are {size} bytes, over "
            f"the {_MAX_INSTRUCTIONS_BYTES}-byte limit; the model reads "
            "them on every turn"
        )
    return CheckReport(tuple(refusals), tuple(warnings))


def main(argv: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``neurokit app-provider <subcommand>``; returns its exit code.

    A refusal returns 1. A usage mistake prints the usage on stderr and
    returns 2; ``--help`` prints it on stdout and returns 0.
    """

    args = list(argv)
    if args[-1:] in (["-h"], ["--help"]):
        print(_USAGE, file=stdout)
        return _EXIT_SUCCESS
    if args[:1] != ["check"]:
        print(_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    parser = FlagParser(_PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args[1:])
    except FlagError as error:
        print(f"{_PROG}: {error}", file=stderr)
        print(_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    report = check_app(flags.app_dir, flags.install)
    for line in report.refusals:
        print(f"{_PROG}: {line}", file=stderr)
    for line in report.warnings:
        print(f"{_PROG}: warning: {line}", file=stderr)
    if report.refusals:
        return _EXIT_REFUSAL
    if not report.warnings:
        print(f"{_PROG}: no problems found in {flags.app_dir}", file=stdout)
    return _EXIT_SUCCESS


def _find_chat_app_problems(
    install_path: Path, install: InstallConfig, people: People
) -> list[str]:
    """Returns the refusals about install.toml's chat apps.

    It refuses an install.toml with no chat app table, and a chat app that
    is not in CHAT_APPS, has an unset or empty token, or has no admin ID in
    people.toml.
    """

    if not install.chat_apps:
        return [
            f"{install_path}: no [hermes.chat_apps.<name>] table, so no "
            "chat app can reach the app"
        ]
    # A people ID leads with the platform, which is a chat app name.
    admin_platforms = {
        platform_id.partition(":")[0]
        for platform_id, person in people.by_platform_id.items()
        if person.role == "admin"
    }
    problems = []
    for name, chat_app in sorted(install.chat_apps.items()):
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
        if name not in admin_platforms:
            problems.append(
                f"{install.people}: no admin has a {name}: ID, which leaves "
                f"/yolo and /approvals open to everyone on {name}"
            )
    return problems
