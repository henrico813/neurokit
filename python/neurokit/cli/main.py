"""Picks the neurokit command and runs it.

Read ``main`` first. ``COMMANDS`` lists every command once; the
top-level help and docs/reference/cli.md are made from it. The modules
of init, gateway, tools and mcp are imported only when they run, since
mcp needs the optional mcp extra.
"""

import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from neurokit.app.config import ConfigError
from neurokit.cli.apps_file import USAGE as APP_USAGE
from neurokit.cli.apps_file import pick_app, run_app_command
from neurokit.cli.operator import USAGES, run_operator_command
from neurokit.cli.transport import ComposeTransport


class CommandGroup(StrEnum):
    """The heading a command sits under in the help, as the help prints it.

    INTERNAL holds the commands an app's image runs, not the operator;
    every other group holds operator commands.
    """

    APPS = "Apps"
    PEOPLE_AND_PLACES = "People and places"
    RUNNING_APP = "Running app"
    CHAT = "Chat"
    INTERNAL = "Internal: an app's image runs these, not you"


INIT_USAGE = """usage: neurokit init <app folder> --chat-app <name>
           --token-env <VAR> [--install <file>]
Writes app.toml in the app folder, whose name becomes the app name,
and install.toml under ~/.config/neurokit-apps/<app name>/ or at
--install; a missing app folder is created. Refuses, writing nothing,
a bad folder name or flag value, an existing app.toml or install.toml,
or an --install that names app.toml or the people file. Then prints
the auth commands the app needs before it starts."""
GATEWAY_START_USAGE = """usage: neurokit gateway start <app folder> [--install <file>]
Internal: an app's image runs this at start.
To restart a running app, use neurokit restart."""
_HELP_HEAD = """usage: neurokit <command> [--app <name>] ...

Look after NeuroKit apps from the machine that
hosts them, or over ssh.
"""
_HELP_TAIL = """
Options
  --app <name>  saved app to act on (default app if unset)
  --version     print the version
  -h, --help    show this help

Full reference: docs/reference/cli.md"""


@dataclass(frozen=True)
class Command:
    """One command, as ``neurokit --help`` and docs/reference/cli.md show it."""

    name: str
    group: CommandGroup
    summary: str
    usage: str
    example: str


COMMANDS = (
    Command(
        "app",
        CommandGroup.APPS,
        "save where each app runs; pick the default",
        APP_USAGE,
        "neurokit app add notes --ssh myserver --compose ai "
        "--service notes-gateway",
    ),
    Command(
        "init",
        CommandGroup.APPS,
        "write a new app's app.toml and install.toml",
        INIT_USAGE,
        "neurokit init notes --chat-app discord --token-env NOTES_BOT_TOKEN",
    ),
    Command(
        "auth",
        CommandGroup.PEOPLE_AND_PLACES,
        "pick the bot's channels; add people who post a code",
        USAGES["auth"],
        "neurokit auth grant alice",
    ),
    Command(
        "status",
        CommandGroup.RUNNING_APP,
        "whether the app runs and reaches its chat",
        USAGES["status"],
        "neurokit status --app notes",
    ),
    Command(
        "logs",
        CommandGroup.RUNNING_APP,
        "the gateway's output and its own log",
        USAGES["logs"],
        "neurokit logs -n 100 -f",
    ),
    Command(
        "restart",
        CommandGroup.RUNNING_APP,
        "restart the app's gateway",
        USAGES["restart"],
        "neurokit restart",
    ),
    Command(
        "invite",
        CommandGroup.CHAT,
        "the bot's invite link, or check its rights",
        USAGES["invite"],
        "neurokit invite check",
    ),
    Command(
        "gateway",
        CommandGroup.INTERNAL,
        "start the chat gateway (gateway start)",
        GATEWAY_START_USAGE,
        "neurokit gateway start /opt/app --install /opt/app/install.toml",
    ),
    Command(
        "mcp",
        CommandGroup.INTERNAL,
        "serve tool files over HTTP",
        "usage: neurokit mcp --port <n> --token-env <VAR> [--host <addr>]\n"
        "           <tool file>...",
        "neurokit mcp --port 8080 --token-env MCP_TOKEN fetch.tools.json",
    ),
    Command(
        "tools",
        CommandGroup.INTERNAL,
        "write a tool's tools file (build step)",
        "usage: neurokit tools <module file>",
        "neurokit tools fetch.py",
    ),
)
# These reach the app through its compose project; the image runs auth,
# status, logs and invite itself.
_OPERATOR_COMMANDS = ("auth", "status", "logs", "restart", "invite")
_HOST_ONLY_COMMANDS = ("app", "restart")
_OLD_APP_PROVIDER_WORDS = {
    "check": "none",
    "init": "neurokit init",
    "write-people": "neurokit auth grant and neurokit auth admin",
}


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the command that argv names and returns its exit code.

    ``--help`` and ``-h`` print the help on stdout and return 0. A
    missing or unknown command prints it on stderr and returns 2.

    Args:
        argv: The arguments without the program name. None reads
            sys.argv.

    Returns:
        The exit code of the command, or 0 or 2 as described above.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] in (["-h"], ["--help"]):
        print(render_help(), file=sys.stdout)
        return 0
    if args == ["--version"]:
        print(f"neurokit {_read_version()}", file=sys.stdout)
        return 0
    command, words = (args[0], args[1:]) if args else ("", [])
    in_image = os.environ.get("NEUROKIT_IN_IMAGE") == "1"
    if in_image and command in _HOST_ONLY_COMMANDS:
        print(
            f"neurokit {command}: runs on the host, not in an app's image",
            file=sys.stderr,
        )
        return 1
    if command in _OPERATOR_COMMANDS:
        words, app_name = _pop_app_option(words)
        if in_image:
            return _run_in_image(command, words)
        return _run_on_host(command, words, app_name)
    match command:
        case "app":
            return run_app_command(words, sys.stdout, sys.stderr)
        case "init":
            from neurokit.app.app_provider import run_init

            return run_init(words, sys.stdout, sys.stderr)
        case "gateway" if words[:1] == ["start"]:
            from neurokit.app.app_provider import run_gateway_start

            return run_gateway_start(words[1:], sys.stdout, sys.stderr)
        case "app-provider":
            return _run_old_app_provider(words)
        case "tools":
            from neurokit.tools import run_tools_command

            return run_tools_command(words, sys.stdout, sys.stderr)
        case "mcp":
            from neurokit.app.http_server import run_mcp_command

            return run_mcp_command(words, sys.stderr)
    print(render_help(), file=sys.stderr)
    return 2


def render_help() -> str:
    """Returns the top-level help, one group heading before its commands.

    Returns:
        The help text, without a final newline.
    """
    lines = [_HELP_HEAD]
    group = None
    for command in COMMANDS:
        if command.group != group:
            if command.group == CommandGroup.INTERNAL:
                lines.append("")
            lines.append(command.group)
            group = command.group
        lines.append(f"  {command.name:<10}{command.summary}")
    lines.append(_HELP_TAIL)
    return "\n".join(lines)


def _run_on_host(command: str, words: list[str], app_name: str | None) -> int:
    """Runs an operator command against the saved app's compose project.

    Args:
        command: One of the operator commands, such as ``status``.
        words: The words after the command, without ``--app``.
        app_name: The ``--app`` value, or None for the default app.

    Returns:
        The command's exit code, or 1 when no saved app matches.
    """
    if words[-1:] in (["-h"], ["--help"]):
        print(USAGES[command], file=sys.stdout)
        return 0
    try:
        app = pick_app(app_name)
    except ConfigError as error:
        print(f"neurokit {command}: {error}", file=sys.stderr)
        return 1
    return run_operator_command(
        command, words, app, ComposeTransport(app), sys.stdout, sys.stderr
    )


def _run_in_image(command: str, words: list[str]) -> int:
    """Runs auth, status, logs or invite in-process in the app's image.

    Args:
        command: ``auth``, ``status``, ``logs`` or ``invite``.
        words: The words after the command.

    Returns:
        The command's exit code.
    """
    if command == "auth":
        from neurokit.app.auth_commands import main as run_auth

        return run_auth(words, sys.stdin, sys.stdout, sys.stderr)
    from neurokit.cli.in_image import run_in_image_command

    return run_in_image_command(command, words, sys.stdout, sys.stderr)


def _pop_app_option(words: list[str]) -> tuple[list[str], str | None]:
    """Splits ``--app <name>`` or ``--app=<name>`` from a command's words.

    For example, ``["grant", "ana", "--app", "notes"]`` gives
    ``(["grant", "ana"], "notes")``. A last ``--app`` with no name
    stays, so the command reports a usage mistake.

    Args:
        words: The words after the command.

    Returns:
        The other words, and the app name or None.
    """
    rest: list[str] = []
    name = None
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--app" and index + 1 < len(words):
            name = words[index + 1]
            index += 2
            continue
        if word.startswith("--app="):
            name = word.removeprefix("--app=")
        else:
            rest.append(word)
        index += 1
    return rest, name


def _run_old_app_provider(words: list[str]) -> int:
    """Runs the hidden ``app-provider start`` or names a word's replacement.

    1.x images start with ``app-provider start``, so that name stays for
    one release.

    Args:
        words: The words after ``app-provider``.

    Returns:
        The gateway's exit code for ``start``, otherwise 2.
    """
    if words[:1] == ["start"]:
        from neurokit.app.app_provider import run_gateway_start

        return run_gateway_start(words[1:], sys.stdout, sys.stderr)
    word = words[0] if words else ""
    replacement = _OLD_APP_PROVIDER_WORDS.get(word, "see neurokit --help")
    print(
        f"neurokit: app-provider {word} was removed in 2.0.0; "
        f"replacement: {replacement}",
        file=sys.stderr,
    )
    return 2


def _read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown".

    Returns:
        The version string, or "unknown" when the package is not installed.
    """
    import importlib.metadata

    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
