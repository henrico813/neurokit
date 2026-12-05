"""``neurokit run``: turn flags into one args object and send it.

A flag's name is the argument's name with ``-`` for ``_``, such as
--slot-id for slot_id. A boolean flag alone means true, a list flag
repeats, and an object argument needs ``neurokit call``.
"""

import argparse
import json
from collections.abc import Callable, Sequence
from typing import TextIO

from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.send import Printer, load_command
from neurokit.server.manifest_checks import Arg, Command, ManifestError
from neurokit.server.wire import (
    RawNumber,
    encode_json_like_go,
    quote_like_go,
    rewrite_json_text_like_go,
)

# Flags cannot hold the nested kinds, so run names the way that can.
_NESTED_MESSAGE = (
    "flags cannot hold nested values; use neurokit call with one JSON object"
)


def run_with_flags(
    args: Sequence[str],
    version: str,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Builds the body from the flags and sends it as call does.

    --help prints the command's help instead.

    Args:
        args: The manifest path, the command name, then the flags.
        version: The neurokit version, shown by --help.
        stdout: Where replies and help are printed.
        stderr: Where error lines are printed.

    Returns:
        0, 1 or 2, as ``run_call`` returns them.
    """
    printer = Printer(stdout, stderr, "run")
    if len(args) < 2:
        return printer.refuse_arguments(
            None, ValueError("run needs a manifest and a command")
        )
    try:
        manifest, command = load_command(args[0], args[1])
    except ManifestError as refused:
        return printer.refuse_arguments(None, refused)
    try:
        body = _build_body_from_flags(command, args[2:])
    except _HelpRequested:
        # Only --help needs the help module, so it is imported here.
        from neurokit.cli.help import run_help

        return run_help(args[:2], version, stdout, stderr)
    except FlagError as refused:
        return printer.refuse_arguments(command, refused)
    return printer.check_and_send_command(manifest, args[1], command, body)


def _build_body_from_flags(command: Command, flags: Sequence[str]) -> bytes:
    """Returns the JSON body, leaving out each flag that is not given.

    A value that is not text goes to the manifest check as raw JSON
    text, so run and call refuse a bad number in the same words. Keys
    are sorted and text is HTML-escaped. Raises FlagError for a flag
    argparse refuses.

    Args:
        command: The command whose arguments the flags set.
        flags: The command-line flags that follow the command name.

    Returns:
        The JSON body as bytes.

    Raises:
        _HelpRequested: When the flags include ``-h`` or ``--help``.
    """
    parser = FlagParser("neurokit run")
    for arg_name in sorted(command.args):
        arg = command.args[arg_name]
        flag = "--" + arg_name.replace("_", "-")
        convert = _make_converter(arg)
        if arg.type == "boolean":
            parser.add_argument(
                flag,
                dest=arg_name,
                nargs="?",
                const=RawNumber("true"),
                type=convert,
                default=argparse.SUPPRESS,
            )
        elif arg.type == "list":
            parser.add_argument(
                flag,
                dest=arg_name,
                action="append",
                type=convert,
                default=argparse.SUPPRESS,
            )
        else:
            parser.add_argument(
                flag, dest=arg_name, type=convert, default=argparse.SUPPRESS
            )
    # The manifest check reserves the names approval, help and h, so
    # these flags never clash with an argument's flag.
    if command.approval:
        parser.add_argument("--approval", default=argparse.SUPPRESS)
    parser.add_argument(
        "-h", "--help", action="store_true", default=argparse.SUPPRESS
    )
    values = vars(parser.parse_args(flags))
    if values.pop("help", False):
        raise _HelpRequested()
    return encode_json_like_go(values, sort_keys=True)


def _make_converter(arg: Arg) -> Callable[[str], object]:
    """Returns the function that turns one flag's text into its value.

    argparse calls the function and reports an ArgumentTypeError as a flag
    error.

    Args:
        arg: The manifest argument that the flag sets.

    Returns:
        A function from one flag's text to the value to store.
    """

    def convert(text: str) -> object:
        """Returns the text, or raw JSON text when the type is not text.

        A nested argument, or a value that is not JSON, is refused.

        Args:
            text: The raw text of one flag.

        Returns:
            The text for a string argument. Otherwise, a RawNumber holding
            the compact JSON text.

        Raises:
            argparse.ArgumentTypeError: When the argument is nested, or the
                text is not one JSON value.
        """
        if is_nested_arg(arg):
            raise argparse.ArgumentTypeError(_NESTED_MESSAGE)
        item_type = arg.items.type if arg.type == "list" else arg.type
        if item_type == "string":
            return text
        if not _is_json_value(text):
            raise argparse.ArgumentTypeError(
                f"invalid value {quote_like_go(text)}: "
                "must be a number, true or false"
            )
        # Compact and HTML-escape the raw value, as the reply encoder does.
        compact = rewrite_json_text_like_go(text.encode("utf-8"))
        return RawNumber(compact.decode("utf-8"))

    return convert


def _is_json_value(text: str) -> bool:
    """Tells whether text is one JSON value, as Go's json.Valid does.

    Python's json accepts NaN, Infinity and -Infinity, which Go and
    the manifest check both refuse, so they fail here too.

    Args:
        text: The raw text of one flag.

    Returns:
        True when text is one JSON value, otherwise False.
    """
    try:
        json.loads(text, parse_constant=_refuse_constant)
    except ValueError:
        return False
    return True


def _refuse_constant(name: str) -> None:
    """Refuses NaN and Infinity the way Go's decoder does.

    json.loads calls this for each of those names, so the ValueError makes
    the parse fail.

    Args:
        name: The constant's text, such as ``NaN``.

    Raises:
        ValueError: Always, with the constant's name.
    """
    raise ValueError(name)


def is_nested_arg(arg: Arg) -> bool:
    """Tells whether flags cannot write the argument.

    An object, or a list of lists or objects, needs ``neurokit call``,
    because flags cannot write nested values clearly.

    Args:
        arg: A manifest argument.

    Returns:
        True when flags cannot hold the argument.
    """
    return arg.type == "object" or (
        arg.type == "list"
        and arg.items is not None
        and arg.items.type in ("object", "list")
    )


class _HelpRequested(Exception):
    """``-h`` or ``--help`` was given, so run prints the command's help.

    run_with_flags catches it and returns the help output, so no request is
    sent.
    """
