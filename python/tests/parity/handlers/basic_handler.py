"""The handler the parity cases run, chosen by NEUROKIT_COMMAND.

One script serves both servers, so a difference in a reply or a log line
comes from the broker and not from the handler. Each branch prints and
answers the same way under the Go server and the Python server.
"""

import json
import os
import signal
import sys
import time

HUGE_LINE_BYTES = 100 * 1024
BLANK_LINES = 300
NOISE_LINE_BYTES = 4200
NOISE_LINES = 20


def main():
    """Answers one request, then exits with the code its branch chooses."""

    # The Go child dies from SIGPIPE when the broker closes the answer pipe
    # after an oversized answer. CPython turns that write into a
    # BrokenPipeError, so ask for the signal here and die the same way.
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    command = os.environ.get("NEUROKIT_COMMAND", "")
    stdin = sys.stdin.buffer.read() if not sys.stdin.isatty() else b""
    if command == "echo":
        send({"result": {"args": json.loads(stdin or b"{}"), "ran": True}})
    elif command == "stdin":
        sys.stdout.buffer.write(b"stdin " + stdin + b"\n")
        sys.stdout.flush()
        send({"result": {"ran": True}})
    elif command == "env-report":
        report_environment()
        send({"result": {"ran": True}})
    elif command == "boom":
        send(
            {
                "error": {
                    "code": "forbidden",
                    "message": "that slot belongs to someone else",
                }
            }
        )
        sys.exit(1)
    elif command == "undeclared":
        send({"error": {"code": "provider-down", "message": "no provider"}})
        sys.exit(1)
    elif command == "declared-error":
        send({"error": {"code": "gone-fishing", "message": "not today"}})
        sys.exit(1)
    elif command == "crash":
        sys.stderr.write("crash line one\ncrash line two\n")
        sys.stderr.flush()
        sys.exit(3)
    elif command == "silent-crash":
        sys.exit(2)
    elif command == "empty-answer":
        pass
    elif command == "bad-answer":
        os.write(3, b"this is not JSON")
    elif command == "answer-number-html":
        # Bytes go to fd 3 as written, so json.dumps normalizing cannot
        # hide a broker encoder change.
        os.write(3, b'{"result":{"a":1.50,"b":"<&> \xc3\xa9"}}')
    elif command == "answer-escapes":
        # Go passes a result's string escapes on as the handler wrote them.
        os.write(3, b'{"result": {"s": "caf\\u00e9 a\\/b \\u0001"}}')
    elif command == "answer-separators":
        os.write(3, b'{"result":{"sep":"a\xe2\x80\xa8b\xe2\x80\xa9c"}}')
    elif command == "answer-null-result":
        os.write(3, b'{"result":null}')
    elif command == "answer-infinity":
        os.write(3, b'{"result":{"v":Infinity}}')
    elif command == "answer-files-key":
        os.write(3, b'{"result":{"ran":true},"files":["one.txt"]}')
    elif command == "killed-at-deadline":
        sys.stderr.write("starting the long wait\n")
        sys.stderr.flush()
        time.sleep(5)
    elif command == "over-cap-answer":
        send({"result": {"blob": "z" * 70000}})
    elif command == "noise-one-huge-line":
        sys.stdout.buffer.write(b"n" * HUGE_LINE_BYTES)
        sys.stdout.flush()
        send({"result": {"ran": True}})
    elif command == "noise-past-budget":
        out = sys.stdout.buffer
        out.write(b"\r\n" * BLANK_LINES)
        for _ in range(NOISE_LINES):
            out.write(b"k" * NOISE_LINE_BYTES + b"\n")
        out.flush()
        send({"result": {"ran": True}})
    elif command == "both-streams":
        sys.stdout.write("out one\n")
        sys.stdout.flush()
        sys.stderr.write("err one\n")
        sys.stderr.flush()
        sys.stdout.write("out two\n")
        sys.stdout.flush()
        send({"result": {"ran": True}})
    elif command == "write-verified":
        args = json.loads(stdin or b"{}")
        sys.stdout.write(
            "approval absent: " + str("approval" not in args) + "\n"
        )
        sys.stdout.flush()
        send({"result": {"saved": args.get("text", "")}, "write": "verified"})
    elif command == "write-sent":
        send({"result": {"ran": True}, "write": "sent"})
    elif command == "write-missing":
        send({"result": {"ran": True}})
    elif command == "write-not-sent-error":
        send(
            {
                "error": {"code": "forbidden", "message": "no"},
                "write": "not-sent",
            }
        )
        sys.exit(1)
    elif command == "write-verified-error":
        send(
            {
                "error": {"code": "forbidden", "message": "no"},
                "write": "verified",
            }
        )
        sys.exit(1)
    elif command == "write-failed-sent":
        send(
            {
                "error": {"code": "verification-failed", "message": "no"},
                "write": "sent",
            }
        )
        sys.exit(1)
    elif command == "write-failed-not-sent":
        send(
            {
                "error": {"code": "verification-failed", "message": "no"},
                "write": "not-sent",
            }
        )
        sys.exit(1)
    elif command == "write-change-unknown-sent":
        send(
            {
                "error": {"code": "change-unknown", "message": "who knows"},
                "write": "sent",
            }
        )
        sys.exit(1)
    elif command in ("slow", "blocker"):
        time.sleep(1.2)
        send({"result": {"ran": True}})
    elif command == "quick":
        send({"result": {"ran": True}})
    else:
        sys.stderr.write(f"no branch for {command}\n")
        sys.stderr.flush()
        sys.exit(4)


def send(payload):
    """Writes payload as the answer on file 3, the broker's answer pipe."""

    os.write(3, json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def report_environment():
    """Logs the handler environment in a way two runs can compare."""

    names = sorted(name for name in os.environ if name.startswith("NEUROKIT_"))
    sys.stdout.write("neurokit env: " + " ".join(names) + "\n")
    sys.stdout.write(
        "manifest set: " + str(_is_set("NEUROKIT_MANIFEST")) + "\n"
    )
    sys.stdout.write(
        "mutating: " + os.environ.get("NEUROKIT_MUTATING", "unset") + "\n"
    )
    sys.stdout.write(
        "deadline positive: "
        + str(_is_positive(os.environ.get("NEUROKIT_DEADLINE_MS", "")))
        + "\n"
    )
    tmpdir = os.environ.get("TMPDIR", "")
    sys.stdout.write(
        "tmpdir writable: "
        + str(bool(tmpdir) and os.access(tmpdir, os.W_OK | os.X_OK))
        + "\n"
    )
    sys.stdout.write("extra seen: " + str(_is_set("PARITY_EXTRA")) + "\n")
    sys.stdout.flush()


def _is_set(name):
    """Returns whether the named variable holds a value."""

    return bool(os.environ.get(name))


def _is_positive(text):
    """Returns whether text is a whole number greater than zero."""

    return text.isdigit() and int(text) > 0


if __name__ == "__main__":
    main()
