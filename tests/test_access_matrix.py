"""Tests for the Matrix adapter, against a fake Matrix homeserver.

The answers follow the Matrix client-server API. No test talks to a
real homeserver, so these tests do not show that one answers this way.
"""

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from neurokit.access.adapter import AccountKind, ChatAppNoAnswer
from neurokit.access.matrix import MatrixAdapter

TOKEN = "fake-token"
BOT = "@notes:example.org"
KIM = "@kim:example.org"
OTHER_BOT = "@bot2:example.org"
API = "/_matrix/client/v3"
NOT_FOUND = {"errcode": "M_NOT_FOUND", "error": "Event not found."}
UNKNOWN_TOKEN = {
    "errcode": "M_UNKNOWN_TOKEN",
    "error": "Invalid access token passed.",
}
RATE_LIMITED = {
    "errcode": "M_LIMIT_EXCEEDED",
    "error": "Too Many Requests",
    "retry_after_ms": 1500,
}


class FakeHomeserver(BaseHTTPRequestHandler):
    """Answers each request from the server's ``answers`` table.

    The table's keys are the method and the unquoted path, such as
    ``GET /_matrix/client/v3/joined_rooms``, plus ``?dir=b`` or
    ``?dir=f`` for a messages read. An answer is a status and a JSON
    body, or None to close the connection with no answer. Each request's
    key and query go to the server's ``requests`` list. A request
    without the token gets 401.
    """

    def do_GET(self):
        """Sends the answer for the requested path."""
        self._answer("GET")

    def do_POST(self):
        """Reads the JSON body, then sends the answer for the path."""
        self.rfile.read(int(self.headers["Content-Length"]))
        self._answer("POST")

    def _answer(self, method):
        """Looks up and sends the answer for one request."""
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        key = f"{method} {urllib.parse.unquote(url.path)}"
        if "dir" in query:
            key += f"?dir={query['dir'][0]}"
        self.server.requests.append((key, query))
        answer = self.server.answers.get(key, (404, NOT_FOUND))
        if self.headers["Authorization"] != f"Bearer {TOKEN}":
            answer = (401, UNKNOWN_TOKEN)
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
def homeserver():
    """A running fake homeserver whose answers a test fills in."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeHomeserver)
    server.requests = []
    server.answers = {
        f"GET {API}/account/whoami": (200, {"user_id": BOT}),
        f"GET {API}/profile/{BOT}": (200, {"displayname": "notes"}),
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def connect(server, token=TOKEN):
    """Returns an adapter that sends its requests to the fake server."""
    return MatrixAdapter(
        token, f"http://127.0.0.1:{server.server_port}", bot_id=BOT
    )


def make_message(
    sender, body, mentions=(BOT,), msgtype="m.text", relates_to=None, edit=None
):
    """Returns an m.room.message event with the fields the adapter reads.

    relates_to marks a reply or a thread message, and edit an edited one.
    """
    content = {"msgtype": msgtype, "body": body}
    if mentions:
        content["m.mentions"] = {"user_ids": list(mentions)}
    if relates_to is not None:
        content["m.relates_to"] = relates_to
    event = {"type": "m.room.message", "sender": sender, "content": content}
    if edit is not None:
        event["unsigned"] = {"m.relations": {"m.replace": edit}}
    return event


def make_state(event_type, content, state_key=""):
    """Returns a state event, such as a room's name."""
    return {"type": event_type, "state_key": state_key, "content": content}


def make_sync():
    """Returns a sync answer with three joined rooms and one invite.

    !a has only an alias, !b is an invite named grants, !c has no name,
    and !d was renamed from old to lobby in its timeline.
    """
    alias = make_state("m.room.canonical_alias", {"alias": "#ops:example.org"})
    return {
        "rooms": {
            "join": {
                "!a:example.org": {
                    "state": {"events": [alias]},
                    "timeline": {"events": []},
                },
                "!c:example.org": {},
                "!d:example.org": {
                    "state": {
                        "events": [make_state("m.room.name", {"name": "old"})]
                    },
                    "timeline": {
                        "events": [
                            make_state("m.room.name", {"name": "lobby"})
                        ]
                    },
                },
            },
            "invite": {
                "!b:example.org": {
                    "invite_state": {
                        "events": [
                            make_state("m.room.name", {"name": "grants"})
                        ]
                    }
                }
            },
        }
    }


class TestMatrixAdapter:
    """The facts the core reads from the homeserver's answers."""

    def test_read_claims_maps_mentions_after_mark(self, homeserver):
        """Messages after the mark that mention the bot become claims.

        A notice, a reply or an edited message read as a person's post
        would let a forged claim add an account. A pill, a pasted ID and
        a typed @name all mention the bot, and the text keeps only the
        code, or the claim-code-alone rule refuses a good post.
        """
        room = "!grants:example.org"
        homeserver.answers |= {
            f"GET {API}/rooms/{room}/messages?dir=b": (
                200,
                {"start": "t1", "chunk": []},
            ),
            f"GET {API}/rooms/{room}/messages?dir=f": (
                200,
                {
                    "chunk": [
                        make_message(KIM, "notes: K7QF-2MXD"),
                        make_message(KIM, f"{BOT} K7QF-2MXD", mentions=()),
                        make_message(KIM, "@notes, K7QF-2MXD", mentions=()),
                        make_message(KIM, "K7QF-2MXD", mentions=()),
                        make_message(
                            KIM,
                            "notes: K7QF-2MXD",
                            relates_to={"rel_type": "m.thread"},
                        ),
                        make_message(KIM, "notes: K7QF-2MXD", edit={}),
                        make_message(
                            OTHER_BOT, "notes: hi", msgtype="m.notice"
                        ),
                        make_message(BOT, "notes: K7QF-2MXD"),
                    ],
                    "state": [
                        make_state(
                            "m.room.member", {"displayname": "Kim"}, KIM
                        ),
                    ],
                },
            ),
        }
        adapter = connect(homeserver)

        claims = adapter.read_claims(adapter.mark_newest_message(room))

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
            (KIM, "Kim", AccountKind.PERSON, "K7QF-2MXD", True),
            (KIM, "Kim", AccountKind.PERSON, "K7QF-2MXD", True),
            (KIM, "Kim", AccountKind.PERSON, "K7QF-2MXD", True),
            (KIM, "Kim", AccountKind.PERSON, "K7QF-2MXD", False),
            (KIM, "Kim", AccountKind.PERSON, "K7QF-2MXD", False),
            (OTHER_BOT, OTHER_BOT, AccountKind.BOT, "hi", False),
        ]
        reads = [
            query for key, query in homeserver.requests if key.endswith("=f")
        ]
        assert reads[0]["from"] == ["t1"]

    def test_mark_newest_message_skips_encrypted_room(self, homeserver):
        """An encrypted room gives no mark, and its messages are not read.

        neurokit holds no room keys, so it would wait ten minutes for a
        code it can never read, while the person posts it in vain.
        """
        room = "!secret:example.org"
        homeserver.answers[
            f"GET {API}/rooms/{room}/state/m.room.encryption"
        ] = (200, {"algorithm": "m.megolm.v1.aes-sha2"})

        mark = connect(homeserver).mark_newest_message(room)

        assert mark is None
        assert not any("messages" in key for key, _ in homeserver.requests)

    def test_list_places_names_and_sorts_rooms(self, homeserver):
        """list_places shows joined and invited rooms by name, sorted.

        The operator picks rooms by these names in auth place, so a
        renamed room must show its new name, an alias must not get a
        second #, and a room with no name must still show its ID.
        """
        homeserver.answers[f"GET {API}/sync"] = (200, make_sync())

        places = connect(homeserver).list_places()

        assert [(place.id, place.name) for place in places] == [
            ("!c:example.org", "!c:example.org"),
            ("!b:example.org", "grants"),
            ("!d:example.org", "lobby"),
            ("!a:example.org", "ops:example.org"),
        ]

    def test_join_place_joins_only_invited_rooms(self, homeserver):
        """join_place joins a listed invite and leaves joined rooms alone.

        Hermes joins a room only on an invite from an allowed person, and
        a new bot has none, so without the join the bot would never be in
        the room the operator picked.
        """
        homeserver.answers |= {
            f"GET {API}/sync": (200, make_sync()),
            f"POST {API}/rooms/!b:example.org/join": (
                200,
                {"room_id": "!b:example.org"},
            ),
        }
        adapter = connect(homeserver)

        adapter.list_places()
        adapter.join_place("!b:example.org")
        adapter.join_place("!a:example.org")

        joins = [key for key, _ in homeserver.requests if "join" in key]
        assert joins == [f"POST {API}/rooms/!b:example.org/join"]

    def test_get_bot_refuses_other_accounts_token(self, homeserver):
        """A token of another account raises ChatAppNoAnswer naming both.

        auth would register people for one account while Hermes signs
        in as another, so the bot would answer as a stranger.
        """
        homeserver.answers[f"GET {API}/account/whoami"] = (
            200,
            {"user_id": "@other:example.org"},
        )

        with pytest.raises(ChatAppNoAnswer) as caught:
            connect(homeserver).get_bot()

        assert "@other:example.org" in str(caught.value)
        assert BOT in str(caught.value)

    @pytest.mark.parametrize(
        "answer, says, wait",
        [
            pytest.param(
                (401, UNKNOWN_TOKEN),
                "401: Invalid access token passed.",
                None,
                id="refusal",
            ),
            pytest.param((502, {}), "502", None, id="gateway-error"),
            pytest.param((429, RATE_LIMITED), "429", 1.5, id="rate-limit"),
            pytest.param(
                None, "no answer from the homeserver", None, id="no-answer"
            ),
            pytest.param(
                (200, {"device_id": "ABC"}),
                "unexpected shape",
                None,
                id="unexpected-shape",
            ),
        ],
    )
    def test_get_bot_raises_no_answer(self, answer, says, wait, homeserver):
        """Each failed answer raises ChatAppNoAnswer with its reason.

        The commands turn it into the chat-app-answers refusal, so the
        operator needs the homeserver's reason and wait, and never the
        token. An answer missing a field must not end in a traceback.
        """
        homeserver.answers[f"GET {API}/account/whoami"] = answer

        with pytest.raises(ChatAppNoAnswer) as caught:
            connect(homeserver).get_bot()

        assert says in str(caught.value)
        assert caught.value.wait_seconds == wait
        assert TOKEN not in str(caught.value)

    def test_get_bot_error_hides_bad_token(self, homeserver):
        """A token with a line break raises ChatAppNoAnswer without it.

        http.client refuses such a header with an error that repeats it,
        so the token would reach the operator's screen and logs.
        """
        adapter = connect(homeserver, token="secret\nvalue")

        with pytest.raises(ChatAppNoAnswer) as caught:
            adapter.get_bot()

        assert "secret" not in str(caught.value)

    def test_get_bot_refusal_hides_schemeless_homeserver(self):
        """A homeserver with no http or https raises ChatAppNoAnswer.

        The matrix table is often written by hand. Without this, auth and
        invite end in a traceback that prints the URL, which may hold a
        pasted token.
        """
        adapter = MatrixAdapter(TOKEN, "matrix.example.org", bot_id=BOT)

        with pytest.raises(ChatAppNoAnswer) as caught:
            adapter.get_bot()

        assert "matrix.example.org" not in str(caught.value)

    @pytest.mark.parametrize(
        "encryption, sends",
        [
            pytest.param(None, False, id="message-needs-higher-level"),
            pytest.param(
                {"algorithm": "m.megolm.v1.aes-sha2"},
                True,
                id="encrypted-room-uses-encrypted-type",
            ),
        ],
    )
    def test_can_send_reads_sent_event_level(
        self, encryption, sends, homeserver
    ):
        """The bot may send when its level reaches its event type's level.

        In an encrypted room the bot sends m.room.encrypted events, so
        reading the m.room.message level there would report a wrong
        problem to the admin in invite check.
        """
        room = "!a:example.org"
        levels = {
            "users": {BOT: 10},
            "events": {"m.room.message": 50, "m.room.encrypted": 0},
        }
        state = f"GET {API}/rooms/{room}/state"
        homeserver.answers[f"{state}/m.room.power_levels"] = (200, levels)
        if encryption is not None:
            homeserver.answers[f"{state}/m.room.encryption"] = (
                200,
                encryption,
            )

        assert connect(homeserver).can_send(room) is sends
