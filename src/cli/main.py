"""Picks the neurokit command and runs it.

Read ``main`` first. ``cli/commands.py`` lists every command. The
modules of init, gateway, tools and mcp are imported only when they
run, since mcp needs the optional mcp extra.
"""

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from neurokit import invite, logs, restart, status
from neurokit.access.adapter import ChatAppNoAnswer
from neurokit.access.people_file import PeopleFileError
from neurokit.app.add import add_app
from neurokit.app.apps_file import (
    APPS_FILE,
    load_apps_file,
    pick_app,
)
from neurokit.app.config import ConfigError
from neurokit.app.default import set_default_app
from neurokit.app.list import list_apps
from neurokit.app.rm import remove_app
from neurokit.app.show import show_app
from neurokit.auth import command as auth
from neurokit.cli.commands import APP_USAGE, USAGES, render_help
from neurokit.cli.transport import AppEntry, ComposeTransport, TransportError

# Each reaches the app through its compose project; the image runs auth,
# status, logs and invite itself.
_HOST_COMMANDS = {
    "auth": auth,
    "status": status,
    "logs": logs,
    "restart": restart,
    "invite": invite,
}
_IMAGE_COMMANDS = {"status": status, "logs": logs, "invite": invite}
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
    if command in _HOST_COMMANDS:
        words, app_name = _pop_app_option(words)
        if in_image:
            return _run_in_image(command, words)
        return _run_on_host(command, words, app_name)
    match command:
        case "app":
            return run_app_command(words, sys.stdout, sys.stderr)
        case "init":
            from neurokit.init import run_init

            return run_init(words, sys.stdout, sys.stderr)
        case "gateway" if words[:1] == ["start"]:
            from neurokit.gateway.start import run_gateway_start

            return run_gateway_start(words[1:], sys.stdout, sys.stderr)
        case "app-provider":
            return _run_old_app_provider(words)
        case "tools":
            from neurokit.tools import run_tools_command

            return run_tools_command(words, sys.stdout, sys.stderr)
        case "mcp" if words[:1] == ["import"]:
            from neurokit.mcp_import import run_mcp_import_command

            return run_mcp_import_command(words[1:], sys.stdout, sys.stderr)
        case "mcp":
            from neurokit.mcp import run_mcp_command

            return run_mcp_command(words, sys.stderr)
    print(render_help(), file=sys.stderr)
    return 2


def run_app_command(
    args: Sequence[str],
    stdout: TextIO,
    stderr: TextIO,
    path: Path = APPS_FILE,
) -> int:
    """Runs ``neurokit app <command>`` and returns its exit code.

    Args:
        args: The words after ``app``, such as ``["rm", "notes"]``.
        stdout: Where lists, settings and help are printed.
        stderr: Where refusals and usage mistakes are printed.
        path: The apps.toml to read and write.

    Returns:
        0 on success, 1 for a refusal, or 2 for a usage mistake.
    """
    words = list(args)
    if words[:1] in (["-h"], ["--help"]):
        print(APP_USAGE, file=stdout)
        return 0
    try:
        match words:
            case ["add", *rest]:
                return add_app(rest, path, stdout, stderr)
            case ["list"]:
                list_apps(load_apps_file(path), stdout)
                return 0
            case ["show", name]:
                show_app(name, pick_app(name, path), stdout)
                return 0
            case ["rm", name]:
                return remove_app(name, path, stdout)
            case ["default", name]:
                return set_default_app(name, path, stdout)
    except ConfigError as error:
        print(f"neurokit app: {error}", file=stderr)
        return 1
    print(APP_USAGE, file=stderr)
    return 2


def run_host_command(
    command: str,
    words: list[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Runs one host command on app and returns its exit code.

    Args:
        command: ``auth``, ``status``, ``logs``, ``restart`` or
            ``invite``.
        words: The words after the command, without ``--app``.
        app: The saved app the command acts on.
        transport: Runs the compose calls.
        stdout: Where results are printed.
        stderr: Where failures and usage mistakes are printed.

    Returns:
        The command's exit code, or 1 when a compose call fails.
    """
    try:
        return _HOST_COMMANDS[command].run_on_host(
            words, app, transport, stdout, stderr
        )
    # ValueError is compose output that is not the JSON asked for.
    except (TransportError, ValueError) as error:
        print(f"neurokit {command}: {error}", file=stderr)
        return 1


def run_image_command(
    command: str, words: list[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``status --json``, ``logs`` or ``invite`` in the app's image.

    Args:
        command: ``status``, ``logs`` or ``invite``.
        words: The words after the command.
        stdout: Where results are printed.
        stderr: Where failures and usage mistakes are printed.

    Returns:
        The command's exit code, or 1 for a failed call. ``logs``
        returns only for a mistake, since tail replaces this process.
    """
    try:
        return _IMAGE_COMMANDS[command].run_in_image(words, stdout, stderr)
    # OSError is a log file that cannot be read or a missing tail.
    except (ConfigError, ChatAppNoAnswer, PeopleFileError, OSError) as error:
        print(f"neurokit {command}: {error}", file=stderr)
        return 1


def _run_on_host(command: str, words: list[str], app_name: str | None) -> int:
    """Runs a host command against the saved app's compose project.

    Args:
        command: One of the host commands, such as ``status``.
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
    return run_host_command(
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
        return auth.run_in_image(words, sys.stdin, sys.stdout, sys.stderr)
    return run_image_command(command, words, sys.stdout, sys.stderr)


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
        from neurokit.gateway.start import run_gateway_start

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
    """Returns the installed neurokit version, or "unknown".

    Returns:
        The version string, or "unknown" when the package is not installed.
    """
    import importlib.metadata

    try:
        return importlib.metadata.version("neurokit")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
