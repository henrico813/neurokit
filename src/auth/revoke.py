"""``neurokit auth revoke``: remove a person from the people file."""

from collections.abc import Sequence
from typing import TextIO

from neurokit.access.register import remove_person
from neurokit.auth.command import (
    TAKES_EFFECT,
    call_register,
    prepare_command,
)


def run_revoke(
    args: Sequence[str], stdin: TextIO, stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``neurokit auth revoke`` and returns its exit code.

    It asks nothing and calls no chat app, so it needs no bot token.

    Args:
        args: The arguments after ``revoke``.
        stdin: The operator's input, which must be a terminal.
        stdout: Where the last line is printed.
        stderr: Where refusals and usage mistakes are printed.

    Returns:
        0 on success, 1 for a refusal, or 2 for bad arguments.
    """
    prog = "neurokit auth revoke"
    prepared = prepare_command(prog, ["name"], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    flags, install, _, _ = prepared
    result = call_register(
        prog,
        lambda: remove_person(install.people, flags.name),
        stderr,
    )
    if isinstance(result, int):
        return result
    no_admin = ""
    if all(person.role != "admin" for person in result.people):
        no_admin = (
            f"; {result.bot.name} has no admin and stops answering "
            "until you run neurokit auth admin"
        )
    print(
        f"{prog}: removed {flags.name}{no_admin}; {TAKES_EFFECT}",
        file=stdout,
    )
    return 0
