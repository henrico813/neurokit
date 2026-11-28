"""``neurokit call`` and ``neurokit health``: print one reply, exit 0-2.

This module checks arguments and prints. ``neurokit.client`` sends the
request and decides what a lost or unclear reply means. ``neurokit
health`` runs every 5 s in a Docker health check, so this module and
everything it imports use only the standard library.
"""

import os
from collections.abc import Sequence
from typing import TextIO

from neurokit import client
from neurokit.server.manifest_checks import (
    Command,
    Manifest,
    ManifestError,
    read_and_validate,
)
from neurokit.server.wire import (
    READYZ_ROUTE,
    ErrorDetail,
    Reply,
    WriteState,
    encode_reply,
    quote_like_go,
)

USAGES = {
    "run": "usage: neurokit run <manifest> <command> [--flags]",
    "call": "usage: neurokit call <manifest> <command> <json>",
    "help": "usage: neurokit help [<manifest> [<command>]]",
    "health": "usage: neurokit health <manifest>",
}

# Broker health checks run every 5 s, so each one ends before the next
# starts.
HEALTH_TIMEOUT_SECONDS = 3.0
# /readyz replies only with ok or a short error, so 4 KiB is plenty.
HEALTH_REPLY_BYTES = client.REPLY_ENVELOPE_BYTES
# An unset URL variable means the check runs beside the broker, so it
# asks serve's port.
LOCAL_BROKER_URL = "http://127.0.0.1:8080"


def run_call(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Checks and sends one JSON object, then prints the reply.

    Returns 0 for a result, 1 for an error, and 2 for bad arguments,
    which it never sends.
    """

    printer = Printer(stdout, stderr, "call")
    if len(args) != 3:
        return printer.refuse_arguments(
            None,
            ValueError("call needs a manifest, a command and one JSON object"),
        )
    try:
        manifest, command = load_command(args[0], args[1])
    except ManifestError as refused:
        return printer.refuse_arguments(None, refused)
    return printer.check_and_send_command(
        manifest, args[1], command, os.fsencode(args[2])
    )


def run_health(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Asks /readyz within 3 s and prints the reply as run_call does.

    An unset or empty URL variable means the check runs beside the
    broker, so it asks http://127.0.0.1:8080.
    """

    printer = Printer(stdout, stderr, "health")
    if len(args) != 1:
        return printer.refuse_arguments(
            None, ValueError("health needs a manifest")
        )
    try:
        manifest, _ = read_and_validate(args[0])
    except ManifestError as refused:
        return printer.refuse_arguments(None, refused)
    url = client.read_broker_url(manifest) or LOCAL_BROKER_URL
    reply, _, failure = client.send_request(
        "GET",
        f"{url}{READYZ_ROUTE}",
        None,
        {},
        HEALTH_TIMEOUT_SECONDS,
        HEALTH_REPLY_BYTES,
    )
    if failure is not None:
        reply = client.describe_missing_reply(False, False, failure)
    return printer.print_reply(reply)


def load_command(manifest_path: str, name: str) -> tuple[Manifest, Command]:
    """Returns the manifest and one command, or raises ManifestError.

    Example message: ``greeter has no command "greet2"``.
    """

    manifest, _ = read_and_validate(manifest_path)
    command = manifest.commands.get(name)
    if command is None:
        raise ManifestError(
            f"{manifest.name} has no command {quote_like_go(name)}"
        )
    return manifest, command


class Printer:
    """Prints one subcommand's replies: JSON on stdout, error lines on stderr.

    An error reply prints one stderr line. Bad arguments print two, the
    error line and then the usage line, as Go's refuseArguments does.
    """

    def __init__(
        self, stdout: TextIO, stderr: TextIO, subcommand: str
    ) -> None:
        """Keeps the streams and the name the stderr line starts with."""

        self._stdout = stdout
        self._stderr = stderr
        self._subcommand = subcommand

    def print_reply(self, reply: Reply) -> int:
        """Prints the reply and returns 0 for a result or 1 for an error.

        The stderr line is ``neurokit <subcommand>: <code>: <message>``,
        with `` (<request id>)`` at the end when the reply has one, so
        a person can find the broker's log entry.
        """

        self._stdout.write(encode_reply(reply).decode("utf-8"))
        if reply.error is None:
            return 0
        line = (
            f"neurokit {self._subcommand}: "
            f"{reply.error.code}: {reply.error.message}"
        )
        if reply.error.request_id:
            line += f" ({reply.error.request_id})"
        print(line, file=self._stderr)
        return 1

    def refuse_arguments(
        self, command: Command | None, error: Exception
    ) -> int:
        """Prints invalid-request and the usage line, and returns 2.

        Nothing was sent, so a refused mutation says write not-sent.
        """

        reply = Reply(error=ErrorDetail("invalid-request", str(error)))
        if command is not None and command.mutating:
            reply = Reply(error=reply.error, write=WriteState.NOT_SENT)
        self.print_reply(reply)
        print(USAGES[self._subcommand], file=self._stderr)
        return 2

    def check_and_send_command(
        self, manifest: Manifest, name: str, command: Command, body: bytes
    ) -> int:
        """Checks the body, sends it, and prints the reply.

        It sends the checked body, not the decoded args, because only
        the body still holds the approval label the broker audits.
        """

        try:
            reply = client.send_command(manifest, name, command, body)
        except ManifestError as refused:
            return self.refuse_arguments(command, refused)
        return self.print_reply(reply)
