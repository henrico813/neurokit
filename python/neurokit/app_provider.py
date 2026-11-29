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
from neurokit.hermes.profile import (
    CHAT_APPS,
    find_pin_problem,
    find_python_problem,
)

PROG = "neurokit app-provider check"
USAGE = """usage: neurokit app-provider check <app folder> [--install <file>]
Checks the app folder's app.toml, the install.toml and the people.toml
it names, and prints one line per problem. Without --install it reads
~/.config/neurokit-apps/<app name>/install.toml."""
# The model reads the instructions on every turn, so each byte costs
# tokens on every message.
MAX_INSTRUCTIONS_BYTES = 8 * 1024


@dataclass(frozen=True)
class CheckReport:
    """The lines ``neurokit app-provider check`` prints, split by kind.

    The command exits 1 when ``refusals`` holds a line, and 0 when it
    holds only warnings or nothing.
    """

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]


def check_app(app_dir: Path, install_path: Path | None) -> CheckReport:
    """Returns one line per setup problem, each a refusal or a warning.

    A config file that does not load ends the check, since the next file's
    path comes from it. The Python and Hermes pin checks come first, so
    they are always reported.
    """

    refusals = [
        problem
        for problem in (find_python_problem(), find_pin_problem())
        if problem is not None
    ]
    try:
        app = load_app_config(app_dir / "app.toml")
        if install_path is None:
            install_path = Path(
                "~/.config/neurokit-apps", app.name, "install.toml"
            ).expanduser()
        install = load_install_config(install_path)
        people = load_people(install.people)
    except ConfigError as error:
        return CheckReport((*refusals, str(error)), ())
    refusals.extend(_find_chat_app_problems(install_path, install, people))
    warnings = []
    size = len(app.instructions.encode())
    if size > MAX_INSTRUCTIONS_BYTES:
        warnings.append(
            f"{app_dir / 'app.toml'}: instructions are {size} bytes, over "
            f"the {MAX_INSTRUCTIONS_BYTES}-byte limit; the model reads "
            "them on every turn"
        )
    return CheckReport(tuple(refusals), tuple(warnings))


def main(argv: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``neurokit app-provider <subcommand>``; returns its exit code.

    It returns 1 when check refuses, and 2 with USAGE on stderr for a
    usage mistake.
    """

    args = list(argv)
    if args[-1:] in (["-h"], ["--help"]):
        print(USAGE, file=stdout)
        return 0
    if args[:1] != ["check"]:
        print(USAGE, file=stderr)
        return 2
    parser = FlagParser(PROG)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    try:
        flags = parser.parse_args(args[1:])
    except FlagError as error:
        print(f"{PROG}: {error}", file=stderr)
        print(USAGE, file=stderr)
        return 2
    report = check_app(flags.app_dir, flags.install)
    for line in report.refusals:
        print(f"{PROG}: {line}", file=stderr)
    for line in report.warnings:
        print(f"{PROG}: warning: {line}", file=stderr)
    if report.refusals:
        return 1
    if not report.warnings:
        print(f"{PROG}: no problems found in {flags.app_dir}", file=stdout)
    return 0


def _find_chat_app_problems(
    install_path: Path, install: InstallConfig, people: People
) -> list[str]:
    """Returns the refusals about install.toml's chat apps.

    It refuses no chat app, and a chat app that is not in CHAT_APPS, has an
    unset or empty token, or has no admin ID in people.toml.
    """

    if not install.chat_apps:
        return [
            f"{install_path}: no [hermes.chat_apps.<name>] table, so no "
            "chat app can reach the app"
        ]
    # A people ID is <platform>:<id>, and the platform is a chat app name.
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
