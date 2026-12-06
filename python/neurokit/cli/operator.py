"""Operator commands, which act on a saved app through docker compose.

Read ``run_operator_command`` first. ``auth`` and ``invite`` forward
into a new container of the app's gateway image, where the same command
does the work; ``status``, ``logs`` and ``restart`` use compose calls.
"""

import json
import time
from collections.abc import Callable, Sequence
from typing import TextIO

from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.transport import AppEntry, ComposeTransport, TransportError

USAGES = {
    "auth": """usage: neurokit auth <place|grant|admin> ...
  place            pick the channels the bot answers in,
                   from every server it is in
  grant <person>   show a code; the person posts it in a
                   picked channel, mentioning the bot
  admin <person>   make a signed-up person the admin
Each restarts the gateway at the end when it runs
(temporary, until the no-restart reload).
The app starts only once it has picked channels and
an admin.""",
    "status": """usage: neurokit status [--json]
Shows the gateway and tool server state, whether the
bot reached Discord, and the servers it is in.
Exits 1 when something is down.""",
    "logs": """usage: neurokit logs [-n <lines>] [-f]
Prints the gateway's container output and the chat
gateway's own log file, newest last.""",
    "restart": """usage: neurokit restart
Restarts only the app's gateway, then waits until it
reaches its chat or fails.""",
    "invite": """usage: neurokit invite [check]
  (none)  invite link with no permissions, so Discord
          makes no bot role; you pick the server
  check   per picked channel: bot in its server, no bot
          role, and View Channel, Read Message History,
          Send Messages, Embed Links, Attach Files""",
}
# Hermes signs in to Discord within seconds; 120 s also covers a slow
# image start after a restart.
_RESTART_LIMIT_S = 120
_POLL_S = 3


def run_operator_command(
    command: str,
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Runs one operator command on app and returns its exit code.

    Args:
        command: ``auth``, ``status``, ``logs``, ``restart`` or
            ``invite``.
        args: The words after the command, with ``--app`` removed.
        app: The saved app the command acts on.
        transport: Runs the compose calls.
        stdout: Where results are printed.
        stderr: Where failures and usage mistakes are printed.
        sleep: Waits between status polls during a restart.
        monotonic: Reads the clock that bounds a restart's wait.

    Returns:
        0 on success, 1 when something is down or a call fails, 2 for a
        usage mistake, or the forwarded command's exit code.
    """
    words = list(args)
    if words[-1:] in (["-h"], ["--help"]) and command != "auth":
        print(USAGES[command], file=stdout)
        return 0
    try:
        match command:
            case "auth":
                return _forward_auth(
                    words, app, transport, stdout, stderr, sleep, monotonic
                )
            case "status" if words in ([], ["--json"]):
                return _show_status(
                    words == ["--json"], app, transport, stdout
                )
            case "logs":
                return _show_logs(words, app, transport, stderr)
            case "restart" if not words:
                return _restart_gateway(
                    app, transport, stdout, stderr, sleep, monotonic
                )
            case "invite" if words in ([], ["check"]):
                return transport.run(
                    ["run", "--rm", "--no-deps", "-T", app.service]
                    + ["neurokit", "invite", *words]
                )
    # ValueError is compose output that is not the JSON asked for.
    except (TransportError, ValueError) as error:
        print(f"neurokit {command}: {error}", file=stderr)
        return 1
    print(USAGES[command], file=stderr)
    return 2


def _forward_auth(
    words: list[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> int:
    """Runs ``neurokit auth`` in a new container, then restarts the gateway.

    The restart runs only after a change that succeeded, and only when
    the gateway runs; a stopped gateway reads the change when it starts.

    Args:
        words: The words after ``auth``.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where results are printed.
        stderr: Where failures are printed.
        sleep: Waits between status polls.
        monotonic: Reads the clock that bounds the wait.

    Returns:
        The forwarded command's exit code when it fails or shows help,
        otherwise the restart's exit code, or 0 for a stopped gateway.
    """
    code = transport.run(
        ["run", "--rm", "--no-deps", app.service, "neurokit", "auth", *words],
        tty=True,
    )
    if code != 0 or not words or "-h" in words or "--help" in words:
        return code
    running = transport.read_output_lines(
        ["ps", "--status", "running", "-q", app.service]
    )
    if not running:
        print(
            "neurokit auth: the gateway is stopped; nothing to restart",
            file=stdout,
        )
        return 0
    # Temporary until the auth design's no-restart reload is built, which
    # reaches the running bot without this restart.
    return _restart_gateway(app, transport, stdout, stderr, sleep, monotonic)


def _restart_gateway(
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> int:
    """Restarts the gateway and waits until it reports "Connected as".

    Args:
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where the Connected as line is printed.
        stderr: Where a failed restart or the time limit is printed.
        sleep: Waits between status polls.
        monotonic: Reads the clock that bounds the wait.

    Returns:
        0 once the gateway reached its chat, otherwise 1.
    """
    code = transport.run(["restart", app.service])
    if code != 0:
        print(f"neurokit restart: docker exited {code}", file=stderr)
        return 1
    deadline = monotonic() + _RESTART_LIMIT_S
    while monotonic() < deadline:
        # Sleep before the first poll, so start usually has moved the old
        # log aside; a slower start can still show the old Connected as line.
        sleep(_POLL_S)
        connected = _read_image_status(app, transport).get("connected_as")
        if connected:
            print(f"Connected as {connected}", file=stdout)
            return 0
    print(
        f"neurokit restart: no Connected as line within {_RESTART_LIMIT_S} s;"
        " see neurokit logs",
        file=stderr,
    )
    return 1


def _show_status(
    as_json: bool, app: AppEntry, transport: ComposeTransport, stdout: TextIO
) -> int:
    """Prints each service's state, the chat sign-in and the servers.

    The tool servers are the services the gateway depends on in the
    compose file.

    Args:
        as_json: Whether to print one JSON object instead of lines.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where the status is printed.

    Returns:
        0 when every service runs and the bot reached its chat, else 1.

    Raises:
        TransportError: When a compose call fails or the compose file
            has no such service. json.loads raises ValueError when
            compose prints something other than JSON.
    """
    # --no-interpolate keeps .env values, such as tokens, out of the output.
    config = json.loads(
        "\n".join(
            transport.read_output_lines(
                ["config", "--no-interpolate", "--format", "json"]
            )
        )
    )
    try:
        depends_on = config["services"][app.service].get("depends_on", {})
    except KeyError as error:
        raise TransportError(f"no service {app.service} in compose") from error
    names = [app.service, *depends_on]
    found = _read_states(
        transport.read_output_lines(
            ["ps", "--all", "--format", "json", *names]
        )
    )
    services = {name: found.get(name, "missing") for name in names}
    image = {}
    if services[app.service] == "running":
        image = _read_image_status(app, transport)
    connected = image.get("connected_as")
    found_servers = image.get("servers")
    servers = found_servers if isinstance(found_servers, list) else []
    if as_json:
        report = {
            "services": services,
            "connected_as": connected,
            "servers": servers,
        }
        print(json.dumps(report), file=stdout)
    else:
        for name, state in services.items():
            print(f"{name}  {state}", file=stdout)
        print(f"Connected as {connected or '(not yet)'}", file=stdout)
        print(f"Servers: {', '.join(servers) or '(none)'}", file=stdout)
    is_up = all(state == "running" for state in services.values())
    return 0 if is_up and connected else 1


def _show_logs(
    words: list[str],
    app: AppEntry,
    transport: ComposeTransport,
    stderr: TextIO,
) -> int:
    """Prints the container output, then the gateway's own log file.

    Args:
        words: The words after ``logs``.
        app: The saved app.
        transport: Runs the compose calls.
        stderr: Where usage mistakes are printed.

    Returns:
        The first failing call's exit code, 2 for bad flags, else 0.
    """
    parser = FlagParser("neurokit logs")
    parser.add_argument("-n", type=int, default=50)
    parser.add_argument("-f", action="store_true")
    try:
        flags = parser.parse_args(words)
    except FlagError as error:
        print(f"neurokit logs: {error}", file=stderr)
        return 2
    lines = str(flags.n)
    code = transport.run(
        ["logs", "--no-log-prefix", "--tail", lines, app.service]
    )
    if code != 0:
        return code
    follow = ["-f"] if flags.f else []
    return transport.run(
        ["exec", "-T", app.service, "neurokit", "logs", "-n", lines, *follow]
    )


def _read_image_status(
    app: AppEntry, transport: ComposeTransport
) -> dict[str, object]:
    """Returns the gateway's own ``neurokit status --json``, or {}.

    A failed call counts as not yet connected, so a restart keeps
    waiting while the gateway starts.

    Args:
        app: The saved app.
        transport: Runs the compose calls.

    Returns:
        The parsed object, such as ``{"connected_as": "notes#1",
        "servers": ["Home"]}``, or {} when the call or parse fails.
    """
    try:
        lines = transport.read_output_lines(
            ["exec", "-T", app.service, "neurokit", "status", "--json"]
        )
        return json.loads("\n".join(lines))
    except (TransportError, ValueError):
        return {}


def _read_states(lines: list[str]) -> dict[str, str]:
    """Maps each service to its state from ``compose ps --format json``.

    Newer compose prints one object per line; older compose prints one
    array.

    Args:
        lines: The output lines.

    Returns:
        Each service's state, such as ``{"gateway": "running"}``.
    """
    text = "\n".join(lines).strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in lines if line.strip()]
    return {row["Service"]: row["State"] for row in rows}
