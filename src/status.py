"""``neurokit status``: whether the app runs and reaches its chat.

A service is one container entry in ``compose.yaml``. On the host,
``run_on_host`` asks docker compose for each service's state and the
running gateway for its sign-in. Inside the gateway's container,
``run_in_image`` answers that question as JSON.

A one-shot job is a service that runs once and stops, such as one that
makes a model key. The gateway's ``depends_on`` waits for it with
``service_completed_successfully``.
"""

import json
import os
import re
from collections.abc import Sequence
from typing import TextIO

from neurokit.app.config import InstallConfig, load_image_install
from neurokit.cli.commands import USAGES
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    TransportError,
    require_app_user,
)
from neurokit.gateway.profile import CHAT_APPS, GATEWAY_LOG
from neurokit.restart import read_image_status


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Runs ``neurokit status`` on app and returns its exit code.

    Args:
        args: The words after ``status``, with ``--app`` removed.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where the status is printed.
        stderr: Where a usage mistake is printed.

    Returns:
        0 when the bot reached its chat and every service is up, 1 when
        something is down, or 2 for a usage mistake. A service is up
        when it runs, or for a one-shot job, when it completed.
    """
    words = list(args)
    if words not in ([], ["--json"]):
        print(USAGES["status"], file=stderr)
        return 2
    return _show_status(words == ["--json"], app, transport, stdout)


def run_in_image(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Runs ``neurokit status --json`` inside the gateway's container.

    Args:
        args: The words after ``status``.
        stdout: Where the JSON is printed.
        stderr: Where a usage mistake is printed.

    Returns:
        0 on success, or 2 for a usage mistake.
    """
    install = load_image_install(os.environ)
    if list(args) != ["--json"]:
        print(USAGES["status"], file=stderr)
        return 2
    return _print_status(install, stdout)


def _show_status(
    as_json: bool, app: AppEntry, transport: ComposeTransport, stdout: TextIO
) -> int:
    """Prints each service's state and the chat sign-in.

    The tool servers are the services the gateway depends on in the
    compose file.

    Args:
        as_json: Whether to print one JSON object instead of lines.
        app: The saved app.
        transport: Runs the compose calls.
        stdout: Where the status is printed.

    Returns:
        0 when the bot reached its chat and every service is running
        or, for a one-shot job, completed; else 1.

    Raises:
        TransportError: When a compose call fails, the compose file has
            no such service, or the app sets no app_user. json.loads
            raises ValueError when compose prints something other than
            JSON.
    """
    # Refuses before any compose call, since the sign-in needs the user.
    require_app_user(app)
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
    one_shot_jobs = {
        name
        for name, rule in depends_on.items()
        if rule.get("condition") == "service_completed_successfully"
    }
    found = _read_states(
        transport.read_output_lines(
            ["ps", "--all", "--format", "json", *names]
        ),
        one_shot_jobs,
    )
    services = {name: found.get(name, "missing") for name in names}
    gateway_status = {}
    if services[app.service] == "running":
        gateway_status = read_image_status(app, transport)
    connected = gateway_status.get("connected_as")
    if as_json:
        report = {"services": services, "connected_as": connected}
        print(json.dumps(report), file=stdout)
    else:
        for name, state in services.items():
            print(f"{name}  {state}", file=stdout)
        print(f"Connected as {connected or '(not yet)'}", file=stdout)
    is_up = all(
        state in ("running", "completed") for state in services.values()
    )
    return 0 if is_up and connected else 1


def _read_states(lines: list[str], one_shot_jobs: set[str]) -> dict[str, str]:
    """Maps each service to its state from ``compose ps --format json``.

    Newer compose prints one object per line; older compose prints one
    array.

    Args:
        lines: The output lines.
        one_shot_jobs: The one-shot jobs. One that exited 0 reads
            "completed" instead of "exited", since it did its job.

    Returns:
        Each service's state, such as ``{"gateway": "running"}``.
    """
    text = "\n".join(lines).strip()
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in lines if line.strip()]
    states = {}
    for row in rows:
        service, state = row["Service"], row["State"]
        exited_ok = state == "exited" and row.get("ExitCode") == 0
        states[service] = (
            "completed" if exited_ok and service in one_shot_jobs else state
        )
    return states


def _print_status(install: InstallConfig, stdout: TextIO) -> int:
    """Prints the bot's name from the newest sign-in line as JSON.

    For example ``{"connected_as": "notes#1"}``. connected_as is null
    until Hermes signs in after its last start, since start moves the
    older log aside. No chat app is asked, so this runs inside the
    running gateway as the app's user, with no bot token.

    Args:
        install: The image's install.toml.
        stdout: Where the JSON is printed.

    Returns:
        0, since the host decides what counts as down.
    """
    connected = None
    log = install.data_dir / GATEWAY_LOG
    if log.exists():
        text = log.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            connected = _find_bot_name(line, install) or connected
    report = {"connected_as": connected}
    print(json.dumps(report), file=stdout)
    return 0


def _find_bot_name(line: str, install: InstallConfig) -> str | None:
    """Returns the bot's name when line is a chat app's sign-in line.

    Each chat app's connected_pattern finds its line. A pattern with no
    group, such as Matrix's, gives the bot_id from install.toml.

    Args:
        line: One gateway.log line.
        install: The image's install.toml, which names the chat apps.

    Returns:
        The bot's name or ID, or None when line is no sign-in line.
    """
    for name, chat_app in install.gateway.chat_apps.items():
        if name not in CHAT_APPS:
            continue
        found = re.search(CHAT_APPS[name].connected_pattern, line)
        if found is None:
            continue
        if found.groups():
            return found.group(1).strip()
        return chat_app.bot_id or name
    return None
