"""Picks the neurokit subcommand and runs it.

Read ``main`` first. Each subcommand's module is imported only when
that subcommand runs, so ``neurokit health`` loads only the standard
library.
"""

import sys
from collections.abc import Sequence

USAGE = """usage: neurokit serve|run|call|help|health <manifest> ...
       neurokit tools <module file>
       neurokit mcp --person <name> --app <name> --db <kit.db> <tool file>..."""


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
        case "tools":
            from neurokit.tools import run_tools_command

            return run_tools_command(args[1:], sys.stdout, sys.stderr)
        case "mcp":
            from neurokit.app.stdio_server import run_mcp_command

            return run_mcp_command(args[1:], sys.stderr)
    print(USAGE, file=sys.stderr)
    return 2


def read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown".

    ``run`` and ``help`` print it, and serve logs it.
    """

    # Imported here, so health, which prints no version, never loads it.
    import importlib.metadata

    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
