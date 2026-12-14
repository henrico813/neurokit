"""``neurokit auth grant``: add a person who posts a one-time code."""

import time
from collections.abc import Sequence
from typing import TextIO

from neurokit.access.register import register_person
from neurokit.auth.command import (
    TAKES_EFFECT,
    call_register,
    make_chat_app_adapter,
    prepare_command,
)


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
    prepared = prepare_command(prog, ["name"], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    flags, install, ask, tell = prepared
    result = call_register(
        prog,
        lambda: register_person(
            install.people,
            make_chat_app_adapter(install),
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
        no_admin = (
            f"; {result.bot.name} has no admin, so run "
            f"neurokit auth admin {added}"
        )
    print(
        f"{prog}: added {added} as a user{no_admin}; {TAKES_EFFECT}",
        file=stdout,
    )
    return 0
