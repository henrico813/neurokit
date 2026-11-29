"""Broker cases this server shares with the Go broker it matches, from
``internal/broker/broker_test.go``: slots and locks, audit, and the
replies for a stop or a hung-up client."""

import io
import json
import threading
import time

from neurokit.server.audit import JsonLog
from neurokit.server.limits import HandlerSlots, SlotWait
from neurokit.server.manifest_checks import parse_and_validate
from neurokit.server.routes import BrokerRoutes, IncomingRequest, RunResult

TEST_MANIFEST = """{
  "name": "demo", "spec": 1, "broker_url_env": "DEMO_BROKER_URL", "max_handlers": 2,
  "program": ["demo"], "check": ["demo", "--check"],
  "commands": {
    "lookup": {"max_body_bytes": 64, "max_response_bytes": 100, "deadline_ms": 5000,
      "args": {"query": {"type": "string", "max_length": 20}}},
    "swap": {"mutating": true, "lock": "write", "approval": true, "errors": ["lineup-locked"],
      "max_body_bytes": 300, "max_response_bytes": 100, "deadline_ms": 5000,
      "args": {"position": {"type": "integer", "min": 1, "max": 9}}}
  }
}"""

VALID_BODY = {"lookup": '{"query":"abc"}', "swap": '{"position":3}'}


def post_command(command, body):
    """Returns the request for one POST to one command."""

    return make_request(
        "POST", f"/commands/{command}", body, {"Neurokit-Spec": "1"}
    )


def make_request(method, target, body, headers=None, is_client_gone=None):
    """Builds one IncomingRequest with the path split as the routes see it."""

    path, _, query = target.partition("?")
    given = {"Neurokit-Spec": "1", **(headers or {})}
    all_headers = {"Content-Length": str(len(body))}
    all_headers.update({k: v for k, v in given.items() if v is not None})
    return IncomingRequest(
        method=method,
        path=path,
        query=query,
        headers=all_headers,
        body=io.BytesIO(body.encode()),
        is_client_gone=is_client_gone or (lambda: False),
    )


def build_routes(manifest_text, runner):
    """Builds the routes and a log buffer; check_ready is always ready."""

    log = io.StringIO()
    routes = BrokerRoutes(
        manifest=parse_and_validate(manifest_text.encode()),
        raw_manifest=manifest_text.encode(),
        runner=runner,
        check_ready=lambda: None,
        log=JsonLog(log),
        stop=threading.Event(),
    )
    return routes, log


def fail_if_run(*_args):
    """A runner that reports any call as a test failure."""

    raise AssertionError("the runner was called")


def decode(body):
    """Reads a reply body, giving every reply an empty error to read."""

    got = json.loads(body)
    got.setdefault("error", {})
    return got


def call(routes, request):
    """Routes one request and returns its status and decoded reply."""

    status, body = routes.answer_request(request)
    return status, decode(body)


def find_log(log, msg):
    """Returns the first log entry with the given msg."""

    for line in log.getvalue().splitlines():
        entry = json.loads(line)
        if entry["msg"] == msg:
            return entry
    raise AssertionError(f"no {msg!r} log entry in:\n{log.getvalue()}")


class TestCheckAndRunCommand:
    """One command from check to run.

    Audit, slot limits, and the refusals that must start no handler.
    """

    def test_write_lock_and_slots_bound_concurrency(self):
        """No more handlers run than max_handlers allows.

        The manifest's cap protects the machine, and two writes at once
        could corrupt what the first one changed.
        """

        state = {"lookup": 0, "swap": 0}
        peak = [0]
        overlapped = [False]
        lock = threading.Lock()

        def run_counting(job):
            """Stands in for the runner; counts overlap of running jobs."""

            with lock:
                state[job.command] += 1
                total = state["lookup"] + state["swap"]
                peak[0] = max(peak[0], total)
                overlapped[0] = overlapped[0] or (
                    state["swap"] > 0 and total > 1
                )
            time.sleep(0.01)  # long enough for other requests to arrive
            with lock:
                state[job.command] -= 1
            if job.mutating:
                return RunResult(
                    exit_code=0, answer=b'{"result":1,"write":"verified"}'
                )
            return RunResult(exit_code=0, answer=b'{"result":1}')

        routes, _ = build_routes(TEST_MANIFEST, SimpleRunner(run_counting))
        threads = []
        failures = []
        for index in range(12):
            command = "swap" if index % 3 == 0 else "lookup"

            def run(command=command):
                """Sends one request from a client thread."""

                status, _ = call(
                    routes, post_command(command, VALID_BODY[command])
                )
                if status != 200:
                    failures.append((command, status))

            thread = threading.Thread(target=run)
            threads.append(thread)
            thread.start()
        for thread in threads:
            thread.join(10.0)
        assert not failures
        assert peak[0] <= 2
        assert not overlapped[0]

    def test_runner_crash_replies_change_unknown(self):
        """A runner exception gives change-unknown, never silent not-sent.

        The change may already have reached the provider, so the caller
        must be told to read the provider's state, and the audit line
        must still record the attempt.
        """

        def crash(job):
            """Stands in for a runner that raises instead of replying."""

            raise RuntimeError("runner bug")

        routes, log = build_routes(TEST_MANIFEST, SimpleRunner(crash))
        status, got = call(routes, post_command("swap", VALID_BODY["swap"]))
        assert status == 502
        assert got["error"]["code"] == "change-unknown"
        assert got["write"] == "unknown"
        assert (
            find_log(log, "runner_panic")["request_id"]
            == got["error"]["request_id"]
        )
        assert find_log(log, "audit")["code"] == "change-unknown"

    def test_stop_before_deadline_replies_unexpected(self):
        """A read that serve's stop cuts short replies unexpected.

        Only the deadline makes a run a timeout, as in Go. A stopped
        handler answering deadline-exceeded would tell the caller to
        allow more time, when the broker was shutting down.
        """

        def run_stopped(job):
            """Stands in for a handler that the stop killed early."""

            routes.stop.set()
            return RunResult(exit_code=-1, answer=b"")

        routes, _ = build_routes(TEST_MANIFEST, SimpleRunner(run_stopped))
        status, got = call(
            routes, post_command("lookup", VALID_BODY["lookup"])
        )

        assert status == 500
        assert got["error"]["code"] == "unexpected"

    def test_request_after_stop_is_refused(self):
        """A request that arrives after stop never starts a handler.

        serve keeps accepting for a moment after stop, and the runner
        stops a handler that starts then, so a mutation could be left
        half-applied with no reply. Go's slot wait fails at once once its
        context is done, even when a slot is free.
        """

        routes, _ = build_routes(TEST_MANIFEST, SimpleRunner(fail_if_run))
        routes.stop.set()
        status, got = call(routes, post_command("swap", VALID_BODY["swap"]))

        assert status == 503
        assert got["error"]["code"] == "not-ready"
        assert got["write"] == "not-sent"


class TestHandlerSlots:
    """Slots go to waiting requests in the order they asked."""

    def test_waiting_write_keeps_its_place(self):
        """A later read cannot take a slot that a waiting write needs.

        Without the queue order, a steady stream of reads would keep one
        slot busy, and a write that needs every slot would never run.
        """

        def return_false() -> bool:
            """Stands for a stop or a hang-up that never comes."""

            return False

        write_waits = threading.Event()
        write_result = []

        def mark_write_waiting() -> bool:
            """Tells the test the write is queued; its client stays."""

            write_waits.set()
            return False

        def wait_for_both_slots() -> None:
            """Asks for both slots, as a write lock does."""

            write_result.append(
                slots.acquire_slots(
                    2, time.monotonic() + 5, return_false, mark_write_waiting
                )
            )

        # A first read holds one of the two slots.
        slots = HandlerSlots(2)
        first = slots.acquire_slots(
            1, time.monotonic() + 5, return_false, return_false
        )
        assert first == SlotWait.TAKEN
        # A write needing both slots queues behind it.
        write = threading.Thread(target=wait_for_both_slots)
        write.start()
        assert write_waits.wait(5)
        # A later read must wait behind the write, though one slot is free.
        later = slots.acquire_slots(
            1, time.monotonic() + 0.2, return_false, return_false
        )
        # Freeing the first read's slot lets the write take both.
        slots.release_slots(1)
        write.join(5)

        assert later == SlotWait.DEADLINE_PASSED
        assert write_result == [SlotWait.TAKEN]


class SimpleRunner:
    """Adapts a function to the Runner protocol."""

    def __init__(self, run):
        """Keeps the function that stands in for the runner."""

        self._run = run

    def run_job(self, job):
        """Runs the function with the job."""

        return self._run(job)
