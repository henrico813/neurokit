"""Tests for call and serve_broker, mostly against the greeter test tool."""

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import neurokit
from neurokit.testing import serve_broker

TESTS_DIR = Path(__file__).resolve().parent
# swap's 100 ms deadline keeps the client's wait short. call checks
# only the arguments, so no program or check runs.
_DEMO_MANIFEST = """{
  "name": "demo", "spec": 1, "broker_url_env": "DEMO_BROKER_URL",
  "max_handlers": 1, "program": ["demo"], "check": ["true"],
  "commands": {
    "lookup": {"deadline_ms": 100, "max_body_bytes": 200,
      "max_response_bytes": 100,
      "args": {"query": {"type": "string", "max_length": 20}}},
    "swap": {"mutating": true, "approval": true, "deadline_ms": 100,
      "max_body_bytes": 200, "max_response_bytes": 4096,
      "args": {"position": {"type": "integer", "min": 1, "max": 9}}}}
}"""
_DEMO_ARGS = {
    "lookup": {"query": "kim"},
    "swap": {"position": 3, "approval": "policy:test"},
}


@pytest.fixture(scope="module")
def greeter_manifest(tmp_path_factory):
    """Runs the Python serve on a manifest written for greeter.

    Yields:
        The path of the manifest that serve runs.
    """
    work = tmp_path_factory.mktemp("greeter")
    path = work / "greeter.json"
    (work / "token").write_text("secret")
    with pytest.MonkeyPatch.context() as env:
        # serve runs python3, which must be this one, with pydantic.
        python_bin = Path(sys.executable).parent
        env.setenv("PATH", f"{python_bin}:{os.environ['PATH']}")
        # The handler imports neurokit from python/ and greeter from tests/.
        env.setenv("PYTHONPATH", f"{TESTS_DIR.parent}:{TESTS_DIR}")
        env.setenv("GREETER_DIR", str(work))
        subprocess.run(
            [sys.executable, "-m", "neurokit", "manifest", "greeter", path],
            cwd=TESTS_DIR,
            check=True,
        )
        with serve_broker(path) as url:
            env.setenv("GREETER_URL", url)
            yield path


class _LostReplyHandler(http.server.BaseHTTPRequestHandler):
    """Takes the request and closes the connection without replying."""

    def do_POST(self):
        """Reads the whole body, so the request counts as delivered."""
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self.connection.close()

    def log_message(self, *args):
        """Writes nothing, so only the caller under test speaks."""


class _FakeBrokerHandler(http.server.BaseHTTPRequestHandler):
    """Answers each POST with the answer function a test sets."""

    def do_POST(self):
        """Runs the test's answer on this request."""
        self.answer(self)

    def log_message(self, *args):
        """Writes nothing, so only the caller under test speaks."""


def _serve_fake_broker(tmp_path, monkeypatch, request, answer):
    """Starts a broker that runs answer on each request.

    With answer None, DEMO_BROKER_URL names a port nothing listens on.

    Returns:
        The path of a manifest for that broker, with lookup and swap.
    """
    path = tmp_path / "manifest.json"
    path.write_text(_DEMO_MANIFEST, encoding="utf-8")
    if answer is None:
        # Nothing listens on a port that was just closed.
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        host, port = probe.getsockname()
        probe.close()
    else:
        handler = type(
            "Handler", (_FakeBrokerHandler,), {"answer": staticmethod(answer)}
        )
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request.addfinalizer(server.shutdown)
        host, port = server.server_address
    monkeypatch.setenv("DEMO_BROKER_URL", f"http://{host}:{port}")
    return path


def _send_json(handler, status, body):
    """Sends status and body as a JSON reply."""
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.end_headers()
    handler.wfile.write(body.encode("utf-8"))


def _answer_html_like_proxy(handler):
    """Answers 502 with an HTML body, as a proxy in the way does."""
    _send_json(handler, 502, "<html>Bad Gateway</html>")


def _redirect_elsewhere(handler):
    """Answers with a redirect, which the client must never follow."""
    handler.send_response(307)
    handler.send_header("Location", "/elsewhere")
    handler.end_headers()


def _answer_result_without_write(handler):
    """Answers the mutation with a result but no write, as an old broker."""
    _send_json(handler, 200, '{"result":"swapped"}')


def _answer_error_without_write(handler):
    """Answers the mutation with an error but no write, as an old broker."""
    _send_json(
        handler,
        502,
        '{"error":{"code":"provider-rejected","message":"no",'
        '"request_id":"req-2"}}',
    )


def _answer_escaped_near_cap(handler):
    r"""Answers the mutation with 4,000 ``&`` sent as six-byte escapes.

    The answer fits swap's 4096-byte cap, and the broker's JSON writer
    sends each ``&`` as ``\u0026``, so the reply holds 24,000 bytes.
    """
    escaped = "\\u0026" * 4000
    _send_json(handler, 200, f'{{"result":"{escaped}","write":"verified"}}')


def _hold_without_answer(handler):
    """Takes the request and holds the connection past the client's wait."""
    handler.rfile.read(int(handler.headers.get("Content-Length", 0)))
    time.sleep(8)


class TestServeBroker:
    """Starting a real broker for a tool's own tests."""

    def test_raises_with_reason_when_serve_stops(
        self, greeter_manifest, tmp_path, monkeypatch
    ):
        """serve_broker raises with serve's reason if the broker cannot start.

        A start-up check can fail when a tool's tests start its real broker,
        such as when a secret is missing. Without the reason, the author sees
        only a timeout or a refused connection.
        """
        # Point the test tool's start-up check at an empty folder, so its
        # secret is missing.
        monkeypatch.setenv("GREETER_DIR", str(tmp_path))

        with (
            pytest.raises(RuntimeError) as raised,
            serve_broker(greeter_manifest),
        ):
            pass

        assert "check failed: FileNotFoundError" in str(raised.value)


class TestCall:
    """What call gives back for each way a command ends."""

    @pytest.mark.parametrize(
        ("command", "args", "expected"),
        [
            pytest.param(
                "greet",
                {"name": "Ann"},
                {"greeting": "hello Ann"},
                id="read",
            ),
            pytest.param(
                "save-greeting",
                {"text": "hi", "approval": "policy:test"},
                neurokit.Done({"saved": "hi"}, write=neurokit.VERIFIED),
                id="mutation",
            ),
        ],
    )
    def test_returns_what_function_returned(
        self, greeter_manifest, command, args, expected, tmp_path, monkeypatch
    ):
        """``call`` returns the function's value, and a mutation's write.

        This runs the whole path: the written manifest, serve, the
        handler and the answer pipe. A caller that lost the write could
        not tell a verified change from one that may not have happened.
        PATH holds only an empty folder, so the test fails if call()
        starts any program.
        """
        monkeypatch.setenv("PATH", str(tmp_path))
        result = neurokit.call(greeter_manifest, command, **args)

        assert result == expected

    def test_raises_function_fail_with_request_id(self, greeter_manifest):
        """``call`` raises the function's Fail with its write and request ID.

        The write tells the caller whether a retry is safe, and the request
        ID finds the request in the broker's log.
        """
        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(greeter_manifest, "save-greeting", text="")

        failure = raised.value
        assert (failure.code, failure.write) == ("empty-greeting", "not-sent")
        assert failure.request_id.startswith("req-")

    def test_leaves_out_none_arguments(self, greeter_manifest):
        """An argument passed None is not sent, so it counts as not given.

        Fantasy passes ``drop_player=None`` when nothing is dropped. Sent
        as null, the broker refuses it; a required argument passed None
        must still be refused, as missing.
        """
        result = neurokit.call(
            greeter_manifest, "greet", name="Ann", title=None
        )
        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(greeter_manifest, "greet", name=None)

        assert result == {"greeting": "hello Ann"}
        assert raised.value.message == "name is required"

    @pytest.mark.parametrize(
        ("command", "args", "code", "write"),
        [
            pytest.param(
                "greet", {"name": "Ann"}, "broker-unavailable", None, id="read"
            ),
            pytest.param(
                "save-greeting",
                {"text": "hi", "approval": "policy:test"},
                "change-unknown",
                "unknown",
                id="mutation",
            ),
        ],
    )
    def test_call_raises_fail_when_reply_lost(
        self, greeter_manifest, monkeypatch, command, args, code, write
    ):
        """``call`` raises Fail when the broker closes without replying.

        A lost mutation may already have made its change, so it must
        never read as broker-unavailable, which callers retry. Only a
        connection that never opened proves nothing was sent, which
        ``test_call_outcome_follows_reply_and_connection`` covers for
        each way a connection ends.
        """
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _LostReplyHandler
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, port = server.server_address
        try:
            monkeypatch.setenv("GREETER_URL", f"http://{host}:{port}")
            with pytest.raises(neurokit.Fail) as raised:
                neurokit.call(greeter_manifest, command, **args)
        finally:
            server.shutdown()

        assert (raised.value.code, raised.value.write) == (code, write)

    @pytest.mark.parametrize(
        ("url", "command", "args", "write"),
        [
            pytest.param(
                "http://[::1",
                "greet",
                {"name": "Ann"},
                None,
                id="bad-ipv6-read",
            ),
            pytest.param(
                "http://[::1",
                "save-greeting",
                {"text": "hi", "approval": "policy:test"},
                "not-sent",
                id="bad-ipv6-mutation",
            ),
            pytest.param(
                "http://" + "a" * 70 + ".com",
                "greet",
                {"name": "Ann"},
                None,
                id="long-label-read",
            ),
            pytest.param(
                "http://" + "a" * 70 + ".com",
                "save-greeting",
                {"text": "hi", "approval": "policy:test"},
                "not-sent",
                id="long-label-mutation",
            ),
        ],
    )
    def test_call_raises_fail_on_bad_url(
        self, greeter_manifest, monkeypatch, url, command, args, write
    ):
        """A broker URL no socket can open gives Fail, not a traceback.

        Operators write the URL variable by hand, and a caller that
        handles only Fail must get the same broker-unavailable as for a
        refused connection, with write not-sent for a mutation.
        """
        monkeypatch.setenv("GREETER_URL", url)

        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(greeter_manifest, command, **args)

        assert raised.value.code == "broker-unavailable"
        assert raised.value.write == write

    def test_call_raises_fail_on_nan_argument(self, greeter_manifest):
        """An argument holding float nan gives invalid-request, not JsonError.

        The old client sent NaN and the broker refused it as
        invalid-request, so a caller that handles only Fail must not
        see the encoder's error escape call().
        """
        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(greeter_manifest, "greet", name=float("nan"))

        assert raised.value.code == "invalid-request"

    def test_call_waits_deadline_plus_five_seconds(
        self, tmp_path, monkeypatch, request
    ):
        """``call`` gives the broker its deadline plus 5 s before giving up.

        A client that gives up at the deadline invents its own
        change-unknown before the broker's reply; one that never gives
        up hangs its caller. swap's deadline is 100 ms, so call waits
        5.1 s after sending.
        """
        path = _serve_fake_broker(
            tmp_path, monkeypatch, request, _hold_without_answer
        )

        start = time.monotonic()
        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(path, "swap", **_DEMO_ARGS["swap"])
        waited = time.monotonic() - start

        assert raised.value.code == "change-unknown"
        assert raised.value.write == "unknown"
        assert 5.05 < waited < 6.0, f"gave up after {waited:.2f} s"

    @pytest.mark.parametrize(
        ("command", "answer", "code", "write", "reason"),
        [
            pytest.param(
                "lookup",
                None,
                "broker-unavailable",
                None,
                "",
                id="read-refused-connection",
            ),
            pytest.param(
                "swap",
                None,
                "broker-unavailable",
                "not-sent",
                "",
                id="refused-connection",
            ),
            pytest.param(
                "swap",
                _answer_html_like_proxy,
                "change-unknown",
                "unknown",
                "HTTP 502 with a body that is not a reply",
                id="html-from-proxy",
            ),
            pytest.param(
                "swap",
                _redirect_elsewhere,
                "change-unknown",
                "unknown",
                "replied with a redirect",
                id="redirect",
            ),
            pytest.param(
                "swap",
                _answer_result_without_write,
                "change-unknown",
                "unknown",
                "",
                id="result-without-write",
            ),
            pytest.param(
                "swap",
                _answer_error_without_write,
                "change-unknown",
                "unknown",
                "",
                id="error-without-write",
            ),
        ],
    )
    def test_call_outcome_follows_reply_and_connection(
        self,
        tmp_path,
        monkeypatch,
        request,
        command,
        answer,
        code,
        write,
        reason,
    ):
        """A mutation reads as not sent only when the connection was refused.

        A refused connection gives broker-unavailable, with write
        not-sent for a mutation, since only it proves nothing was sent.
        Any other unclear reply, such as a proxy's HTML page, a redirect,
        or an old broker's reply with no write, must give change-unknown,
        or a caller could repeat a change that was made. Where a case
        gives a reason, the message must hold it, which shows call read
        that reply.
        """
        path = _serve_fake_broker(tmp_path, monkeypatch, request, answer)

        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(path, command, **_DEMO_ARGS[command])

        assert raised.value.code == code
        assert raised.value.write == write
        assert reason in raised.value.message

    def test_call_sends_arguments_with_spec_header(
        self, tmp_path, monkeypatch, request
    ):
        """``call`` posts the arguments to their route with Neurokit-Spec.

        Without the spec header the broker refuses every call, and a body
        that lost the approval label would leave the audit without it.
        """
        got = {}

        def answer(handler):
            """Keeps what the broker received and answers verified."""
            got["path"] = handler.path
            got["spec"] = handler.headers.get("Neurokit-Spec")
            length = int(handler.headers.get("Content-Length", 0))
            got["body"] = json.loads(handler.rfile.read(length))
            _send_json(handler, 200, '{"result":"swapped","write":"verified"}')

        path = _serve_fake_broker(tmp_path, monkeypatch, request, answer)

        result = neurokit.call(path, "swap", **_DEMO_ARGS["swap"])

        assert result == neurokit.Done("swapped", write=neurokit.VERIFIED)
        assert got == {
            "path": "/commands/swap",
            "spec": "1",
            "body": _DEMO_ARGS["swap"],
        }

    @pytest.mark.parametrize(
        ("command", "args", "write", "message"),
        [
            pytest.param(
                "swap2",
                {"position": 3},
                None,
                'demo has no command "swap2"',
                id="unknown-command",
            ),
            pytest.param(
                "swap",
                {"position": 3, "colour": "red"},
                "not-sent",
                "colour",
                id="unknown-argument",
            ),
        ],
    )
    def test_call_refuses_bad_request_without_sending(
        self, tmp_path, monkeypatch, request, command, args, write, message
    ):
        """A bad command or argument gives invalid-request, and nothing leaves.

        invalid-request must mean nothing ran, so the caller fixes the
        call instead of checking whether a change happened.
        """
        asked = []

        def answer(handler):
            """Notes the request and answers as if the broker ran it."""
            asked.append(handler.path)
            _send_json(handler, 200, '{"result":"the broker ran"}')

        path = _serve_fake_broker(tmp_path, monkeypatch, request, answer)

        with pytest.raises(neurokit.Fail) as raised:
            neurokit.call(path, command, **args)

        assert not asked, f"the broker got {asked}"
        assert raised.value.code == "invalid-request"
        assert raised.value.write == write
        assert message in raised.value.message

    def test_call_accepts_escaped_reply_near_cap(
        self, tmp_path, monkeypatch, request
    ):
        """A reply whose escapes make it six times the answer cap still reads.

        The broker writes each ``<``, ``>`` and ``&`` as six bytes, so a
        client that capped the reply at the answer's own size would turn
        a verified change into change-unknown.
        """
        path = _serve_fake_broker(
            tmp_path, monkeypatch, request, _answer_escaped_near_cap
        )

        result = neurokit.call(path, "swap", **_DEMO_ARGS["swap"])

        assert result == neurokit.Done("&" * 4000, write=neurokit.VERIFIED)
