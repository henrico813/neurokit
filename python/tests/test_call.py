"""Tests for call and serve_broker, mostly against the greeter test tool."""

import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import neurokit
from neurokit.testing import serve_broker

TESTS_DIR = Path(__file__).resolve().parent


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
        ``test_lost_reply_outcome_follows_connection_state`` covers for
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
