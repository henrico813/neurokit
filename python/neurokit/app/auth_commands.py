"""The ``neurokit auth`` commands, which register a bot's places and people.

Read ``main`` first. Each command runs only at a terminal, so a script
cannot pick places or answer a question for the operator. Nothing
reloads a running bot, so a change takes effect when the gateway next
starts.
"""

import functools
import os
import time
from argparse import Namespace
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

from neurokit.access.discord import DiscordAdapter
from neurokit.access.people_file import PeopleFile
from neurokit.access.register import register_person, set_places, set_role
from neurokit.access.rules import Refusal
from neurokit.app.config import (
    ConfigError,
    InstallConfig,
    load_app_config,
    load_install_config,
)
from neurokit.cli.flags import FlagError, FlagParser

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2
_USAGE = """usage: neurokit auth place <app folder> [--install <file>]
       neurokit auth grant <app folder> [--name <name>] [--install <file>]
       neurokit auth admin <app folder> <name> [--install <file>]
Run each at a terminal. A change takes effect when the gateway next
starts."""
_TAKES_EFFECT = "this takes effect when the gateway next starts"


def main(
    argv: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO
) -> int:
    """Routes ``neurokit auth <command>`` and returns its exit code.

    A refusal returns 1. A usage mistake prints the usage on stderr and
    returns 2; ``--help`` prints it on stdout and returns 0.

    Args:
        argv: The arguments after ``auth``, starting with the command.
        stdin: Where the operator's answers are read.
        stdout: Where lists, prompts and the last line are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        The exit code of the command.
    """
    args = list(argv)
    commands = {"place": run_place, "grant": run_grant, "admin": run_admin}
    if args[:1] and args[0] in commands:
        return commands[args[0]](args[1:], stdin, stdout, stderr)
    if args[-1:] in (["-h"], ["--help"]):
        print(_USAGE, file=stdout)
        return _EXIT_SUCCESS
    print(_USAGE, file=stderr)
    return _EXIT_USAGE_ERROR


def run_place(
    args: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``neurokit auth place`` and returns its exit code.

    The places the operator picks by number replace the registered ones.

    Args:
        args: The arguments after ``place``.
        stdin: Where the operator's answers are read.
        stdout: Where the place list, prompts and last line are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 on success, 1 for a refusal, or 2 for bad arguments.
    """
    prog = "neurokit auth place"
    prepared = _prepare_command(prog, [], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    _, install, ask, tell = prepared
    result = _call_register(
        prog,
        lambda: set_places(install.people, _make_adapter(install), ask, tell),
        stderr,
    )
    if isinstance(result, int):
        return result
    places = ", ".join(
        f"#{place.name}"
        + (f" in {place.parent_name}" if place.parent_name else "")
        for place in result.places
    )
    print(f"{prog}: registered {places}; {_TAKES_EFFECT}", file=stdout)
    return _EXIT_SUCCESS


def run_grant(
    args: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``neurokit auth grant`` and returns its exit code.

    The person posts the shown code in a registered place, the operator
    types the account's shown name, and the person becomes a user.

    Args:
        args: The arguments after ``grant``.
        stdin: Where the operator's answers are read.
        stdout: Where the code, account lines and last line are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 on success, 1 for a refusal, or 2 for bad arguments.
    """
    prog = "neurokit auth grant"
    prepared = _prepare_command(prog, ["--name"], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    flags, install, ask, tell = prepared
    result = _call_register(
        prog,
        lambda: register_person(
            install.people,
            _make_adapter(install),
            flags.name,
            ask,
            tell,
            time.sleep,
            time.monotonic,
        ),
        stderr,
    )
    if isinstance(result, int):
        return result
    # register_person adds the new person last.
    added = result.people[-1].name
    no_admin = ""
    if all(person.role != "admin" for person in result.people):
        command = f"neurokit auth admin {flags.app_dir} {added}"
        if flags.install is not None:
            command += f" --install {flags.install}"
        no_admin = f"; {result.bot.name} has no admin, so run {command}"
    print(
        f"{prog}: added {added} as a user{no_admin}; {_TAKES_EFFECT}",
        file=stdout,
    )
    return _EXIT_SUCCESS


def run_admin(
    args: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``neurokit auth admin`` and returns its exit code.

    It asks the chat app only for the bot. The operator types the shown
    name stored for the person before the person becomes an admin.

    Args:
        args: The arguments after ``admin``.
        stdin: Where the operator's answer is read.
        stdout: Where the account lines, prompt and last line are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 on success, 1 for a refusal, or 2 for bad arguments.
    """
    prog = "neurokit auth admin"
    prepared = _prepare_command(prog, ["name"], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    flags, install, ask, tell = prepared
    result = _call_register(
        prog,
        lambda: set_role(
            install.people,
            _make_adapter(install),
            flags.name,
            "admin",
            ask,
            tell,
        ),
        stderr,
    )
    if isinstance(result, int):
        return result
    print(
        f"{prog}: {flags.name} is now an admin of {result.bot.name}; "
        f"{_TAKES_EFFECT}",
        file=stdout,
    )
    return _EXIT_SUCCESS


def _prepare_command(
    prog: str,
    extra: Sequence[str],
    args: Sequence[str],
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
) -> (
    tuple[Namespace, InstallConfig, Callable[[str], str], Callable[..., None]]
    | int
):
    """Parses the flags, checks for a terminal and reads install.toml.

    No command takes an account or place ID, so a copied ID cannot stand
    in for the posted code.

    Args:
        prog: The program name printed before each line.
        extra: The command's own argument names, such as ``--name``.
        args: The arguments after the command name.
        stdin: The operator's input, which must be a terminal.
        stdout: Where help text, lists and prompts are printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        The flags, the install settings and the ask and tell functions
        for neurokit.access.register, or the exit code when help, a usage
        mistake or a refusal ends the command.
    """
    if args[-1:] in (["-h"], ["--help"]):
        print(_USAGE, file=stdout)
        return _EXIT_SUCCESS
    parser = FlagParser(prog)
    parser.add_argument("app_dir", metavar="<app folder>", type=Path)
    parser.add_argument("--install", type=Path)
    for name in extra:
        parser.add_argument(name)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"{prog}: {error}", file=stderr)
        print(_USAGE, file=stderr)
        return _EXIT_USAGE_ERROR
    if not stdin.isatty():
        return _print_refusal(
            prog,
            "[terminal-only] standard input is not a terminal; run "
            f"{prog} at an interactive terminal",
            stderr,
        )
    try:
        app = load_app_config(flags.app_dir / "app.toml")
        # The same default as app-provider's.
        install_path = flags.install or Path(
            "~/.config/neurokit-apps", app.name, "install.toml"
        )
        install = load_install_config(install_path.expanduser())
    except ConfigError as error:
        return _print_refusal(prog, str(error), stderr)
    ask = functools.partial(_ask_for_line, stdin, stdout)
    tell = functools.partial(print, file=stdout, flush=True)
    return flags, install, ask, tell


def _call_register(
    prog: str, call: Callable[[], PeopleFile | Refusal], stderr: TextIO
) -> PeopleFile | int:
    """Runs one neurokit.access.register call and prints its refusal, if any.

    Args:
        prog: The program name printed before a refusal.
        call: The call, such as set_places with its arguments.
        stderr: Where a refusal is printed.

    Returns:
        The changed people file, or 1 after a refusal.
    """
    try:
        result = call()
    except ConfigError as error:
        return _print_refusal(prog, str(error), stderr)
    # set_places, register_person and set_role ask before they write, so
    # nothing was written.
    except EOFError:
        return _print_refusal(prog, "input ended before an answer", stderr)
    # write_people_file raises it, such as for a folder root owns.
    except OSError as error:
        return _print_refusal(
            prog, f"cannot write the people file: {error.strerror}", stderr
        )
    if isinstance(result, Refusal):
        return _print_refusal(prog, f"[{result.rule}] {result.line}", stderr)
    return result


def _make_adapter(install: InstallConfig) -> DiscordAdapter:
    """Builds the adapter for install.toml's one chat app.

    Args:
        install: The parsed install.toml.

    Returns:
        The Discord adapter, holding the bot token.

    Raises:
        ConfigError: When install.toml does not set exactly one chat app,
            discord, or its token variable is unset or empty.
    """
    chat_apps = install.gateway.chat_apps
    if list(chat_apps) != ["discord"]:
        raise ConfigError(
            "neurokit auth needs install.toml to set one chat app, discord"
        )
    token_env = chat_apps["discord"].token_env
    token = os.environ.get(token_env)
    if not token:
        raise ConfigError(
            f"{token_env} is unset or empty, so neurokit cannot ask discord"
        )
    return DiscordAdapter(token)


def _ask_for_line(stdin: TextIO, stdout: TextIO, prompt: str) -> str:
    """Prints a prompt and a ``> `` mark, then reads one answer line.

    Args:
        stdin: Where the answer is read.
        stdout: Where the prompt is printed.
        prompt: The question, without the ``> `` mark.

    Returns:
        The typed line without its line break.

    Raises:
        EOFError: When input ends, so a question asked again cannot loop.
    """
    print(prompt, file=stdout)
    print("> ", end="", file=stdout, flush=True)
    line = stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def _print_refusal(prog: str, line: str, stderr: TextIO) -> int:
    """Prints one refusal line after the program name and returns 1.

    Args:
        prog: The program name, such as ``neurokit auth grant``.
        line: The refusal, such as ``[place-registered] ...``.
        stderr: Where the line is printed.

    Returns:
        The refusal exit code, 1.
    """
    print(f"{prog}: {line}", file=stderr)
    return _EXIT_REFUSAL
