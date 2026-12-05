"""``neurokit help``: the version, the commands, or one command's flags."""

from collections.abc import Sequence
from typing import TextIO

from neurokit.cli.main import USAGE
from neurokit.cli.run import is_nested_arg
from neurokit.cli.send import USAGES, Printer, load_command
from neurokit.server.manifest_checks import (
    SPEC_V1,
    Arg,
    Command,
    Manifest,
    ManifestError,
    describe_text,
    read_and_validate,
)


def run_help(
    args: Sequence[str],
    version: str,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Prints plain text and returns 0, or refuses bad arguments as call does.

    With no manifest it still prints ``neurokit <version>, spec 1`` and
    USAGE, so a new install can show its version.

    Args:
        args: Zero to two arguments: an optional manifest path, then an
            optional command name.
        version: The neurokit version to print.
        stdout: Where the help text is printed.
        stderr: Where a refusal is printed.

    Returns:
        0 after printing help, or 2 for bad arguments.
    """
    printer = Printer(stdout, stderr, "help")
    manifest: Manifest | None = None
    error: Exception | None = None
    match len(args):
        case 0:
            pass
        case 1:
            try:
                manifest, _ = read_and_validate(args[0])
            except ManifestError as refused:
                error = refused
        case 2:
            try:
                manifest, command = load_command(args[0], args[1])
            except ManifestError as refused:
                error = refused
        case _:
            error = ValueError("help takes at most a manifest and a command")
    if error is not None:
        return printer.refuse_arguments(None, error)
    print(f"neurokit {version}, spec {SPEC_V1}", file=stdout)
    match len(args):
        case 0:
            print(USAGE, file=stdout)
        case 1:
            _print_command_list(stdout, manifest)
        case 2:
            _print_command_flags(stdout, manifest.commands[args[1]])
    return 0


def _print_command_list(out: TextIO, manifest: Manifest) -> None:
    """Prints each command, sorted, with ``(mutating)`` after a mutating one.

    The last line shows the usage of ``neurokit run``, which runs a command.

    Args:
        out: Where the list is printed.
        manifest: The manifest whose commands are listed.
    """
    print(f"{manifest.name} commands:", file=out)
    for name in sorted(manifest.commands):
        label = name
        if manifest.commands[name].mutating:
            label += " (mutating)"
        print(f"  {label}", file=out)
    print(USAGES["run"], file=out)


def _print_command_flags(out: TextIO, command: Command) -> None:
    """Prints each flag with its limits in words, and --approval when allowed.

    A boolean flag is shown as ``[=false]``, because a bare flag means true.

    Args:
        out: Where the flags are printed.
        command: The command whose flags are printed.
    """
    for arg_name in sorted(command.args):
        arg = command.args[arg_name]
        flag_text = f"--{arg_name.replace('_', '-')}"
        # A boolean flag alone means true, so false is written --name=false.
        if arg.type == "boolean":
            flag_text += "[=false]"
        print(f"  {flag_text}: {_describe_arg(arg)}", file=out)
    if command.approval:
        print(
            "  --approval: a label for the broker's audit log, optional",
            file=out,
        )
    print(USAGES["run"], file=out)


def _describe_arg(arg: Arg) -> str:
    """Returns an argument's limits in words for the help output.

    A string reads as ``text of 1 to 20 characters``, so a person sees the
    limit before running the command.

    Args:
        arg: One manifest argument.

    Returns:
        The limits in words, with ", optional" added for an optional one.
    """
    if is_nested_arg(arg):
        text = "nested values; use neurokit call"
    elif arg.type == "string":
        text = describe_text(arg)
    elif arg.type == "integer":
        text = f"whole number from {arg.min} to {arg.max}"
    elif arg.type == "boolean":
        text = "true or false"
    else:
        text = (
            f"repeat for up to {arg.max_items} items, "
            f"each {_describe_arg(arg.items)}"
        )
    if arg.optional:
        text += ", optional"
    return text
