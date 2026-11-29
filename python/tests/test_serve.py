"""Cases this server shares with the Go broker it matches, from
``cmd/neurokit/serve_test.go``: start checks, stop handling, and the
body limits."""

import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from io import StringIO
from pathlib import Path

import pytest

import neurokit
from neurokit.cli import main
from neurokit.cli.main import USAGE
from neurokit.cli.serve import (
    ServeError,
    format_addr_text,
    open_listen_socket,
    run_serve_command,
    serve_broker,
)
from neurokit.server.audit import JsonLog
from neurokit.server.runner import GRACE_SECONDS, StopSignal

TEST_MANIFEST = """{
  "name": "demo", "spec": 1, "broker_url_env": "DEMO_BROKER_URL", "max_handlers": 1,
  "program": ["sh", "DIR/handler.sh"], "check": ["true"],
  "commands": {
    "lookup": {"max_body_bytes": 64, "max_response_bytes": 100, "deadline_ms": 5000,
      "args": {"query": {"type": "string", "max_length": 20}}},
    "swap": {"mutating": true, "lock": "write", "max_body_bytes": 64, "max_response_bytes": 100, "deadline_ms": 5000,
      "args": {"position": {"type": "integer", "min": 1, "max": 9}}}
  }
}"""


def write_tool(tmp_path, manifest_text, handler_script):
    """Writes the manifest and handler.sh, with DIR replaced by the folder."""

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(manifest_text.replace("DIR", str(tmp_path)))
    (tmp_path / "handler.sh").write_text(
        handler_script.replace("DIR", str(tmp_path))
    )
    return manifest_path


class ServeHandle:
    """A running serve on a free port, with its log and a way to stop it."""

    def __init__(self, manifest_path):
        """Starts serve in a thread and waits for its serve_start line."""

        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        self.log = StringIO()
        self.stop = StopSignal()
        self.error = None
        self._served = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(listener, manifest_path), daemon=True
        )
        self._thread.start()
        self._wait_for_start()
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}"

    def _run(self, listener, manifest_path):
        """Runs serve_broker, saving a ServeError for the test to read."""

        try:
            serve_broker(
                self.stop, manifest_path, lambda: listener, JsonLog(self.log)
            )
        except ServeError as exc:
            self.error = str(exc)
        self._served.set()

    def _wait_for_start(self):
        """Waits for the serve_start line so tests do not race the start."""

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (
                '"msg":"serve_start"' in self.log.getvalue()
                or self._served.is_set()
            ):
                return
            time.sleep(0.01)
        raise AssertionError("serve never logged serve_start")

    def stop_serve(self):
        """Sets stop like SIGTERM does and returns once serve returns."""

        self.stop.set()
        self._thread.join(10.0)
        return self.error

    def get(self, path):
        """GETs one path and returns the status."""

        try:
            with urllib.request.urlopen(self.url + path, timeout=5.0) as resp:
                resp.read()
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.read()
            return exc.code

    def post(self, command, body, chunked=False, pieces=None):
        """POSTs to one command; chunked sends the pieces slowly."""

        connection = http.client.HTTPConnection(
            "127.0.0.1", parse_port(self.url), timeout=30.0
        )
        connection.putrequest("POST", f"/commands/{command}")
        connection.putheader("Neurokit-Spec", "1")
        if chunked:
            connection.putheader("Transfer-Encoding", "chunked")
            connection.endheaders()
            for piece in pieces:
                connection.send(b"%x\r\n%s\r\n" % (len(piece), piece))
                time.sleep(1.5)
            connection.send(b"0\r\n\r\n")
        else:
            raw = body.encode()
            connection.putheader("Content-Length", str(len(raw)))
            connection.endheaders(raw)
        response = connection.getresponse()
        got = json.loads(response.read())
        got.setdefault("error", {})
        connection.close()
        return response.status, got


def parse_port(url):
    """Returns the port of one local URL."""

    return int(url.rpartition(":")[2])


def run_serve_process(manifest_path):
    """Starts ``neurokit serve`` in its own process and returns the handle.

    The subprocess gets the package this test imports, so the real signal
    handlers and the real listener are the ones under test.
    """

    package_dir = Path(neurokit.__file__).parent.parent
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "neurokit.cli",
            "serve",
            "--listen",
            "127.0.0.1:0",
            str(manifest_path),
        ],
        cwd=manifest_path.parent,
        env={**os.environ, "PYTHONPATH": str(package_dir)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


@pytest.fixture()
def serve(tmp_path):
    """Starts serve for one test and stops it afterwards."""

    started = []

    def start(manifest_text=TEST_MANIFEST, handler_script=""):
        """Starts one serve for the test and remembers it to stop."""

        handle = ServeHandle(
            write_tool(tmp_path, manifest_text, handler_script)
        )
        started.append(handle)
        return handle

    yield start
    for handle in started:
        handle.stop.set()


def is_ipv6_loopback_bindable():
    """Reports whether ::1 can be bound; some containers turn IPv6 off."""

    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
    except OSError:
        return False
    return True


class TestServeCommand:
    """Serve refuses a broken setup before it listens, then serves.

    After stop it must end within the grace period.
    """

    def test_stop_replies_logs_exits_within_grace(self, serve, tmp_path):
        """On stop, both pending requests get a reply and serve exits in time.

        A change started before stop may already have reached the
        provider, so it answers unknown, and the queued one never ran,
        so it answers not-sent. serve must return within the grace
        period and log both request paths, so a supervisor can
        restart it.
        """

        # The handler ignores SIGTERM, so only the grace period ends it.
        handle = serve(
            TEST_MANIFEST, "trap '' TERM; touch DIR/started; sleep 30"
        )
        replies = {}

        def post(name):
            """Posts one swap from a client thread and saves the reply."""

            replies[name] = handle.post("swap", '{"position":3}')

        threading.Thread(target=lambda: post("running"), daemon=True).start()
        for _ in range(500):
            if (tmp_path / "started").exists():
                break
            time.sleep(0.01)
        threading.Thread(target=lambda: post("queued"), daemon=True).start()
        time.sleep(0.1)  # so serve accepts the waiting request before stopping

        start = time.monotonic()
        error = handle.stop_serve()
        elapsed = time.monotonic() - start
        for _ in range(200):
            if len(replies) == 2:
                break
            time.sleep(0.01)

        status, got = replies["running"]
        assert status == 502
        assert got["error"]["code"] == "change-unknown"
        assert got["write"] == "unknown"
        status, got = replies["queued"]
        assert status == 503
        assert got["error"]["code"] == "not-ready"
        assert got["write"] == "not-sent"
        assert error is None
        assert elapsed < GRACE_SECONDS + 1.0
        log = handle.log.getvalue()
        assert log.count('"path":"/commands/swap"') == 2

    def test_slow_body_still_gets_reply(self, serve):
        """A chunked body sent slowly still gets its reply.

        The pieces arrive 1.5 s apart, past the command's 500 ms deadline,
        so the time spent reading the body must not count against that
        deadline.
        """

        manifest_text = TEST_MANIFEST.replace(
            '"deadline_ms": 5000', '"deadline_ms": 500'
        )
        handle = serve(
            manifest_text,
            'echo \'{"result":"swapped","write":"verified"}\' >&3',
        )
        status, got = handle.post(
            "swap", None, chunked=True, pieces=[b'{"posi', b'tion":', b"3}"]
        )
        assert status == 200
        assert got["write"] == "verified"

    @pytest.mark.parametrize(
        "framing",
        [
            b"-1\r\n" + b"x" * 100,
            b"2\r\n{}\r\n0\r\nX: " + b"y" * 4097 + b"\r\n\r\n",
        ],
        ids=["negative-size", "trailer-over-4096"],
    )
    def test_bad_chunked_framing_is_refused(self, serve, framing):
        """A chunked framing Go's reader refuses gets no command reply.

        Python's int reads -1 as a size, and a read of -1 bytes reads to
        the end of the stream, so one client could make the broker hold
        any amount of memory past the body cap. Go also stops a trailer
        block past 4096 bytes, and the port must refuse both, as Go does.
        """

        handle = serve(TEST_MANIFEST, 'echo \'{"result":"ok"}\' >&3')
        connection = http.client.HTTPConnection(
            "127.0.0.1", parse_port(handle.url), timeout=10.0
        )
        connection.putrequest("POST", "/commands/lookup")
        connection.putheader("Neurokit-Spec", "1")
        connection.putheader("Transfer-Encoding", "chunked")
        connection.endheaders()
        connection.send(framing)
        # End the stream, so a reader that ignores the cap still returns.
        connection.sock.shutdown(socket.SHUT_WR)
        response = connection.getresponse()
        got = json.loads(response.read())
        connection.close()

        assert response.status == 400
        assert got["error"]["code"] == "invalid-request"

    def test_stalled_body_gets_invalid_request(self, serve, monkeypatch):
        """A body that stalls past the read timeout is refused, not held.

        Each stalled client would otherwise hold a server thread open
        forever. Go refuses one at its read deadline, and the port must
        refuse it too.
        """

        monkeypatch.setattr("neurokit.cli.serve.READ_TIMEOUT_SECONDS", 0.5)
        handle = serve(TEST_MANIFEST, 'echo \'{"result":"ok"}\' >&3')
        connection = http.client.HTTPConnection(
            "127.0.0.1", parse_port(handle.url), timeout=10.0
        )
        connection.putrequest("POST", "/commands/lookup")
        connection.putheader("Neurokit-Spec", "1")
        connection.putheader("Content-Length", "50")
        connection.endheaders()
        connection.send(b'{"quer')
        start = time.monotonic()
        response = connection.getresponse()
        elapsed = time.monotonic() - start
        got = json.loads(response.read())
        connection.close()
        assert response.status == 400
        assert got["error"]["code"] == "invalid-request"
        assert elapsed < 5.0, "the stalled body was not timed out"

    def test_header_timeout_closes_stalled_connection(
        self, serve, monkeypatch
    ):
        """A client that stalls inside its headers loses the connection.

        Go cuts one off at its ReadHeaderTimeout, and each stalled
        client would otherwise hold a server thread open forever, so
        the port has to drop it too. Go writes a plain 400 text reply as
        it drops the connection, while this port closes the connection
        with no reply, so the test reads nothing back.
        """

        monkeypatch.setattr(
            "neurokit.cli.serve.READ_HEADER_TIMEOUT_SECONDS", 0.3
        )
        handle = serve()
        sock = socket.create_connection(
            ("127.0.0.1", parse_port(handle.url)), timeout=5.0
        )
        try:
            # Stop inside the headers, so only the header timeout ends this.
            sock.sendall(b"GET /livez HTTP/1.1\r\nHost: x\r\nAc")
            start = time.monotonic()
            data = sock.recv(4096)
            elapsed = time.monotonic() - start
        finally:
            sock.close()
        assert data == b"", "the stalled header client got a reply"
        assert elapsed < 2.0, "the stalled headers were not timed out"

    def test_short_body_gets_invalid_request(self, serve):
        """A body shorter than its Content-Length is refused before any run.

        The handler would otherwise read half a request, so a truncated
        body has to reach the caller as invalid-request, as in Go.
        """

        handle = serve(TEST_MANIFEST, 'echo \'{"result":"ok"}\' >&3')
        connection = http.client.HTTPConnection(
            "127.0.0.1", parse_port(handle.url), timeout=10.0
        )
        connection.putrequest("POST", "/commands/lookup")
        connection.putheader("Neurokit-Spec", "1")
        connection.putheader("Content-Length", "50")
        connection.endheaders()
        # Send fewer bytes than promised, then end the stream.
        connection.send(b'{"query":"abc"}')
        connection.sock.shutdown(socket.SHUT_WR)
        response = connection.getresponse()
        got = json.loads(response.read())
        connection.close()

        assert response.status == 400
        assert got["error"]["code"] == "invalid-request"

    def test_header_values_ignore_surrounding_spaces(self, serve):
        """Spec and length headers that end in a space still get a reply.

        HTTP ignores spaces around a header value, so a client that sends
        them must not get invalid-request for a well-formed call.
        """

        handle = serve(TEST_MANIFEST, 'echo \'{"result":"ok"}\' >&3')
        body = b'{"query":"abc"}'
        connection = http.client.HTTPConnection(
            "127.0.0.1", parse_port(handle.url), timeout=10.0
        )
        connection.putrequest("POST", "/commands/lookup")
        connection.putheader("Neurokit-Spec", "1 ")
        connection.putheader("Content-Length", f"{len(body)} ")
        connection.endheaders(body)
        response = connection.getresponse()
        got = json.loads(response.read())
        connection.close()

        assert response.status == 200
        assert got["result"] == "ok"

    def test_serve_missing_manifest_exits_one(self, tmp_path, capsys):
        """A manifest path that cannot be opened stops serve with one line.

        A wrong path is the common mistake, and a traceback would hide
        which file the operator has to fix.
        """

        code = run_serve_command([str(tmp_path / "absent.json")])
        printed = capsys.readouterr().err

        assert code == 1
        assert printed.startswith("neurokit serve: manifest ")
        assert "cannot read" in printed
        assert printed.count("\n") == 1

    def test_serve_bad_flags_exit_two(self, tmp_path):
        """A bad flag or a missing manifest argument gives exit code two.

        A flag typed wrong must not start a broker on the wrong address.
        """

        manifest_path = write_tool(tmp_path, TEST_MANIFEST, "")
        for args in (
            ["--unknown", str(manifest_path)],
            ["--listen"],
            [str(manifest_path), str(manifest_path)],
            ["-h"],
        ):
            assert run_serve_command(args) == 2

    def test_main_without_known_subcommand_prints_usage(self, capsys):
        """A bare or unknown subcommand prints usage and exits 2.

        The operator learns which commands exist, and a script reading
        exit code 2 can tell a mistyped call from a failing subcommand.
        """

        for args in ([], ["frobnicate"]):
            assert main.main(args) == 2
            assert capsys.readouterr().err == USAGE + "\n"

    def test_main_help_names_modes_and_broker(self, capsys):
        """neurokit --help prints the usage text on stdout and exits 0.

        A new admin reads it to learn which subcommand runs app provider
        mode, and that serve starts a broker rather than the chat app.
        """

        code = main.main(["--help"])
        printed = capsys.readouterr().out

        assert code == 0
        assert printed == USAGE + "\n"
        lines = printed.splitlines()
        assert any(
            line.startswith("app-provider ") and "app provider mode" in line
            for line in lines
        )
        assert any(
            line.startswith("serve ") and "broker" in line for line in lines
        )

    def test_serve_address_in_use_exits_one(self, tmp_path, capsys):
        """serve exits 1 with one line when another process holds the port.

        A supervisor restarting serve has to learn the new start failed
        to bind, and one line naming the failure tells the operator what
        to fix instead of showing a traceback.
        """

        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            taken.listen(1)
            port = taken.getsockname()[1]
            manifest_path = write_tool(tmp_path, TEST_MANIFEST, "")
            code = run_serve_command(
                ["--listen", f"127.0.0.1:{port}", str(manifest_path)]
            )
        printed = capsys.readouterr().err

        assert code == 1
        assert printed.startswith("neurokit serve: ")
        assert printed.count("\n") == 1

    def test_listen_without_host_takes_every_address(self):
        """``:0`` listens on every address, so an IPv4 client reaches it.

        A broker in a container is reached from outside it, so a port
        with no host must not bind loopback only or IPv6 only.
        """

        with open_listen_socket(":0") as listener:
            addr = format_addr_text(listener.getsockname())
            port = listener.getsockname()[1]
            socket.create_connection(("127.0.0.1", port), timeout=5).close()

        assert addr.startswith(("[::]:", "0.0.0.0:"))

    @pytest.mark.skipif(
        not is_ipv6_loopback_bindable(), reason="cannot bind ::1 here"
    )
    def test_listen_reads_bracketed_ipv6_host(self):
        """``[::1]:0`` listens on IPv6 loopback and logs it in brackets.

        Without the brackets cut, ``[::1]`` fails to resolve, so the
        bracketed form that serve_start logs cannot be passed back to
        --listen.
        """

        with open_listen_socket("[::1]:0") as listener:
            addr = format_addr_text(listener.getsockname())

        assert addr.startswith("[::1]:")

    def test_serve_stops_cleanly_on_sigterm(self, tmp_path):
        """A real SIGTERM ends serve with code 0 and one stop log line.

        Containers stop with SIGTERM, so the signal has to reach the
        handler that sets stop; a code other than 0 tells the runtime the
        broker died rather than finished.
        """

        manifest_path = write_tool(tmp_path, TEST_MANIFEST, "")
        process = run_serve_process(manifest_path)
        try:
            started = []
            while True:
                line = process.stderr.readline()
                if not line:
                    break
                started.append(line)
                if '"msg":"serve_start"' in line:
                    break
            process.send_signal(signal.SIGTERM)
            code = process.wait(timeout=15)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=15)
        assert '"msg":"serve_start"' in "".join(started)
        assert code == 0
        assert '"msg":"serve_stop"' in process.stderr.read()


class TestHeadRequests:
    """The routes as a real HTTP client meets them, over the socket."""

    def test_head_reply_keeps_length_drops_body(self, serve):
        """A HEAD reply sends its status and Content-Length, and no body.

        Go answers a HEAD like any other non-GET method, and its HTTP
        layer drops the body. Writing the body here would leave bytes
        that a keep-alive client reads as the start of the next reply.
        The raw socket is used because http.client ignores HEAD bodies.
        """

        handle = serve()
        sock = socket.create_connection(
            ("127.0.0.1", parse_port(handle.url)), timeout=10.0
        )
        try:
            # A POST refusal answers the same route as the HEAD with a
            # body of the same length, so the header has a value to match.
            sock.sendall(
                b"POST /livez HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n"
            )
            refused = read_http_reply(sock)
            sock.sendall(b"HEAD /livez HTTP/1.1\r\nHost: x\r\n\r\n")
            status_line, headers, rest = read_http_head(sock)
            if not rest:
                # Give a wrongly written body a moment to arrive.
                sock.settimeout(0.5)
                try:
                    rest += sock.recv(4096)
                except TimeoutError:
                    pass
        finally:
            sock.close()

        assert refused[0].split()[1] == b"405"
        assert status_line.split()[1] == b"405"
        declared = re.search(rb"Content-Length: (\d+)", headers)
        assert declared is not None
        assert int(declared[1]) == len(refused[2])
        assert rest == b""


def read_http_head(sock):
    """Reads one reply's status line and headers, and any bytes past them."""

    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError("the connection closed mid-reply")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n")[0]
    return status_line, head, rest


def read_http_reply(sock):
    """Reads one complete reply: status line, headers, and its whole body."""

    status_line, head, body = read_http_head(sock)
    length = int(re.search(rb"Content-Length: (\d+)", head).group(1))
    while len(body) < length:
        body += sock.recv(4096)
    return status_line, head, body
