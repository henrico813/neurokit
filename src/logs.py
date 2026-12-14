"""``neurokit logs``: the gateway's output and its own log file.

On the host, ``run_on_host`` prints the container's output, then runs
this command in a new container started from the app's image. There,
``run_in_image`` tails the log file the gateway writes.
"""

import os
from argparse import Namespace
from collections.abc import Sequence
from typing import TextIO

from neurokit.app.config import load_image_install
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    build_image_command,
)
from neurokit.gateway.profile import GATEWAY_LOG


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Prints the container output, then the gateway's own log file.

    Args:
        args: The words after ``logs``, with ``--app`` removed.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Unused; docker writes the lines itself.
        stderr: Where usage mistakes are printed.

    Returns:
        The first failing call's exit code, 2 for bad flags, else 0.
    """
    flags = _parse_flags(args, stderr)
    if flags is None:
        return 2
    lines = str(flags.n)
    code = transport.run(
        ["logs", "--no-log-prefix", "--tail", lines, app.service]
    )
    if code != 0:
        return code
    follow = ["-f"] if flags.f else []
    return transport.run(
        build_image_command(app.service, ["logs", "-n", lines, *follow])
    )


def run_in_image(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Replaces this process with tail on the gateway's log file.

    Args:
        args: The words after ``logs``, such as ``["-n", "50", "-f"]``.
        stdout: Unused; tail writes the lines itself.
        stderr: Where flag mistakes are printed.

    Returns:
        2 for a flag mistake; otherwise tail runs in this process's place.
    """
    install = load_image_install(os.environ)
    flags = _parse_flags(args, stderr)
    if flags is None:
        return 2
    # -F keeps following after start moves the file aside.
    follow = ["-F"] if flags.f else []
    log = str(install.data_dir / GATEWAY_LOG)
    os.execvp("tail", ["tail", "-n", str(flags.n), *follow, log])


def _parse_flags(args: Sequence[str], stderr: TextIO) -> Namespace | None:
    """Parses ``-n <lines>`` and ``-f``, or prints the flag mistake.

    Args:
        args: The words after ``logs``.
        stderr: Where a flag mistake is printed.

    Returns:
        The flags, or None after a mistake.
    """
    parser = FlagParser("neurokit logs")
    parser.add_argument("-n", type=int, default=50)
    parser.add_argument("-f", action="store_true")
    try:
        return parser.parse_args(list(args))
    except FlagError as error:
        print(f"neurokit logs: {error}", file=stderr)
        return None
