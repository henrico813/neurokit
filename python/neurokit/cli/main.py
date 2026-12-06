"""Picks the neurokit subcommand and runs it.

Read ``main`` first. Each subcommand's module is imported only when
that subcommand runs, so ``neurokit health`` loads only the standard
library.
"""

import sys
from collections.abc import Sequence

USAGE = """usage: neurokit app-provider check <app folder> [--install <file>]
       neurokit app-provider init <app folder> --chat-app <name>
           --token-env <VAR> --admin-id <id> [--channel <id>]...
           [--install <file>]
       neurokit app-provider start <app folder> [--install <file>]
       neurokit app-provider write-people <people file>
           --chat-app <name> --ids-env <VAR>
       neurokit auth place <app folder> [--install <file>]
       neurokit auth grant <app folder> [--name <name>] [--install <file>]
       neurokit auth admin <app folder> <name> [--install <file>]
       neurokit serve|run|call|help|health <manifest> ...
       neurokit tools <module file>
       neurokit mcp --port <n> --token-env <VAR> [--host <addr>] <tool file>...

app-provider  app provider mode: set up, check or start an app, or write people
auth          at a terminal, pick a bot's places and add people who post a code
serve         start a broker, which runs a tool's commands for callers
run           send one command to a broker, with flags
call          send one command to a broker, with JSON arguments
help          list a manifest's commands, or one command's flags
health        ask whether a broker is ready
tools         write a tool's tools file from its module file
mcp           serve tool files over HTTP, each call in its own process

Tool server mode serves an app's tool files to NeuroKit's plugin. Its only
command is mcp."""


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the subcommand that argv names and returns its exit code.

    ``--help`` and ``-h`` print USAGE on stdout and return 0. A missing
    or unknown subcommand prints USAGE on stderr and returns 2.

    Args:
        argv: The arguments without the program name. None reads
            sys.argv.

    Returns:
        The exit code of the subcommand, or 0 or 2 as described above.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(USAGE, file=sys.stderr)
        return 2
    match args[0]:
        case "--help" | "-h":
            print(USAGE, file=sys.stdout)
            return 0
        case "app-provider":
            from neurokit.app.app_provider import main as run_app_provider

            return run_app_provider(args[1:], sys.stdout, sys.stderr)
        case "auth":
            from neurokit.app.auth_commands import main as run_auth

            return run_auth(args[1:], sys.stdin, sys.stdout, sys.stderr)
        case "serve":
            from neurokit.cli.serve import run_serve_command

            return run_serve_command(args[1:])
        case "run":
            from neurokit.cli.run import run_with_flags

            return run_with_flags(
                args[1:], _read_version(), sys.stdout, sys.stderr
            )
        case "call":
            from neurokit.cli.send import run_call

            return run_call(args[1:], sys.stdout, sys.stderr)
        case "help":
            from neurokit.cli.help import run_help

            return run_help(args[1:], _read_version(), sys.stdout, sys.stderr)
        case "health":
            from neurokit.cli.send import run_health

            return run_health(args[1:], sys.stdout, sys.stderr)
        case "tools":
            from neurokit.tools import run_tools_command

            return run_tools_command(args[1:], sys.stdout, sys.stderr)
        case "mcp":
            from neurokit.app.http_server import run_mcp_command

            return run_mcp_command(args[1:], sys.stderr)
    print(USAGE, file=sys.stderr)
    return 2


def _read_version() -> str:
    """Returns the installed neurokit-broker version, or "unknown".

    ``run`` and ``help`` print it.

    Returns:
        The version string, or "unknown" when the package is not installed.
    """
    # Imported here, so health, which prints no version, never loads it.
    import importlib.metadata

    try:
        return importlib.metadata.version("neurokit-broker")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
