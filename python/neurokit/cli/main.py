"""Picks the neurokit subcommand and runs it.

Read ``main`` first. Each subcommand's module is imported only when
that subcommand runs, so ``neurokit health`` loads only the standard
library.
"""

import sys
from collections.abc import Callable, Sequence

from neurokit.server.wire import quote_like_go

USAGE = "usage: neurokit serve|run|call|help|health <manifest> ..."


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the subcommand that argv names and returns its exit code.

    A missing or unknown subcommand prints USAGE on stderr and returns
    2.
    """

    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(USAGE, file=sys.stderr)
        return 2
    match args[0]:
        case "serve":
            from neurokit.cli.serve import run_serve_command

            return run_serve_command(args[1:])
        case "run":
            from neurokit.cli.run import run_with_flags

            return run_with_flags(
                args[1:], read_version(), sys.stdout, sys.stderr
            )
        case "call":
            from neurokit.cli.send import run_call

            return run_call(args[1:], sys.stdout, sys.stderr)
        case "help":
            from neurokit.cli.help import run_help

            return run_help(args[1:], read_version(), sys.stdout, sys.stderr)
        case "health":
            from neurokit.cli.send import run_health

            return run_health(args[1:], sys.stdout, sys.stderr)
    print(USAGE, file=sys.stderr)
    return 2


def read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown".

    ``run`` and ``help`` print it, and serve logs it, each asking on
    its own as cmd/neurokit/main.go and serve.go do in Go.
    """

    # Imported here, so health, which prints no version, never loads it.
    import importlib.metadata

    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


class FlagSet:
    """Parses flags as Go's flag package does, error texts included.

    On a flag error, ``serve`` prints its usage line and ``run`` prints
    the error and its usage line, both on stderr and with exit code 2.
    Parsing stops at the first argument that is not a flag, or after
    ``--``. ``-name`` and ``--name`` are one flag, and ``--name=value``
    and ``--name value`` both set it. A boolean flag takes a value only
    as ``--name=value``. A flag given twice calls its on_value twice,
    which is how a list flag repeats.
    """

    def __init__(self, name: str) -> None:
        """Starts an empty set for one subcommand."""

        self._name = name
        self._values: dict[str, Callable[[str], None]] = {}
        self._booleans: dict[str, Callable[[str], None]] = {}

    def add_value_flag(
        self, name: str, on_value: Callable[[str], None]
    ) -> None:
        """Adds a flag that takes a value; on_value may raise ValueError."""

        self._values[name] = on_value

    def add_boolean_flag(
        self, name: str, on_value: Callable[[str], None]
    ) -> None:
        """Adds a flag that alone passes "true", as Go's BoolFunc does."""

        self._booleans[name] = on_value

    def parse_flags(self, args: Sequence[str]) -> list[str]:
        """Calls each flag's on_value in order and returns the rest.

        Raises FlagError with Go's text, such as ``flag provided but not
        defined: -foo``, or HelpRequested for ``-h`` or ``-help`` when no
        flag has that name.
        """

        rest = list(args)
        while rest:
            token = rest[0]
            if len(token) < 2 or token[0] != "-":
                break
            dashes = 2 if token[1] == "-" else 1
            body = token[dashes:]
            if not body:  # a bare "--" ends flag parsing
                return rest[1:]
            if body[0] in "-=":
                raise FlagError(f"bad flag syntax: {token}")
            name, sep, value = body.partition("=")
            if name in self._booleans:
                target = self._booleans[name]
                given = value if sep else "true"
                self._call(target, name, given, bool(sep))
                rest = rest[1:]
                continue
            if name in self._values:
                target = self._values[name]
                if not sep:
                    if len(rest) < 2:
                        raise FlagError(f"flag needs an argument: -{name}")
                    given, rest = rest[1], rest[2:]
                else:
                    given = value
                    rest = rest[1:]
                self._call(target, name, given, True)
                continue
            if name in ("h", "help"):
                raise HelpRequested(name)
            raise FlagError(f"flag provided but not defined: -{name}")
        return rest

    def _call(
        self,
        on_value: Callable[[str], None],
        name: str,
        value: str,
        given: bool,
    ) -> None:
        """Runs the flag's setter, turning a ValueError into Go's text.

        Go words a boolean flag's error in its own way, and quotes the
        value with ``%q``, so a double quote in it gets a backslash.
        """

        try:
            on_value(value)
        except ValueError as exc:
            quoted = quote_like_go(value)
            if name not in self._booleans:
                message = f"invalid value {quoted} for flag -{name}: {exc}"
            elif given:
                message = f"invalid boolean value {quoted} for -{name}: {exc}"
            else:
                message = f"invalid boolean flag {name}: {exc}"
            raise FlagError(message) from exc


class FlagError(ValueError):
    """A flag that Go's flag package refuses, with Go's message."""


class HelpRequested(Exception):
    """``-h`` or ``-help`` was given and no flag of that name exists."""
