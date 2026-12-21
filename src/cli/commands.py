"""The command table and every usage text of the ``neurokit`` command.

``COMMANDS`` lists every command once; the top-level help and
docs/reference/cli.md are made from it. This module imports nothing
from neurokit, so ``neurokit --help`` loads no command's code.
"""

from dataclasses import dataclass
from enum import StrEnum


class CommandGroup(StrEnum):
    """The heading a command sits under in the help, as the help prints it.

    INTERNAL holds the commands an app's image runs, not the operator;
    every other group holds operator commands.
    """

    APPS = "Apps"
    PEOPLE_AND_PLACES = "People and places"
    RUNNING_APP = "Running app"
    CHAT = "Chat"
    INTERNAL = "Internal: an app's image runs these, not you"


APP_USAGE = """usage: neurokit app <add|list|show|rm|default> ...

Saves where each app runs, in
~/.config/neurokit/apps.toml. Edit the file or use
these commands; the commands rewrite the file and
drop its comments.

  add <name> (--ssh <host> | --local)
      --compose <project> --service <service>
      [--admin-service <service>] [--app-user <uid>]
      [--compose-file <path>]... [--env-file <path>]
                  save an app and --local saves each
                  path as an absolute path
  list            saved apps; * marks the default
  show <name>     one app's settings, and the main docker
                  call of status, logs, restart and auth
  rm <name>       forget an app (changes nothing on it)
  default <name>  act on this app when --app is unset

Without --compose-file, compose reads compose.yaml
from the folder each command runs in."""
INIT_USAGE = """usage: neurokit init <app folder> --chat-app <name>
           --token-env <VAR> [--install <file>]
           [--homeserver <url> --bot-id <id>]
Writes app.toml in the app folder, whose name becomes the app name,
and install.toml under ~/.config/neurokit-apps/<app name>/ or at
--install; a missing app folder is created. --chat-app is discord or
matrix; matrix also needs --homeserver, the homeserver's URL, and
--bot-id, the bot's Matrix ID, such as @notes:example.org. Refuses,
writing nothing, a bad folder name or flag value, an existing
app.toml or install.toml, or an --install that names app.toml or the
people file. Then prints the auth commands the app needs before it
starts."""
USAGES = {
    "auth": """usage: neurokit auth <place|grant|admin|revoke> ...
  place            pick where the bot answers: channels
                   in its Discord servers, or Matrix
                   rooms it is in or invited to
  grant <person>   show a code; the person posts it in a
                   picked channel, mentioning the bot;
                   on Matrix, in a room without
                   encryption
  admin <person>   make a signed-up person the admin
  revoke <person>  remove a person; asks nothing
Each restarts the gateway at the end when it runs
(temporary, until the no-restart reload).
The app starts only once it has picked channels and
an admin.""",
    "status": """usage: neurokit status [--json]
Shows the gateway and tool server state and
whether the bot reached Discord or Matrix.
Exits 1 when something is down.""",
    "logs": """usage: neurokit logs [-n <lines>] [-f]
Prints the gateway's container output and the chat
gateway's own log file, newest last.""",
    "restart": """usage: neurokit restart
Restarts only the app's gateway, then waits until it
reaches its chat or fails.""",
    "invite": """usage: neurokit invite [check]
  (none)  Discord: invite link with no permissions, so
          Discord makes no bot role; you pick the server.
          Matrix: the bot ID to invite to each room
  check   Discord, per picked channel: bot in its
          server, no bot role, and View Channel, Read
          Message History, Send Messages, Embed Links,
          Attach Files. Matrix, per picked room: bot in
          the room, power level to send""",
}
GATEWAY_START_USAGE = """usage: neurokit gateway start <app folder> [--install <file>]
Internal: an app's image runs this at start.
To restart a running app, use neurokit restart."""
# What ``neurokit mcp`` and ``neurokit tools`` print for a usage
# mistake. The table below holds a shorter text for each.
MCP_USAGE = (
    "usage: neurokit mcp --port <n> --token-env <VAR> [--host <addr>]"
    " [--output-dir <folder>] [--person <name> --app <name>]"
    " <tool file>..."
)
TOOLS_USAGE = """usage: neurokit tools <module file>
example: neurokit tools sample_tools/notes.py
  writes sample_tools/notes.tools.json"""
MCP_IMPORT_USAGE = """usage: neurokit mcp import <url> --out <file> [--tool <name>]
    [--token-env <VAR>]
example: neurokit mcp import http://127.0.0.1:8931/mcp
    --out browser.tools.json
  writes a starting tools file from an existing MCP server"""
_HELP_HEAD = """usage: neurokit <command> [--app <name>] ...

Look after NeuroKit apps from the machine that
hosts them, or over ssh.
"""
_HELP_TAIL = """
Options
  --app <name>  saved app to act on (default app if unset)
  --version     print the version
  -h, --help    show this help

Full reference: docs/reference/cli.md"""


@dataclass(frozen=True)
class Command:
    """One command, as ``neurokit --help`` and docs/reference/cli.md show it."""

    name: str
    group: CommandGroup
    summary: str
    usage: str
    example: str


COMMANDS = (
    Command(
        "app",
        CommandGroup.APPS,
        "save where each app runs; pick the default",
        APP_USAGE,
        "neurokit app add notes --ssh myserver --compose ai "
        "--service notes-gateway",
    ),
    Command(
        "init",
        CommandGroup.APPS,
        "write a new app's app.toml and install.toml",
        INIT_USAGE,
        "neurokit init notes --chat-app discord --token-env NOTES_BOT_TOKEN",
    ),
    Command(
        "auth",
        CommandGroup.PEOPLE_AND_PLACES,
        "pick the bot's channels; add and remove people",
        USAGES["auth"],
        "neurokit auth grant alice",
    ),
    Command(
        "status",
        CommandGroup.RUNNING_APP,
        "whether the app runs and reaches its chat",
        USAGES["status"],
        "neurokit status --app notes",
    ),
    Command(
        "logs",
        CommandGroup.RUNNING_APP,
        "the gateway's output and its own log",
        USAGES["logs"],
        "neurokit logs -n 100 -f",
    ),
    Command(
        "restart",
        CommandGroup.RUNNING_APP,
        "restart the app's gateway",
        USAGES["restart"],
        "neurokit restart",
    ),
    Command(
        "invite",
        CommandGroup.CHAT,
        "how to invite the bot, or check its rights",
        USAGES["invite"],
        "neurokit invite check",
    ),
    Command(
        "gateway",
        CommandGroup.INTERNAL,
        "start the chat gateway (gateway start)",
        GATEWAY_START_USAGE,
        "neurokit gateway start /opt/app --install /opt/app/install.toml",
    ),
    Command(
        "mcp",
        CommandGroup.INTERNAL,
        "serve tool files over HTTP",
        MCP_USAGE,
        "neurokit mcp --port 8080 --token-env MCP_TOKEN fetch.tools.json",
    ),
    Command(
        "mcp import",
        CommandGroup.INTERNAL,
        "import an existing MCP server's tool list (build step)",
        MCP_IMPORT_USAGE,
        "neurokit mcp import http://127.0.0.1:8931/mcp "
        "--out browser.tools.json",
    ),
    Command(
        "tools",
        CommandGroup.INTERNAL,
        "write a tool's tools file (build step)",
        "usage: neurokit tools <module file>",
        "neurokit tools fetch.py",
    ),
)


def render_help() -> str:
    """Returns the top-level help, one group heading before its commands.

    Returns:
        The help text, without a final newline.
    """
    lines = [_HELP_HEAD]
    group = None
    for command in COMMANDS:
        if command.group != group:
            if command.group == CommandGroup.INTERNAL:
                lines.append("")
            lines.append(command.group)
            group = command.group
        lines.append(f"  {command.name:<12}{command.summary}")
    lines.append(_HELP_TAIL)
    return "\n".join(lines)
