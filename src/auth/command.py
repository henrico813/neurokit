"""``neurokit auth``, which registers a bot's places and people.

On the host, ``run_on_host`` runs this command in the app's
admin service, then restarts the gateway. There, ``run_in_image``
routes to place.py, grant.py, admin.py or revoke.py, which share the
helpers below. Each runs only at a terminal, so a script cannot pick
places, answer a question or remove a person for the operator.
"""

import functools
import os
import time
from argparse import Namespace
from collections.abc import Callable, Sequence
from typing import TextIO

from neurokit.access.adapter import Adapter
from neurokit.access.discord import DiscordAdapter
from neurokit.access.matrix import MatrixAdapter
from neurokit.access.people_file import PeopleFile
from neurokit.access.rules import Refusal
from neurokit.app.config import ConfigError, InstallConfig, load_image_install
from neurokit.cli.commands import USAGES
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    build_admin_command,
)
from neurokit.restart import restart_gateway, wait_until_connected

_EXIT_SUCCESS = 0
_EXIT_REFUSAL = 1
_EXIT_USAGE_ERROR = 2
_USAGE = USAGES["auth"]
TAKES_EFFECT = "this takes effect when the gateway next starts"


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Runs ``neurokit auth`` in the admin service, then restarts the gateway.

    The restart runs only after a change that succeeded, and only when
    the gateway runs; a stopped gateway reads the change when it starts.

    Args:
        args: The words after ``auth``, with ``--app`` removed.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where results are printed.
        stderr: Where failures are printed.
        sleep: Waits between status polls.
        monotonic: Reads the clock that bounds the wait.

    Returns:
        The forwarded command's exit code when it fails or shows help,
        otherwise the restart's exit code, or 0 for a stopped gateway
        or a restart whose sign-in could not be waited on.
    """
    words = list(args)
    code = transport.run(
        build_admin_command(app, ["auth", *words], tty=True),
        tty=True,
    )
    if code != 0 or not words or "-h" in words or "--help" in words:
        return code
    running = transport.read_output_lines(
        ["ps", "--status", "running", "-q", app.service]
    )
    if not running:
        print(
            "neurokit auth: the gateway is stopped; nothing to restart",
            file=stdout,
        )
        return 0
    # Temporary until the auth design's no-restart reload is built, which
    # reaches the running bot without this restart.
    code = restart_gateway(app, transport, stderr)
    if code != 0:
        return code
    if app.app_user is None:
        # A row saved by an earlier neurokit gets the restart but not the
        # wait, which reads the gateway's status as the app's user.
        print(
            "neurokit auth: this app sets no app_user, so the sign-in"
            " was not waited on; add app_user to apps.toml",
            file=stdout,
        )
        return 0
    return wait_until_connected(
        app, transport, stdout, stderr, sleep, monotonic
    )


def run_in_image(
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
    # Imported here, since each sub-command's module imports this one.
    from neurokit.auth.admin import run_admin
    from neurokit.auth.grant import run_grant
    from neurokit.auth.place import run_place
    from neurokit.auth.revoke import run_revoke

    args = list(argv)
    commands = {
        "place": run_place,
        "grant": run_grant,
        "admin": run_admin,
        "revoke": run_revoke,
    }
    if args[:1] and args[0] in commands:
        return commands[args[0]](args[1:], stdin, stdout, stderr)
    if args[-1:] in (["-h"], ["--help"]):
        print(_USAGE, file=stdout)
        return _EXIT_SUCCESS
    print(_USAGE, file=stderr)
    return _EXIT_USAGE_ERROR


def prepare_command(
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
    """Parses the words, checks for a terminal and reads install.toml.

    No command takes an account or place ID, so a copied ID cannot stand
    in for the posted code.

    Args:
        prog: The program name printed before each line.
        extra: The command's own argument names, such as ``name``.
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
    for name in extra:
        parser.add_argument(name, metavar="<person>")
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
        install = load_image_install(os.environ)
    except ConfigError as error:
        return _print_refusal(prog, str(error), stderr)
    ask = functools.partial(_ask_for_line, stdin, stdout)
    tell = functools.partial(print, file=stdout, flush=True)
    return flags, install, ask, tell


def call_register(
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


def make_chat_app_adapter(
    install: InstallConfig,
) -> Adapter:
    """Builds the adapter for install.toml's one chat app.

    The image's invite command uses it too.

    Args:
        install: The parsed install.toml.

    Returns:
        The Discord or Matrix adapter, holding the bot token.

    Raises:
        ConfigError: When install.toml does not set exactly one chat app,
            discord or matrix, its token variable is unset or empty, or a
            matrix table leaves out homeserver or bot_id.
    """
    chat_apps = install.gateway.chat_apps
    if len(chat_apps) != 1 or not chat_apps.keys() <= {"discord", "matrix"}:
        raise ConfigError(
            "neurokit auth needs install.toml to set one chat app, discord "
            "or matrix"
        )
    ((name, chat_app),) = chat_apps.items()
    token = os.environ.get(chat_app.token_env)
    if not token:
        raise ConfigError(
            f"{chat_app.token_env} is unset or empty, so neurokit cannot "
            f"ask {name}"
        )
    if name == "discord":
        return DiscordAdapter(token)
    if chat_app.homeserver is None or chat_app.bot_id is None:
        raise ConfigError(
            "install.toml's matrix table needs homeserver and bot_id"
        )
    return MatrixAdapter(token, chat_app.homeserver, chat_app.bot_id)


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
