"""Calls a broker in process and applies the outcome rules to its reply.

Read ``call`` first for tool authors, and ``send_command`` for the
command line. A reply counts only when it is one JSON
reply within the cap that matches its HTTP status. Before a connection
opens a command has changed nothing, and after one opens a mutation may
already have run.
"""

import http.client
import json
import os
import socket
import threading
from urllib.parse import urlsplit

from neurokit.answer import Done, Fail
from neurokit.server.manifest_checks import (
    Command,
    Manifest,
    ManifestError,
    decode_and_validate_args,
    read_and_validate,
)
from neurokit.server.wire import (
    COMMAND_ROUTE_PREFIX,
    SPEC_HEADER,
    ErrorDetail,
    JsonError,
    Reply,
    WriteState,
    decode_reply,
    encode_json_like_go,
    mark_unclear_change_as_unknown,
    quote_like_go,
)

# A broker replies change-unknown up to 2 s after a handler's deadline,
# once it has stopped the handler, so the client waits longer than that.
EXTRA_WAIT_SECONDS = 5
# Room beside the handler's answer for the write field, the request ID
# and the broker's message.
REPLY_ENVELOPE_BYTES = 4 << 10


class BadReply(Exception):
    """The broker's reply was not one JSON reply that matches its status."""


def call(manifest: str | os.PathLike[str], command: str, /, **args) -> object:
    """Runs one command and returns what its function returned.

    The ``neurokit`` binary on PATH checks the arguments against the
    manifest and sends them to the broker. A mutation returns ``Done``.
    An argument passed None is left out, so an optional one takes its
    default and a required one is refused as missing.

    Example::

        call("/opt/scout/manifest.json", "analyze", question=q, context=c)

    Raises:
        Fail: The command, the broker or the binary replied with an error,
            or the binary stopped without a readable reply.
        FileNotFoundError: No ``neurokit`` binary is on PATH.
    """

    try:
        loaded, _ = read_and_validate(os.fspath(manifest))
    except ManifestError as unreadable:
        raise Fail("invalid-request", str(unreadable)) from unreadable
    spec = loaded.commands.get(command)
    if spec is None:
        raise Fail(
            "invalid-request",
            f"{loaded.name} has no command {quote_like_go(command)}",
        )
    # The broker refuses null, so None can only mean "not given".
    sent = {name: value for name, value in args.items() if value is not None}
    try:
        body = encode_json_like_go(sent, sort_keys=True)
        reply = send_command(loaded, command, spec, body)
    except (ManifestError, JsonError) as refused:
        # A JsonError here means the built body is not JSON the broker
        # accepts, such as a float nan argument, so nothing was sent.
        failure = Fail("invalid-request", str(refused))
        if spec.mutating:
            failure.write = "not-sent"
        raise failure from refused
    if reply.error is not None:
        failure = Fail(
            reply.error.code,
            reply.error.message,
            write=str(reply.write) if reply.write else None,
        )
        failure.request_id = reply.error.request_id or None
        raise failure
    result = json.loads(reply.result)
    if reply.write is not None:
        return Done(result, write=str(reply.write))
    return result


def send_command(
    manifest: Manifest, name: str, command: Command, body: bytes
) -> Reply:
    """Checks the body, posts it to the broker and returns the reply.

    It sends the checked body, not the decoded arguments, because only
    the body still holds the approval label the broker audits. The
    client waits the command's deadline plus EXTRA_WAIT_SECONDS for a
    reply, and uses no proxy and no redirect. A body the manifest
    refuses raises ManifestError before anything is sent.

    Raises:
        ManifestError: The manifest refuses the body.
    """

    try:
        decode_and_validate_args(command, body)
    except JsonError as refused:
        # A body that is not one JSON object within the cap is refused too.
        raise ManifestError(str(refused)) from refused
    url = read_broker_url(manifest)
    if url is None:
        missing = ValueError(f"{manifest.broker_url_env} is not set")
        return describe_missing_reply(command.mutating, False, missing)
    timeout = command.deadline_ms / 1000 + EXTRA_WAIT_SECONDS
    # The broker's JSON writer turns each <, > or & into six characters.
    cap = 6 * command.max_response_bytes + REPLY_ENVELOPE_BYTES
    reply, connected, failure = send_request(
        "POST",
        f"{url}{COMMAND_ROUTE_PREFIX}{name}",
        body,
        {SPEC_HEADER: str(manifest.spec)},
        timeout,
        cap,
    )
    if failure is not None:
        return describe_missing_reply(command.mutating, connected, failure)
    if command.mutating:
        return mark_unclear_reply_unknown(reply)
    return reply


def read_broker_url(manifest: Manifest) -> str | None:
    """Returns the address in the manifest's URL variable, or None.

    An operator may write the variable with a trailing slash, so one
    is removed.
    """

    url = os.environ.get(manifest.broker_url_env, "")
    return url.removesuffix("/") or None


def send_request(
    method: str,
    url: str,
    body: bytes | None,
    headers: dict[str, str],
    timeout: float,
    cap: int,
) -> tuple[Reply, bool, Exception | None]:
    """Sends one request and says whether a usable reply came.

    It returns the reply, whether the connection opened, and the reason
    no usable reply came, or None when one did. Brokers sit on internal
    networks, so a proxy or a redirect could only send a request, even
    a change, to the wrong place. So this uses ``http.client`` directly,
    which follows neither.
    """

    connected = False
    connection = None
    timer = None
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return (
                Reply(),
                False,
                ValueError(f'broker URL has no http host: "{url}"'),
            )
        # A port that is not a number raises InvalidURL here. InvalidURL
        # is an HTTPException, so it gives broker-unavailable as in Go.
        if parts.scheme == "https":
            connection = http.client.HTTPSConnection(
                parts.netloc, timeout=timeout
            )
        else:
            connection = http.client.HTTPConnection(
                parts.netloc, timeout=timeout
            )
        connection.connect()
        connected = True
        # The connection timeout only bounds one read, so a broker that
        # trickles bytes would reset it forever and end this exchange
        # only through this timer.
        timer = threading.Timer(timeout, stop_exchange, (connection.sock,))
        timer.start()
        path = parts.path or "/"
        connection.request(method, path, body=body, headers=headers)
        reply = read_matching_reply(connection.getresponse(), cap)
        return reply, True, None
    except (
        OSError,
        http.client.HTTPException,
        BadReply,
        ValueError,
    ) as failure:
        return Reply(), connected, failure
    finally:
        if timer is not None:
            timer.cancel()
        if connection is not None:
            connection.close()


def stop_exchange(sock: socket.socket) -> None:
    """Ends a running exchange by shutting its socket down.

    A read cut this way fails or returns a partial body, so the caller
    reports the same lost reply as any other cut.
    """

    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def read_matching_reply(response: http.client.HTTPResponse, cap: int) -> Reply:
    """Reads at most cap bytes and returns the reply if it fits its status.

    It raises BadReply for any other reply. Every 3xx is refused before
    its body is read, which is stricter than Go's client, because
    following a redirect would send the request to another machine.
    """

    if 300 <= response.status < 400:
        raise BadReply(
            "the broker replied with a redirect, which neurokit never follows"
        )
    data = response.read(cap + 1)
    try:
        if len(data) > cap:
            raise JsonError(f"JSON is larger than {cap} bytes")
        reply = decode_reply(data, cap)
    except (JsonError, ValueError) as decode_error:
        raise BadReply(
            f"HTTP {response.status} with a body that is not a reply: "
            f"{decode_error}"
        ) from decode_error
    mismatch = f"HTTP {response.status} with a reply that does not match it"
    if 200 <= response.status < 300:
        if reply.result is None or reply.error is not None:
            raise BadReply(mismatch)
    elif (
        reply.error is None or not reply.error.code or reply.result is not None
    ):
        raise BadReply(mismatch)
    return reply


def describe_missing_reply(
    mutating: bool, connected: bool, error: Exception
) -> Reply:
    """Returns the Fail for when ``neurokit call`` printed no readable reply.

    The binary may have sent the request before it stopped, so a mutating
    command gets change-unknown, as the binary gives for a lost reply.

    Args:
        manifest: The manifest that call was given.
        command: The command that call ran.
        exit_status: The binary's exit status, such as -9 after a kill.

    Returns:
        broker-unavailable for a command that changes nothing, or
        change-unknown with write unknown for a mutating command.
    """

    message = "no usable reply from the broker: " + str(error)
    if mutating and connected:
        return Reply(
            error=ErrorDetail("change-unknown", message),
            write=WriteState.UNKNOWN,
        )
    if mutating:
        return Reply(
            error=ErrorDetail("broker-unavailable", message),
            write=WriteState.NOT_SENT,
        )
    return Reply(error=ErrorDetail("broker-unavailable", message))


def mark_unclear_reply_unknown(reply: Reply) -> Reply:
    """Turns a mutating reply with an unclear write into change-unknown.

    It applies the broker's unclear-change rule again, so an old or
    broken broker cannot turn a forgotten write into a success.
    """

    code = reply.error.code if reply.error is not None else None
    request_id = reply.error.request_id if reply.error is not None else None
    new_code, new_write = mark_unclear_change_as_unknown(code, reply.write)
    if new_code == code and new_write == reply.write:
        return reply
    return Reply(
        error=ErrorDetail(
            new_code,
            "the change may or may not have reached the provider; "
            "read its state before trying again",
            request_id,
        ),
        write=new_write,
    )
