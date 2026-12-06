"""Tests for the Discord adapter, against a fake Discord web server.

The answers follow Discord's documentation. No test talks to Discord,
so these tests do not show that Discord still answers this way.
"""

import json
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from neurokit.access.discord import DiscordAdapter
from neurokit.access.adapter import AccountKind, ChatAppNoAnswer

TOKEN = "fake-token"
MISSING_ACCESS = {"message": "Missing Access", "code": 50001}
RATE_LIMITED = {
    "message": "You are being rate limited.",
    "retry_after": 1.5,
    "global": False,
}


class FakeDiscord(BaseHTTPRequestHandler):
    """Answers each path from the server's ``answers`` table.

    An answer is a status and a JSON body, or None to close the
    connection with no answer. A request without the token gets 401.
    """

    def do_GET(self):
        """Sends the answer for the requested path."""
        answer = self.server.answers.get(
            self.path, (404, {"message": "Unknown Channel", "code": 10003})
        )
        if self.headers["Authorization"] != f"Bot {TOKEN}":
            answer = (401, {"message": "401: Unauthorized", "code": 0})
        if answer is None:
            self.close_connection = True
            return
        status, body = answer
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        """Keeps request lines out of the test output."""


@pytest.fixture
def discord():
    """A running fake Discord server whose answers a test fills in."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeDiscord)
    server.answers = {
        "/users/@me": (200, {"id": "999", "username": "notesbot"})
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def connect(server):
    """Returns an adapter that sends its requests to the fake server."""
    return DiscordAdapter(
        TOKEN, api_url=f"http://127.0.0.1:{server.server_port}"
    )


def make_message(message_id, author, content, mentions=("999",), **extra):
    """Returns a message object with the fields the adapter reads."""
    return {
        "id": message_id,
        "type": 0,
        "content": content,
        "author": author,
        "mentions": [{"id": user_id} for user_id in mentions],
        "edited_timestamp": None,
        **extra,
    }


class TestDiscordAdapter:
    """The facts the core reads from Discord's answers."""

    def test_read_claims_maps_messages_after_mark(self, discord):
        """Messages after the mark become claims, oldest first.

        A bot, a webhook or an edited message read as a person's post
        would let a forged claim add an account. Kim's ID is Discord's
        documented example, made on 2016-04-30.
        """
        kim = {"id": "175928847299117063", "username": "kimname"}
        otherbot = {"id": "222", "username": "otherbot", "bot": True}
        discord.answers |= {
            "/channels/444/messages?limit=1": (
                200,
                [make_message("700", kim, "hi", ())],
            ),
            "/channels/444/messages?after=700&limit=100": (
                200,
                [
                    make_message("704", kim, "K7QF-2MXD", mentions=()),
                    make_message("703", kim, "<@999> K7QF-2MXD"),
                    make_message(
                        "702", kim, "<@999> K7QF-2MXD", webhook_id="77"
                    ),
                    make_message(
                        "701",
                        kim,
                        "<@!999> K7QF-2MXD",
                        edited_timestamp="2026-12-05T10:01:00+00:00",
                    ),
                    make_message("705", otherbot, "<@999> K7QF-2MXD"),
                ],
            ),
        }
        adapter = connect(discord)

        claims = adapter.read_claims(adapter.mark_newest_message("444"))

        kim_id = "175928847299117063"
        assert [
            (
                claim.account.id,
                claim.account.shown_name,
                claim.account.kind,
                claim.text,
                claim.ordinary,
            )
            for claim in claims
        ] == [
            (kim_id, "kimname", AccountKind.PERSON, "K7QF-2MXD", False),
            (kim_id, "kimname", AccountKind.BOT, "K7QF-2MXD", True),
            (kim_id, "kimname", AccountKind.PERSON, "K7QF-2MXD", True),
            ("222", "otherbot", AccountKind.BOT, "K7QF-2MXD", True),
        ]
        assert claims[0].account.created == datetime(
            2016, 4, 30, 11, 18, 25, 796000, tzinfo=UTC
        )

    @pytest.mark.parametrize(
        "answer, says, wait",
        [
            ((403, MISSING_ACCESS), "403: Missing Access", None),
            ((502, {}), "502", None),
            ((429, RATE_LIMITED), "429", 1.5),
            ((429, {**RATE_LIMITED, "retry_after": "soon"}), "429", None),
            (None, "no answer from Discord", None),
            ((200, {"username": "notesbot"}), "unexpected shape", None),
        ],
        ids=[
            "refusal",
            "server-error",
            "rate-limit",
            "rate-limit-bad-wait",
            "no-answer",
            "unexpected-shape",
        ],
    )
    def test_get_bot_raises_no_answer(self, answer, says, wait, discord):
        """Each failed answer raises ChatAppNoAnswer with its reason.

        The commands turn it into the chat-app-answers refusal, so the
        operator needs Discord's reason and wait, and never the token. An
        answer missing a field must not end the command in a traceback.
        """
        discord.answers["/users/@me"] = answer

        with pytest.raises(ChatAppNoAnswer) as caught:
            connect(discord).get_bot()

        assert says in str(caught.value)
        assert caught.value.wait_seconds == wait
        assert TOKEN not in str(caught.value)

    def test_get_bot_error_hides_bad_token(self, discord):
        """A token with a line break raises ChatAppNoAnswer without it.

        http.client refuses such a header with an error that repeats it,
        so the token would reach the operator's screen and logs.
        """
        adapter = DiscordAdapter(
            "secret\nvalue", api_url=f"http://127.0.0.1:{discord.server_port}"
        )

        with pytest.raises(ChatAppNoAnswer) as caught:
            adapter.get_bot()

        assert "secret" not in str(caught.value)
