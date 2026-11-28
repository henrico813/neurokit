"""``neurokit run``: turn flags into one args object and send it.

A flag's name is the argument's name with ``-`` for ``_``, such as
--slot-id for slot_id. A boolean flag alone means true, a list flag
repeats, and an object argument needs ``neurokit call``.
"""

import json
from collections.abc import Callable, Sequence
from typing import TextIO

from neurokit.cli.main import FlagError, FlagSet, HelpRequested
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

    --help prints the command's help instead. Returns 0, 1 or 2 as
    ``run_call`` does.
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
        body = build_body_from_flags(args[1], command, args[2:])
    except HelpRequested:
        # Only --help needs the help module, so it is imported here.
        from neurokit.cli.help import run_help

        return run_help(args[:2], version, stdout, stderr)
    except FlagError as refused:
        return printer.refuse_arguments(command, refused)
    return printer.check_and_send_command(manifest, args[1], command, body)


def build_body_from_flags(
    name: str, command: Command, flags: Sequence[str]
) -> bytes:
    """Returns the JSON body, leaving out each flag that is not given.

    A value that is not text goes to the manifest check as raw JSON
    text, so run and call refuse a bad number in the same words. The
    body is written as Go's json.Marshal writes a map: sorted keys,
    HTML-escaped.
    """

    values: dict[str, object] = {}
    flagset = FlagSet(name)
    for arg_name in sorted(command.args):
        arg = command.args[arg_name]
        setter = _make_setter(arg_name, arg, values)
        if arg.type == "boolean":
            flagset.add_boolean_flag(arg_name.replace("_", "-"), setter)
        else:
            flagset.add_value_flag(arg_name.replace("_", "-"), setter)
    if command.approval:

        def set_approval(label: str) -> None:
            """Keeps the approval label beside the arguments."""

            values["approval"] = label

        flagset.add_value_flag("approval", set_approval)
    rest = flagset.parse_flags(flags)
    if rest:
        raise FlagError(
            "unexpected argument "
            f"{quote_like_go(rest[0])}; every argument is a flag"
        )
    return encode_json_like_go(values, sort_keys=True)


def _make_setter(
    arg_name: str, arg: Arg, values: dict[str, object]
) -> Callable[[str], None]:
    """Returns the flag's setter for one declared argument."""

    def set_value(text: str) -> None:
        """Keeps one flag's value under the argument's name."""

        if is_nested_arg(arg):
            raise ValueError(_NESTED_MESSAGE)
        item_type = arg.items.type if arg.type == "list" else arg.type
        value: object = text
        if item_type != "string":
            # Values that are not text go to the manifest check as JSON,
            # so run and call refuse a bad number or boolean in the
            # same words.
            if not _is_json_value(text):
                raise ValueError("must be a number, true or false")
            # Go's json.Marshal compacts and HTML-escapes a raw value.
            compact = rewrite_json_text_like_go(text.encode("utf-8"))
            value = RawNumber(compact.decode("utf-8"))
        if arg.type == "list":
            # A list flag repeats, so each value joins the list.
            values.setdefault(arg_name, []).append(value)  # type: ignore
        else:
            values[arg_name] = value

    return set_value


def _is_json_value(text: str) -> bool:
    """Tells whether text is one JSON value, as Go's json.Valid does.

    Python's json accepts NaN, Infinity and -Infinity, which Go and
    the manifest check both refuse, so they fail here too.
    """

    try:
        json.loads(text, parse_constant=_refuse_constant)
    except ValueError:
        return False
    return True


def _refuse_constant(name: str) -> None:
    """Refuses NaN and Infinity the way Go's decoder does."""

    raise ValueError(name)


def is_nested_arg(arg: Arg) -> bool:
    """Tells whether flags cannot write the argument.

    An object, or a list of lists or objects, needs ``neurokit call``,
    because flags cannot write nested values clearly.
    """

    return arg.type == "object" or (
        arg.type == "list"
        and arg.items is not None
        and arg.items.type in ("object", "list")
    )
