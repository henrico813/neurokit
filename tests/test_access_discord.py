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
ADMINISTRATOR = 1 << 3
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
# The rights invite check asks for, as src/invite.py lists them.
NEEDED_RIGHTS = (
    VIEW_CHANNEL
    | SEND_MESSAGES
    | EMBED_LINKS
    | ATTACH_FILES
    | READ_MESSAGE_HISTORY
)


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


def make_role_overwrite(role_id, allow=0, deny=0):
    """Returns a channel overwrite that sets one role's rights."""
    return {"id": role_id, "type": 0, "allow": str(allow), "deny": str(deny)}


def make_member_overwrite(member_id, allow=0, deny=0):
    """Returns a channel overwrite that sets one member's rights."""
    return {
        "id": member_id,
        "type": 1,
        "allow": str(allow),
        "deny": str(deny),
    }


def serve_channel(server, overwrites, bot_roles):
    """Fills in channel 444 of server 555, where @everyone has NEEDED_RIGHTS.

    bot_roles maps each role the bot, 999, holds to that role's rights,
    such as ``{"777": ADMINISTRATOR}``.
    """
    everyone = {"id": "555", "permissions": str(NEEDED_RIGHTS)}
    roles = [
        {"id": role_id, "permissions": str(rights)}
        for role_id, rights in bot_roles.items()
    ]
    server.answers.update(
        {
            "/channels/444": (
                200,
                {
                    "id": "444",
                    "guild_id": "555",
                    "permission_overwrites": overwrites,
                },
            ),
            "/guilds/555/roles": (200, [everyone, *roles]),
            "/guilds/555/members/999": (200, {"roles": list(bot_roles)}),
        }
    )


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


class TestReadBotChannelRights:
    """The rights invite check reads for the bot in one channel."""

    @pytest.mark.parametrize(
        ("overwrites", "bot_roles", "held"),
        [
            pytest.param(
                [make_member_overwrite("999", allow=VIEW_CHANNEL)],
                {},
                NEEDED_RIGHTS,
                id="rights-from-everyone-role",
            ),
            pytest.param(
                [make_role_overwrite("555", deny=SEND_MESSAGES)],
                {},
                NEEDED_RIGHTS - SEND_MESSAGES,
                id="channel-denies-everyone",
            ),
            pytest.param(
                [
                    make_role_overwrite("555", deny=SEND_MESSAGES),
                    make_member_overwrite("999", allow=SEND_MESSAGES),
                ],
                {},
                NEEDED_RIGHTS,
                id="bot-overwrite-beats-everyone-deny",
            ),
            pytest.param(
                [
                    make_role_overwrite("555", deny=SEND_MESSAGES),
                    make_role_overwrite("777", deny=SEND_MESSAGES),
                    make_role_overwrite("778", allow=SEND_MESSAGES),
                ],
                # 778 allows before 777 denies, so applying each overwrite
                # in turn would lose Send Messages.
                {"778": 0, "777": 0},
                NEEDED_RIGHTS,
                id="bot-role-allow-beats-bot-role-deny",
            ),
        ],
    )
    def test_applies_role_rights_then_overwrites(
        self, overwrites, bot_roles, held, discord
    ):
        """The bot's rights start from its roles, then take each overwrite.

        invite check reads these rights. Discord applies the overwrites
        for @everyone, then for the bot's roles, then for the bot, and
        within one step every deny before any allow. A wrong order makes
        invite check report a right the bot lacks, or miss one it holds.
        """
        serve_channel(discord, overwrites, bot_roles)

        rights = connect(discord).read_bot_channel_rights("444")

        assert rights & NEEDED_RIGHTS == held

    def test_administrator_role_holds_every_right(self, discord):
        """A bot role with Administrator holds every right, despite overwrites.

        Discord ignores channel overwrites for an administrator. Without
        this rule, invite check reports rights such a bot already holds
        as missing.
        """
        overwrites = [
            make_role_overwrite("555", deny=SEND_MESSAGES),
            make_member_overwrite("999", deny=VIEW_CHANNEL),
        ]
        serve_channel(discord, overwrites, {"777": ADMINISTRATOR})

        rights = connect(discord).read_bot_channel_rights("444")

        assert rights & NEEDED_RIGHTS == NEEDED_RIGHTS
