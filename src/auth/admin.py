"""``neurokit auth admin``: make a signed-up person the admin."""

from collections.abc import Sequence
from typing import TextIO

from neurokit.access.register import set_role
from neurokit.auth.command import (
    TAKES_EFFECT,
    call_register,
    make_chat_app_adapter,
    prepare_command,
)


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
    prepared = prepare_command(prog, ["name"], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    flags, install, ask, tell = prepared
    result = call_register(
        prog,
        lambda: set_role(
            install.people,
            make_chat_app_adapter(install),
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
        f"{TAKES_EFFECT}",
        file=stdout,
    )
    return 0
