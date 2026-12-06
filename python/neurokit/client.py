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
_EXTRA_WAIT_SECONDS = 5
# Room beside the handler's answer for the write field, the request ID
# and the broker's message.
REPLY_ENVELOPE_BYTES = 4 << 10


class _BadReply(Exception):
    """The broker's reply was not one JSON reply that matches its status.

    _read_matching_reply raises it, and send_request reports it as a failure
    instead of letting it escape.
    """


def call(manifest: str | os.PathLike[str], command: str, /, **args) -> object:
    """Runs one command and returns what its function returned.

    The manifest checks the arguments, and send_command posts them to the
    broker named by the manifest's URL variable. A mutation returns
    ``Done``. An argument passed None is left out, so an optional one takes
    its default and a required one is refused as missing.

    Example::

        call("/opt/scout/manifest.json", "analyze", question=q, context=c)

    Args:
        manifest: The path to the manifest file for the broker.
        command: The command's name in the manifest.
        **args: The command's arguments by name. None is left out.

    Returns:
        What the command's function returned, or Done when the reply
        reports a write.

    Raises:
        Fail: The manifest is unreadable, the command is not in it, the
            arguments are refused, or the broker replied with an error or
            no usable reply. Its code says which.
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
    client waits the command's deadline plus _EXTRA_WAIT_SECONDS for a
    reply, and uses no proxy and no redirect. A body the manifest
    refuses raises ManifestError before anything is sent.

    Args:
        manifest: The manifest that gives the broker URL variable and spec.
        name: The command's name, as the route names it.
        command: The command's entry in the manifest, with its limits.
        body: The encoded JSON arguments to send.

    Returns:
        The broker's reply. A failure reply stands in when none came back.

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
    timeout = command.deadline_ms / 1000 + _EXTRA_WAIT_SECONDS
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
        return _mark_unclear_reply_unknown(reply)
    return reply


def read_broker_url(manifest: Manifest) -> str | None:
    """Returns the address in the manifest's URL variable, or None.

    An operator may write the variable with a trailing slash, so one
    is removed.

    Args:
        manifest: The manifest that names the URL variable.

    Returns:
        The URL without a trailing slash, or None when the variable is
        unset or empty.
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

    Args:
        method: The HTTP method, such as POST.
        url: The full URL, starting with http or https.
        body: The request body, or None for no body.
        headers: The request headers.
        timeout: Seconds for the connection and for each read. A timer
            ends the whole exchange at this limit too.
        cap: The most reply bytes to read.

    Returns:
        A tuple of the reply, whether the connection opened, and the
        failure, or None when a usable reply came back.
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
        timer = threading.Timer(timeout, _stop_exchange, (connection.sock,))
        timer.start()
        path = parts.path or "/"
        connection.request(method, path, body=body, headers=headers)
        reply = _read_matching_reply(connection.getresponse(), cap)
        return reply, True, None
    except (
        OSError,
        http.client.HTTPException,
        _BadReply,
        ValueError,
    ) as failure:
        return Reply(), connected, failure
    finally:
        if timer is not None:
            timer.cancel()
        if connection is not None:
            connection.close()


def _stop_exchange(sock: socket.socket) -> None:
    """Ends a running exchange by shutting its socket down.

    A read cut this way fails or returns a partial body, so the caller
    reports the same lost reply as any other cut.

    Args:
        sock: The socket of the running exchange.
    """
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _read_matching_reply(
    response: http.client.HTTPResponse, cap: int
) -> Reply:
    """Reads at most cap bytes and returns the reply if it fits its status.

    It raises _BadReply for any other reply. Every 3xx is refused before
    its body is read, which is stricter than Go's client, because
    following a redirect would send the request to another machine.

    Args:
        response: The HTTP response to read.
        cap: The most body bytes to read.

    Returns:
        The reply, when its body is one reply that matches the status.

    Raises:
        _BadReply: When the status is a redirect, the body is over cap or
            is not one reply, or the reply does not match the status.
    """
    if 300 <= response.status < 400:
        raise _BadReply(
            "the broker replied with a redirect, which neurokit never follows"
        )
    data = response.read(cap + 1)
    try:
        if len(data) > cap:
            raise JsonError(f"JSON is larger than {cap} bytes")
        reply = decode_reply(data, cap)
    except (JsonError, ValueError) as decode_error:
        raise _BadReply(
            f"HTTP {response.status} with a body that is not a reply: "
            f"{decode_error}"
        ) from decode_error
    mismatch = f"HTTP {response.status} with a reply that does not match it"
    if 200 <= response.status < 300:
        if reply.result is None or reply.error is not None:
            raise _BadReply(mismatch)
    elif (
        reply.error is None or not reply.error.code or reply.result is not None
    ):
        raise _BadReply(mismatch)
    return reply


def describe_missing_reply(
    mutating: bool, connected: bool, error: Exception
) -> Reply:
    """Builds the failure reply for when no usable reply came back.

    A mutating command whose connection opened may already have run, so it
    gets change-unknown. One that never connected gets broker-unavailable
    with write not-sent.

    Args:
        mutating: Whether the command changes state, so a lost reply may
            hide a change.
        connected: Whether the connection opened before the failure.
        error: The failure that stopped the exchange.

    Returns:
        change-unknown with write unknown for a mutating command that
        connected, broker-unavailable with write not-sent for a mutating
        command that did not, and broker-unavailable otherwise.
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


def _mark_unclear_reply_unknown(reply: Reply) -> Reply:
    """Turns a mutating reply with an unclear write into change-unknown.

    It applies the broker's unclear-change rule again, so an old or
    broken broker cannot turn a forgotten write into a success.

    Args:
        reply: The broker's reply to check.

    Returns:
        A new change-unknown reply when the pair was unclear, else the same
        reply.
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
