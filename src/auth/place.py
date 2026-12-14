"""``neurokit auth place``: pick the channels the bot answers in."""

from collections.abc import Sequence
from typing import TextIO

from neurokit.access.register import set_places
from neurokit.auth.command import (
    TAKES_EFFECT,
    call_register,
    make_chat_app_adapter,
    prepare_command,
)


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
    prepared = prepare_command(prog, [], args, stdin, stdout, stderr)
    if isinstance(prepared, int):
        return prepared
    _, install, ask, tell = prepared
    result = call_register(
        prog,
        lambda: set_places(
            install.people, make_chat_app_adapter(install), ask, tell
        ),
        stderr,
    )
    if isinstance(result, int):
        return result
    places = ", ".join(
        f"#{place.name}"
        + (f" in {place.parent_name}" if place.parent_name else "")
        for place in result.places
    )
    print(f"{prog}: registered {places}; {TAKES_EFFECT}", file=stdout)
    return 0
