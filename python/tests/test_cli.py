"""Tests the call, run and health subcommands against fake brokers.

Each case runs one subcommand in process against a fake broker on a
free port, so the exit code, the printed reply and the error line show
the outcome rules directly.
"""

import http.server
import io
import os
import resource
import socket
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

import pytest

from neurokit.cli.run import run_with_flags
from neurokit.cli.send import run_call, run_health
from neurokit.server.wire import decode_reply

TESTS_DIR = Path(__file__).resolve().parent
PY_DIR = TESTS_DIR.parent

# The Go demo manifest, kept as written so the ported cases check the
# same commands, limits and arguments.
TEST_MANIFEST = """{
  "name": "demo", "spec": 1, "broker_url_env": "DEMO_BROKER_URL", "max_handlers": 1,
  "program": ["demo"], "check": ["true"],
  "commands": {
    "lookup": {"max_body_bytes": 200, "max_response_bytes": 100, "deadline_ms": 100,
      "args": {"query": {"type": "string", "max_length": 20}}},
    "swap": {"mutating": true, "approval": true, "max_body_bytes": 200, "max_response_bytes": 4096, "deadline_ms": 100,
      "args": {"position": {"type": "integer", "min": 1, "max": 9},
        "slot_ids": {"type": "list", "items": {"type": "integer", "min": 1, "max": 9}, "max_items": 3, "optional": true},
        "keep_bench": {"type": "boolean", "optional": true},
        "filter": {"type": "object", "fields": {"team": {"type": "string", "max_length": 9}}, "optional": true},
        "filters": {"type": "list", "items": {"type": "object", "fields": {"team": {"type": "string", "max_length": 9}}}, "max_items": 2, "optional": true}}}
  }
}"""

VALID_ARGS = {"lookup": '{"query":"kim"}', "swap": '{"position":3}'}


def start_broker(tmp_path, monkeypatch, request, handler):
    """Points DEMO_BROKER_URL at a fresh fake broker and writes its manifest.

    The URL ends in a slash, as an operator might write it.

    Args:
        handler: A function taking one request handler, as Go's
            http.HandlerFunc does. It answers GET and POST alike.

    Returns:
        The path of the manifest for that broker.
    """

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), make_handler_class(handler)
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    request.addfinalizer(server.shutdown)
    host, port = server.server_address
    monkeypatch.setenv("DEMO_BROKER_URL", f"http://{host}:{port}/")
    path = tmp_path / "manifest.json"
    path.write_text(TEST_MANIFEST, encoding="utf-8")
    return path


def make_handler_class(func):
    """Returns a request handler class that runs func for GET and POST."""

    class Handler(http.server.BaseHTTPRequestHandler):
        """Runs one function per request and keeps the test output quiet."""

        def do_GET(self):
            """Answers a GET, as the health case sends one."""

            func(self)

        def do_POST(self):
            """Answers a POST, as the call and run cases send one."""

            func(self)

        def log_message(self, *args):
            """Writes nothing, so only the CLI under test prints."""

    return Handler


def read_body(handler):
    """Returns the request body the handler was sent."""

    length = int(handler.headers.get("Content-Length", 0))
    return handler.rfile.read(length)


def send_reply(handler, status, body):
    """Sends the status and body, as Go's httptest reply does."""

    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.end_headers()
    handler.wfile.write(body.encode("utf-8"))


def reset_after_send(handler):
    """Answers by closing the connection, after taking the request."""

    read_body(handler)
    handler.connection.close()


def answer_html_like_proxy(handler):
    """Answers 502 with an HTML body, as a proxy in the way does."""

    send_reply(handler, 502, "<html>Bad Gateway</html>")


def redirect_elsewhere(handler):
    """Answers with a redirect, which the client must never follow."""

    handler.send_response(307)
    handler.send_header("Location", "/elsewhere")
    handler.end_headers()


def trickle_reply(handler):
    """Answers with a valid-looking reply one byte every 0.5 s."""

    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.end_headers()
    try:
        for byte in b'{"result":"ok"}':
            handler.wfile.write(bytes([byte]))
            handler.wfile.flush()
            time.sleep(0.5)
    except OSError:
        pass  # the client hung up, which is the outcome under test


def run_cli(subcommand, *args, version="v0.0.0-test"):
    """Runs one subcommand and returns its exit code, streams and reply.

    stdout must hold exactly one reply, as it must for a caller that
    parses it.
    """

    stdout, stderr = io.StringIO(), io.StringIO()
    if subcommand == "run":
        exit_code = run_with_flags(list(args), version, stdout, stderr)
    elif subcommand == "call":
        exit_code = run_call(list(args), stdout, stderr)
    else:
        exit_code = run_health(list(args), stdout, stderr)
    printed = decode_reply(stdout.getvalue().encode("utf-8"), 1 << 20)
    return exit_code, stdout.getvalue(), stderr.getvalue(), printed


def read_error_code(printed):
    """Returns a printed reply's error code, "" when it has no error."""

    return printed.error.code if printed.error is not None else ""


class TestSendCommand:
    """Sending one checked body and printing one reply."""

    def test_sends_checked_body_with_spec_header(
        self, tmp_path, monkeypatch, request
    ):
        """The body is checked against the manifest and sent with Neurokit-Spec.

        Without the spec header the broker refuses every call, and a
        body rebuilt from the checked arguments would lose the
        approval label the audit needs.
        """

        got = {}

        def answer(handler):
            """Keeps what the broker received and answers swapped."""

            got["path"] = handler.path
            got["spec"] = handler.headers.get("Neurokit-Spec")
            got["body"] = read_body(handler).decode("utf-8")
            send_reply(handler, 200, '{"result":"swapped","write":"verified"}')

        path = start_broker(tmp_path, monkeypatch, request, answer)
        body = '{"position":3,"approval":"policy:test"}'

        exit_code, _, _, _ = run_cli("call", path, "swap", body)

        assert exit_code == 0
        assert got["path"] == "/commands/swap"
        assert got["spec"] == "1"
        assert got["body"] == body

    @pytest.mark.parametrize(
        ("subcommand", "extra", "want_message"),
        [
            pytest.param(
                "call",
                ['{"position":3,"colour":"red"}'],
                "colour",
                id="call-unknown-argument",
            ),
            pytest.param(
                "call",
                ['{"position":'],
                "",
                id="call-body-not-json",
            ),
            pytest.param(
                "run",
                ["--position=3", "--colour=red"],
                "colour",
                id="run-unknown-flag",
            ),
            pytest.param(
                "run",
                ["--position=3", "--filter=team"],
                "neurokit call",
                id="run-object-argument",
            ),
            pytest.param(
                "run",
                ["--position=3", '--filters={"team":"red"}'],
                "neurokit call",
                id="run-list-of-objects",
            ),
            pytest.param(
                "run",
                ["--position=3", "--keep-bench", "false"],
                "unexpected argument",
                id="run-word-after-boolean",
            ),
            pytest.param(
                "run",
                ["---name"],
                "bad flag syntax: ---name",
                id="run-bad-flag-syntax",
            ),
        ],
    )
    def test_bad_arguments_exit_two_without_sending(
        self, tmp_path, monkeypatch, request, subcommand, extra, want_message
    ):
        """Bad arguments exit 2, and no request leaves.

        Exit 2 must mean the same as the broker's invalid-request:
        nothing ran, so the caller fixes the arguments instead of
        checking whether a change happened.
        """

        asked = []

        def answer(handler):
            """Notes the request and answers with a status that is wrong."""

            asked.append(handler.path)
            send_reply(handler, 500, '{"result":"the broker ran"}')

        path = start_broker(tmp_path, monkeypatch, request, answer)

        exit_code, _, stderr, printed = run_cli(
            subcommand, path, "swap", *extra
        )

        assert not asked, f"the broker got {asked}"
        assert exit_code == 2
        assert read_error_code(printed) == "invalid-request"
        assert str(printed.write) == "not-sent"
        assert want_message in printed.error.message
        assert f"usage: neurokit {subcommand}" in stderr

    @pytest.mark.parametrize(
        "case",
        [
            pytest.param(
                {
                    "command": "lookup",
                    "status": 502,
                    "body": (
                        '{"error":{"code":"provider-unavailable",'
                        '"message":"down","request_id":"req-1"}}'
                    ),
                    "exit": 1,
                    "code": "provider-unavailable",
                    "request_id": "req-1",
                    "stderr": (
                        "neurokit call: provider-unavailable: down (req-1)\n"
                    ),
                },
                id="read-error",
            ),
            pytest.param(
                {
                    "command": "swap",
                    "status": 200,
                    "body": '{"result":"swapped","write":"verified"}',
                    "exit": 0,
                    "result": '"swapped"',
                    "write": "verified",
                },
                id="verified-mutation",
            ),
            pytest.param(
                {
                    # A handler answer of 4,000 & characters fits swap's
                    # 4096-byte cap, and the broker sends each one as
                    # \u0026, six bytes.
                    "command": "swap",
                    "status": 200,
                    "body": (
                        '{"result":"'
                        + "\\u0026" * 4000
                        + '","write":"verified"}'
                    ),
                    "exit": 0,
                    "result": '"' + "\\u0026" * 4000 + '"',
                    "write": "verified",
                },
                id="escaped-mutation-near-cap",
            ),
            pytest.param(
                {
                    "command": "swap",
                    "status": 200,
                    "body": '{"result":"swapped"}',
                    "exit": 1,
                    "code": "change-unknown",
                    "write": "unknown",
                    "stderr": "neurokit call: change-unknown: ",
                },
                id="mutation-result-without-write",
            ),
            pytest.param(
                {
                    "command": "swap",
                    "status": 502,
                    "body": (
                        '{"error":{"code":"provider-rejected",'
                        '"message":"no","request_id":"req-2"}}'
                    ),
                    "exit": 1,
                    "code": "change-unknown",
                    "write": "unknown",
                    "request_id": "req-2",
                    "stderr": "neurokit call: change-unknown: ",
                },
                id="mutation-error-without-write",
            ),
        ],
    )
    def test_call_exit_and_output_follow_reply(
        self, tmp_path, monkeypatch, request, case
    ):
        """The reply's code decides the exit code and what is printed.

        Callers act on the exit status and body, so a mutation reply
        with no write, from an old or broken broker, must reach them
        as change-unknown, not as a success.
        """

        def answer(handler):
            """Answers with the case's status and body."""

            send_reply(handler, case["status"], case["body"])

        path = start_broker(tmp_path, monkeypatch, request, answer)

        exit_code, _, stderr, printed = run_cli(
            "call", path, case["command"], VALID_ARGS[case["command"]]
        )

        result = printed.result.decode("utf-8") if printed.result else ""
        write = str(printed.write) if printed.write is not None else ""
        request_id = (
            printed.error.request_id if printed.error is not None else ""
        )
        assert exit_code == case["exit"]
        assert result == case.get("result", "")
        assert read_error_code(printed) == case.get("code", "")
        assert write == case.get("write", "")
        assert request_id == case.get("request_id", "")
        assert stderr.startswith(case.get("stderr", ""))

    @pytest.mark.parametrize(
        ("handler", "want_code", "want_write", "want_reason"),
        [
            pytest.param(
                None,
                "broker-unavailable",
                "not-sent",
                "",
                id="refused-connection",
            ),
            pytest.param(
                reset_after_send,
                "change-unknown",
                "unknown",
                "",
                id="reset-after-send",
            ),
            pytest.param(
                answer_html_like_proxy,
                "change-unknown",
                "unknown",
                "HTTP 502 with a body that is not a reply",
                id="html-from-proxy",
            ),
            pytest.param(
                redirect_elsewhere,
                "change-unknown",
                "unknown",
                "replied with a redirect",
                id="redirect",
            ),
        ],
    )
    def test_lost_reply_outcome_follows_connection_state(
        self,
        tmp_path,
        monkeypatch,
        request,
        handler,
        want_code,
        want_write,
        want_reason,
    ):
        """Keeps a refused connection apart from a lost mutation reply.

        A refused connection is never change-unknown, and a lost reply
        to a mutating command is never broker-unavailable. A tool's old
        client reported a change cut off after sending as never sent, so
        it could be repeated. Only a refused connection proves nothing
        was sent, so mixing these up would hide a write that was sent.
        The HTML and redirect cases also check the error's reason, which
        shows that the client read the reply the case names.
        """

        def answer(h):
            """Refuses other paths and runs the case's handler on swap."""

            if h.path != "/commands/swap":
                send_reply(
                    h,
                    404,
                    '{"error":{"code":"not-found","message":"no such path"}}',
                )
                return
            if handler is not None:
                handler(h)

        path = start_broker(tmp_path, monkeypatch, request, answer)
        if handler is None:
            # Nothing listens on a port that was just closed.
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            dead_host, dead_port = probe.getsockname()
            probe.close()
            monkeypatch.setenv(
                "DEMO_BROKER_URL", f"http://{dead_host}:{dead_port}"
            )

        exit_code, _, _, printed = run_cli(
            "call", path, "swap", VALID_ARGS["swap"]
        )

        assert exit_code == 1
        assert read_error_code(printed) == want_code
        assert str(printed.write) == want_write
        assert want_reason in printed.error.message

    def test_client_waits_deadline_plus_five_seconds(
        self, tmp_path, monkeypatch, request
    ):
        """The client gives the broker its deadline plus 5 s before it gives up.

        A client that gives up at the deadline invents its own
        change-unknown before the broker's reply; one that never gives
        up hangs its caller. swap's deadline is 100 ms, so the client
        waits 5.1 s after sending.
        """

        def answer(handler):
            """Reads the request and never answers."""

            read_body(handler)
            # Hold the connection open past the client's wait, as a
            # broker whose handler is stuck does.
            time.sleep(8)

        path = start_broker(tmp_path, monkeypatch, request, answer)

        start = time.monotonic()
        exit_code, _, _, printed = run_cli(
            "call", path, "swap", VALID_ARGS["swap"]
        )
        waited = time.monotonic() - start

        assert exit_code == 1
        assert read_error_code(printed) == "change-unknown"
        assert str(printed.write) == "unknown"
        assert 5.05 < waited < 6.0, f"gave up after {waited:.2f} s"


class TestRunCommand:
    """One flag per declared argument, named by one rule."""

    def test_run_sends_flags_as_arguments(
        self, tmp_path, monkeypatch, request
    ):
        """greeter's --name Ada becomes the arguments object.

        Every tool gets its flags from its manifest by one rule, so a
        skill can teach run without each tool inventing its own flags.
        """

        got = {}

        def answer(handler):
            """Keeps the body it received and answers swapped."""

            got["body"] = read_body(handler).decode("utf-8")
            send_reply(handler, 200, '{"result":"swapped","write":"verified"}')

        path = start_broker(tmp_path, monkeypatch, request, answer)

        exit_code, _, stderr, _ = run_cli(
            "run",
            path,
            "swap",
            "--position=3",
            "--slot-ids=4",
            "--slot-ids=5",
            "--keep-bench",
            "--approval=policy:test",
        )

        assert exit_code == 0, stderr
        assert (
            got["body"] == '{"approval":"policy:test","keep_bench":true,'
            '"position":3,"slot_ids":[4,5]}'
        )


class TestHealthCommand:
    """The Docker health check: /readyz within 3 s, cheap imports and CPU."""

    def test_health_uses_local_broker_without_env(
        self, tmp_path, monkeypatch, request
    ):
        """With no variable set, health calls the local broker.

        A broker image's Compose health check runs where the URL
        variable is unset, so health must find serve on its own port.
        In CI a skip would leave the fallback untested, so a taken
        port fails there.
        """

        asked = []

        class Local(http.server.BaseHTTPRequestHandler):
            """Answers like serve beside the container, on port 8080."""

            def do_GET(self):
                """Records the path and answers ok."""

                asked.append(self.path)
                send_reply(self, 200, '{"result":"ok"}')

            def log_message(self, *args):
                """Writes nothing, so only the CLI under test prints."""

        try:
            local = http.server.ThreadingHTTPServer(("127.0.0.1", 8080), Local)
        except OSError as taken:
            if os.environ.get("CI"):
                pytest.fail(f"port 8080 is taken: {taken}")
            pytest.skip(f"port 8080 is taken: {taken}")
        threading.Thread(target=local.serve_forever, daemon=True).start()
        request.addfinalizer(local.shutdown)

        def answer_other(handler):
            """Fails the case if health asks another broker."""

            send_reply(handler, 500, '{"error":{"code":"unexpected"}}')

        path = start_broker(tmp_path, monkeypatch, request, answer_other)

        for unset in (True, False):
            if unset:
                monkeypatch.delenv("DEMO_BROKER_URL", raising=False)
            else:
                monkeypatch.setenv("DEMO_BROKER_URL", "")
            asked.clear()

            exit_code, _, stderr, _ = run_cli("health", path)

            assert exit_code == 0, stderr
            assert asked == ["/readyz"], (
                f"with DEMO_BROKER_URL unset {unset}: asked {asked}"
            )

    @pytest.mark.parametrize(
        ("name", "broker", "want_exit", "want_code", "want_stderr_lines"),
        [
            pytest.param(
                "ready",
                lambda h: send_reply(h, 200, '{"result":"ok"}'),
                0,
                "",
                0,
                id="ready",
            ),
            pytest.param(
                "not-ready",
                lambda h: send_reply(
                    h,
                    503,
                    '{"error":{"code":"not-ready",'
                    '"message":"ready failed","request_id":"req-3"}}',
                ),
                1,
                "not-ready",
                1,
                id="not-ready",
            ),
            pytest.param(
                "never-answers",
                lambda h: time.sleep(4),
                1,
                "broker-unavailable",
                1,
                id="never-answers",
            ),
            pytest.param(
                "trickles-reply",
                trickle_reply,
                1,
                "broker-unavailable",
                1,
                id="trickles-reply",
            ),
        ],
    )
    def test_health_exits_one_unless_broker_ready(
        self,
        tmp_path,
        monkeypatch,
        request,
        name,
        broker,
        want_exit,
        want_code,
        want_stderr_lines,
    ):
        """Only a ready broker gives exit 0.

        Compose trusts health's exit status, so a broker that is not
        ready, or never answers, must fail before the next check
        starts.
        """

        def guarded(handler):
            """Passes /readyz to the case's broker and refuses other paths."""

            # Other programs on a developer's machine may probe a new
            # port with GET /, so only /readyz gets the reply under
            # test.
            if handler.path != "/readyz":
                send_reply(
                    handler,
                    404,
                    '{"error":{"code":"not-found","message":"no path"}}',
                )
                return
            broker(handler)

        path = start_broker(tmp_path, monkeypatch, request, guarded)

        start = time.monotonic()
        exit_code, _, stderr, printed = run_cli("health", path)
        waited = time.monotonic() - start

        assert exit_code == want_exit, f"{name}: {stderr}"
        assert read_error_code(printed) == want_code
        lines = [line for line in stderr.splitlines() if line]
        assert len(lines) == want_stderr_lines
        assert waited < 4.5, f"{name}: ended after {waited:.2f} s"

    def test_health_imports_only_standard_library(
        self, tmp_path, monkeypatch, request
    ):
        """A fresh health run imports nothing outside the standard library.

        Docker runs it every 5 s, so a heavy import would cost every
        broker host, and pydantic is the first heavy one to hide here.
        """

        def answer(handler):
            """Answers that the broker is ready."""

            send_reply(handler, 200, '{"result":"ok"}')

        path = start_broker(tmp_path, monkeypatch, request, answer)
        probe = (
            "import sys\n"
            "before = set(sys.modules)\n"
            "import io\n"
            "from neurokit.cli.main import main\n"
            "sys.stdout = io.StringIO()\n"
            "code = main(['health', sys.argv[1]])\n"
            "sys.stdout = sys.__stdout__\n"
            "extra = sorted(\n"
            "    {name.split('.')[0] for name in set(sys.modules) - before}\n"
            "    - set(sys.stdlib_module_names)\n"
            "    - {'neurokit'}\n"
            ")\n"
            "print(','.join(extra))\n"
            "sys.exit(code)\n"
        )
        env = {**os.environ, "PYTHONPATH": str(PY_DIR)}

        finished = subprocess.run(
            [sys.executable, "-c", probe, str(path)],
            capture_output=True,
            env=env,
            check=False,
            text=True,
        )

        assert finished.returncode == 0, finished.stderr
        assert finished.stdout.strip() == "", (
            f"health imported outside the standard library: "
            f"{finished.stdout.strip()}"
        )

    def test_health_uses_under_100_ms_cpu(
        self, tmp_path, monkeypatch, request
    ):
        """A fresh health run uses under 100 ms of CPU, user plus system.

        Docker runs it every 5 s, so the live check stays under 1% of
        a core. It runs the installed console script, as Docker does.
        The child-CPU counter adds up every reaped child of this pytest
        process, so it is read as a difference around the run.
        """

        def answer(handler):
            """Answers that the broker is ready."""

            send_reply(handler, 200, '{"result":"ok"}')

        path = start_broker(tmp_path, monkeypatch, request, answer)
        env = {**os.environ, "PYTHONPATH": str(PY_DIR)}

        script = Path(sysconfig.get_path("scripts")) / "neurokit"
        assert script.exists(), f"{script} is missing; pip install -e ./python"

        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        finished = subprocess.run(
            [str(script), "health", str(path)],
            capture_output=True,
            env=env,
            check=False,
        )
        after = resource.getrusage(resource.RUSAGE_CHILDREN)

        cpu = (after.ru_utime - before.ru_utime) + (
            after.ru_stime - before.ru_stime
        )
        assert finished.returncode == 0, finished.stderr.decode("utf-8")
        assert cpu < 0.1, f"health used {cpu * 1000:.0f} ms of CPU"
