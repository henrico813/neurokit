"""``neurokit restart``: restart the app's gateway and wait for its chat.

``neurokit auth`` calls ``restart_gateway`` and ``wait_until_connected``
after a change, and ``neurokit status`` prints what
``read_image_status`` returns.
"""

import json
import time
from collections.abc import Callable, Sequence
from typing import TextIO

from neurokit.cli.commands import USAGES
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    TransportError,
    build_exec_command,
    require_app_user,
)

# Hermes signs in to Discord within seconds; 120 s also covers a slow
# image start after a restart.
_RESTART_LIMIT_S = 120
_POLL_S = 3


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> int:
    """Runs ``neurokit restart`` on app and returns its exit code.

    Args:
        args: The words after ``restart``, with ``--app`` removed.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where the Connected as line is printed.
        stderr: Where failures and usage mistakes are printed.
        sleep: Waits between status polls.
        monotonic: Reads the clock that bounds the wait.

    Returns:
        0 once the gateway reached its chat, 1 when it did not, or 2
        for a usage mistake.
    """
    if list(args):
        print(USAGES["restart"], file=stderr)
        return 2
    # Refuses before the restart, since the wait needs the app's user.
    require_app_user(app)
    code = restart_gateway(app, transport, stderr)
    if code != 0:
        return code
    return wait_until_connected(
        app, transport, stdout, stderr, sleep, monotonic
    )


def restart_gateway(
    app: AppEntry, transport: ComposeTransport, stderr: TextIO
) -> int:
    """Runs ``docker compose restart`` on the gateway service.

    Args:
        app: The saved app.
        transport: Runs the compose call.
        stderr: Where a failed restart is printed.

    Returns:
        0 when docker restarted the gateway, otherwise 1.
    """
    code = transport.run(["restart", app.service])
    if code != 0:
        print(f"neurokit restart: docker exited {code}", file=stderr)
        return 1
    return 0


def wait_until_connected(
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
) -> int:
    """Waits until the gateway reports "Connected as" after a restart.

    Args:
        app: The saved app, which must set app_user.
        transport: Runs the compose calls.
        stdout: Where the Connected as line is printed.
        stderr: Where the time limit is printed.
        sleep: Waits between status polls.
        monotonic: Reads the clock that bounds the wait.

    Returns:
        0 once the gateway reached its chat, otherwise 1.
    """
    deadline = monotonic() + _RESTART_LIMIT_S
    while monotonic() < deadline:
        # Sleep before the first poll, so start usually has moved the old
        # log aside; a slower start can still show the old Connected as line.
        sleep(_POLL_S)
        connected = read_image_status(app, transport).get("connected_as")
        if connected:
            print(f"Connected as {connected}", file=stdout)
            return 0
    print(
        f"neurokit restart: no Connected as line within {_RESTART_LIMIT_S} s;"
        " see neurokit logs",
        file=stderr,
    )
    return 1


def read_image_status(
    app: AppEntry, transport: ComposeTransport
) -> dict[str, object]:
    """Returns the gateway's own ``neurokit status --json``, or {}.

    A failed call counts as not yet connected, so a restart keeps
    waiting while the gateway starts. An app with no app_user still
    raises TransportError, before any call.

    Args:
        app: The saved app.
        transport: Runs the compose calls.

    Returns:
        The parsed object, such as ``{"connected_as": "notes#1"}``, or
        {} when the call or parse fails.
    """
    status_args = build_exec_command(app, ["status", "--json"])
    try:
        lines = transport.read_output_lines(status_args)
        return json.loads("\n".join(lines))
    except (TransportError, ValueError):
        return {}
