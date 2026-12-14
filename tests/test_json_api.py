"""Tests for the request sender that the Discord and Matrix adapters share.

Each adapter's own tests cover how it reads its chat app's error bodies.
"""

import pytest
from fake_json_server import serve_json

from neurokit.access.adapter import ChatAppNoAnswer
from neurokit.access.json_api import JsonApi

TOKEN = "fake-token"
# Nothing listens here; the tests that use it fail before a request.
UNUSED_URL = "http://127.0.0.1:9"


def make_api(base_url, token=TOKEN):
    """Returns a JsonApi for Discord whose error bodies hold no reason."""
    return JsonApi(
        base_url,
        token,
        auth_scheme="Bot",
        label="Discord",
        read_error_body=lambda body: (None, None),
    )


@pytest.fixture
def server():
    """A running fake chat app server that expects TOKEN."""
    with serve_json(f"Bot {TOKEN}") as server:
        yield server


class TestJsonApi:
    """The refusals both adapters give when a request fails."""

    def test_send_names_app_when_connection_drops(self, server):
        """A dropped connection raises ChatAppNoAnswer that names the app.

        auth and invite print it as the chat-app-answers refusal, so the
        operator learns which chat app did not answer.
        """
        server.answers["GET /users/@me"] = None
        api = make_api(f"http://127.0.0.1:{server.server_port}")

        with pytest.raises(ChatAppNoAnswer) as caught:
            api.send("GET", "/users/@me")

        assert "no answer from Discord" in str(caught.value)

    def test_send_falls_back_to_http_reason(self, server):
        """An error answer that is not JSON still names the app and status.

        A proxy in front of a chat app may answer with an HTML error page.
        Without the HTTP reason, the operator would see no cause at all.
        """
        server.answers["GET /users/@me"] = (
            502,
            b"<html>502 Bad Gateway</html>",
        )
        api = make_api(f"http://127.0.0.1:{server.server_port}")

        with pytest.raises(ChatAppNoAnswer) as caught:
            api.send("GET", "/users/@me")

        assert str(caught.value) == "Discord answered 502: Bad Gateway"

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param({"name": "home"}, id="missing-field"),
            pytest.param({"roles": ["777"]}, id="item-not-object"),
        ],
    )
    def test_expect_shape_refuses_broken_answer(self, answer):
        """Reading a broken answer raises ChatAppNoAnswer naming the app.

        Without it, auth and invite end in a traceback instead of the
        chat-app-answers refusal. Discord reads each role's tags with
        ``.get``, which raises AttributeError for a role that is not a
        JSON object.
        """
        api = make_api(UNUSED_URL)

        with pytest.raises(ChatAppNoAnswer) as caught:
            with api.expect_shape():
                [role.get("tags") for role in answer["roles"]]

        assert "Discord answered in an unexpected shape" in str(caught.value)

    def test_send_hides_token_with_line_break(self):
        """A token with a line break raises ChatAppNoAnswer without it.

        http.client refuses such a header with an error that repeats it,
        so the token would reach the operator's screen and logs.
        """
        api = make_api(UNUSED_URL, token="secret\nvalue")

        with pytest.raises(ChatAppNoAnswer) as caught:
            api.send("GET", "/users/@me")

        assert "secret" not in str(caught.value)

    def test_send_hides_url_without_http_scheme(self):
        """A URL with no http or https raises ChatAppNoAnswer without it.

        A Matrix homeserver's URL is often written by hand. urllib's error
        for another scheme repeats the URL, which may hold a pasted token.
        """
        api = make_api("matrix.example.org/_matrix/client/v3")

        with pytest.raises(ChatAppNoAnswer) as caught:
            api.send("GET", "/account/whoami")

        assert "matrix.example.org" not in str(caught.value)
