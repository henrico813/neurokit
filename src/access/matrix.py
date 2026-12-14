"""Reports Matrix facts through the client-server API, with no decisions.

Python's standard library makes the requests. The adapter never sleeps.
It raises ChatAppNoAnswer with the wait the homeserver asked for instead.
neurokit holds no encryption keys, so it reads no message in an
encrypted room; mark_newest_message returns None for one.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPException
from typing import Any

from neurokit.access.adapter import (
    Account,
    AccountKind,
    Bot,
    ChatAppNoAnswer,
    Claim,
    Mark,
    Place,
)

_API_PATH = "/_matrix/client/v3"
_SCHEMES = ("http", "https")
# A token is printable ASCII with no space. http.client's error for any
# other header value repeats the header, token and all.
_TOKEN = re.compile(r"[!-~]+")
_ROOM_NAME = "m.room.name"
_ROOM_ALIAS = "m.room.canonical_alias"
# Only the room names, so a sync of a busy account stays small.
_SYNC_FILTER = {
    "presence": {"types": []},
    "account_data": {"types": []},
    "room": {
        "state": {"types": [_ROOM_NAME, _ROOM_ALIAS]},
        "timeline": {"types": [_ROOM_NAME, _ROOM_ALIAS], "limit": 1},
        "account_data": {"types": []},
        "ephemeral": {"types": []},
    },
}
# Lazy-loaded members give each sender's shown name in the same answer.
_MESSAGES_FILTER = {"types": ["m.room.message"], "lazy_load_members": True}


class MatrixAdapter:
    """Reports Matrix facts and keeps the access token out of every error."""

    chat_app = "matrix"

    def __init__(self, token: str, homeserver: str, bot_id: str) -> None:
        """Keeps the access token, the homeserver and the bot's Matrix ID.

        Spaces and line breaks around the token, as a token file may
        end, are dropped.

        Args:
            token: The bot account's access token.
            homeserver: The homeserver's URL, such as
                https://matrix.example.org; tests pass a local fake server.
            bot_id: The bot's Matrix ID from install.toml, such as
                @notes:example.org.
        """
        self._token = token.strip()
        self._api_url = homeserver.rstrip("/") + _API_PATH
        self._bot_id = bot_id
        self._bot: Bot | None = None
        self._invited: set[str] = set()

    def get_bot(self) -> Bot:
        """Returns the bot that owns the token.

        Returns:
            The bot's Matrix ID and display name, or its ID again when it
            has no display name.

        Raises:
            ChatAppNoAnswer: When the token belongs to another account
                than install.toml's bot_id.
        """
        whoami = self._send("GET", "/account/whoami")
        with _expect_shape():
            user_id = whoami["user_id"]
        if user_id != self._bot_id:
            raise ChatAppNoAnswer(
                f"the token belongs to {user_id}, not to bot_id "
                f"{self._bot_id} in install.toml"
            )
        profile = self._send(
            "GET", f"/profile/{_quote(user_id)}", none_when_missing=True
        )
        with _expect_shape():
            name = (profile or {}).get("displayname") or user_id
        self._bot = Bot(chat_app="matrix", id=user_id, name=name)
        return self._bot

    def list_places(self) -> list[Place]:
        """Lists the rooms the bot is in or is invited to, by name.

        neurokit uses the gateway's token, so both share one device. This
        sync sends no since token, so the homeserver keeps that device's
        room keys for the gateway.

        Returns:
            The rooms, sorted by name. A room with no name or alias shows
            its room ID.
        """
        query = urllib.parse.urlencode(
            {"timeout": "0", "filter": json.dumps(_SYNC_FILTER)}
        )
        answer = self._send("GET", f"/sync?{query}")
        with _expect_shape():
            rooms = answer.get("rooms", {})
            events = {
                room_id: [
                    *room.get("state", {}).get("events", []),
                    *room.get("timeline", {}).get("events", []),
                ]
                for room_id, room in rooms.get("join", {}).items()
            }
            invited = {
                room_id: room.get("invite_state", {}).get("events", [])
                for room_id, room in rooms.get("invite", {}).items()
            }
            self._invited = set(invited)
            places = [
                Place(room_id, _name_room(room_id, room_events), None, None)
                for room_id, room_events in {**events, **invited}.items()
            ]
        return sorted(places, key=lambda place: place.name)

    def join_place(self, place_id: str) -> None:
        """Joins a room that the last list_places found as an invite.

        Hermes joins only on an invite from an allowed person, and a new
        bot has none, so auth place joins the rooms the operator picks.

        Args:
            place_id: The room's ID.
        """
        if place_id in self._invited:
            self._send("POST", f"/rooms/{_quote(place_id)}/join", {})

    def mark_newest_message(self, place_id: str) -> Mark | None:
        """Reads where a room's messages end, before the code is shown.

        Args:
            place_id: The room's ID.

        Returns:
            A mark at the end of the room's messages, or None for an
            encrypted room, whose messages neurokit cannot read.
        """
        if self._is_encrypted(place_id):
            return None
        answer = self._send(
            "GET", f"/rooms/{_quote(place_id)}/messages?dir=b&limit=1"
        )
        with _expect_shape():
            return Mark(place_id=place_id, after=answer["start"])

    def read_claims(self, mark: Mark) -> list[Claim]:
        """Returns the messages after the mark that mention the bot.

        A message mentions the bot when it names the bot in m.mentions, or
        its text holds the bot's Matrix ID or ``@`` and its display name.
        One read returns at most the 100 messages after the mark.

        Args:
            mark: The mark taken before the code was shown.

        Returns:
            The messages, oldest first.
        """
        bot = self._bot or self.get_bot()
        query = urllib.parse.urlencode(
            {
                "dir": "f",
                "from": mark.after,
                "limit": "100",
                "filter": json.dumps(_MESSAGES_FILTER),
            }
        )
        answer = self._send(
            "GET", f"/rooms/{_quote(mark.place_id)}/messages?{query}"
        )
        with _expect_shape():
            names = {
                event["state_key"]: event["content"].get("displayname")
                for event in answer.get("state", [])
                if event["type"] == "m.room.member"
            }
            return [
                _to_claim(event, mark.place_id, bot, names)
                for event in answer["chunk"]
                if event["sender"] != bot.id
                and _is_mention(event["content"], bot)
            ]

    def list_joined_rooms(self) -> set[str]:
        """Returns the IDs of the rooms the bot is in.

        Returns:
            The room IDs.
        """
        answer = self._send("GET", "/joined_rooms")
        with _expect_shape():
            return set(answer["joined_rooms"])

    def can_send(self, place_id: str) -> bool:
        """Tells whether the bot's power level lets it post in a room.

        A room with no power levels lets every member post. In an encrypted
        room, the bot posts m.room.encrypted events.

        Args:
            place_id: The room's ID.

        Returns:
            True when the bot's level is at least the one its messages
            need, otherwise False.
        """
        levels = self._send(
            "GET",
            f"/rooms/{_quote(place_id)}/state/m.room.power_levels",
            none_when_missing=True,
        )
        event_type = (
            "m.room.encrypted"
            if self._is_encrypted(place_id)
            else "m.room.message"
        )
        with _expect_shape():
            levels = levels or {}
            bot_level = levels.get("users", {}).get(
                self._bot_id, levels.get("users_default", 0)
            )
            needed = levels.get("events", {}).get(
                event_type, levels.get("events_default", 0)
            )
            return int(bot_level) >= int(needed)

    def _is_encrypted(self, place_id: str) -> bool:
        """Tells whether a room has turned on encryption.

        Args:
            place_id: The room's ID.

        Returns:
            True when the room has an m.room.encryption state event.
        """
        found = self._send(
            "GET",
            f"/rooms/{_quote(place_id)}/state/m.room.encryption",
            none_when_missing=True,
        )
        return found is not None

    def _send(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        none_when_missing: bool = False,
    ) -> Any:
        """Sends one request and returns the homeserver's JSON answer.

        Args:
            method: The HTTP method, such as GET.
            path: The path under the client API root, with its query.
            body: The JSON body to send, or None for none.
            none_when_missing: True to return None for a 404 answer, as
                for a state event the room does not have.

        Returns:
            The decoded JSON, or None for a 404 when none_when_missing.

        Raises:
            ChatAppNoAnswer: When the homeserver refuses, fails, asks to
                wait or gives no answer, or when the token or the
                homeserver's URL cannot be used.
        """
        if not _TOKEN.fullmatch(self._token):
            raise ChatAppNoAnswer(
                "the access token is empty or holds a space, a line break "
                "or a character outside ASCII"
            )
        # urllib's error for another scheme repeats the URL, which may
        # hold a pasted token.
        if urllib.parse.urlsplit(self._api_url).scheme not in _SCHEMES:
            raise ChatAppNoAnswer(
                "install.toml's homeserver is not an http or https URL"
            )
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            self._api_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if error.code == 404 and none_when_missing:
                return None
            message, wait = _read_error(error)
            raise ChatAppNoAnswer(message, wait) from error
        except (OSError, HTTPException, ValueError) as error:
            raise ChatAppNoAnswer(
                f"no answer from the homeserver: {error}"
            ) from error


def _quote(value: str) -> str:
    """Returns a room or user ID quoted for one part of a URL path.

    Args:
        value: The ID, such as !abc:example.org.

    Returns:
        The ID with every reserved character quoted, ``/`` included.
    """
    return urllib.parse.quote(value, safe="")


@contextmanager
def _expect_shape() -> Iterator[None]:
    """Raises ChatAppNoAnswer when a Matrix answer lacks a field or type.

    Yields:
        Nothing; the block reads fields from the homeserver's answer.

    Raises:
        ChatAppNoAnswer: When the block raises KeyError, TypeError,
            ValueError or AttributeError.
    """
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ChatAppNoAnswer(
            f"the homeserver answered in an unexpected shape: {error!r}"
        ) from error


def _read_error(error: urllib.error.HTTPError) -> tuple[str, float | None]:
    """Returns the homeserver's reason for an error answer, and any wait.

    A Matrix error body holds an error text, such as Invalid access token
    passed. A rate limit's body may also hold retry_after_ms.

    Args:
        error: The homeserver's answer with an error status.

    Returns:
        The message for ChatAppNoAnswer, and the wait in seconds or None.
    """
    try:
        body = json.load(error)
    except (OSError, ValueError):
        body = None
    if not isinstance(body, dict):
        body = {}
    reason = body.get("error", error.reason)
    message = f"the homeserver answered {error.code}: {reason}"
    wait_ms = body.get("retry_after_ms") if error.code == 429 else None
    # type() rather than isinstance(), since True is an int in Python.
    if type(wait_ms) is not int:
        return message, None
    return message, wait_ms / 1000


def _name_room(room_id: str, events: list[dict[str, Any]]) -> str:
    """Returns a room's name, else its alias without the #, else its ID.

    The place list shows each name after a #, as for a Discord channel.

    Args:
        room_id: The room's ID.
        events: The room's name and alias events, oldest first.

    Returns:
        The name to show for the room.
    """
    content = {
        event["type"]: event["content"]
        for event in events
        if event.get("state_key") == ""
    }
    name = content.get(_ROOM_NAME, {}).get("name")
    alias = content.get(_ROOM_ALIAS, {}).get("alias")
    if name:
        return name
    if alias:
        return alias.removeprefix("#")
    return room_id


def _is_mention(content: dict[str, Any], bot: Bot) -> bool:
    """Tells whether a message's content mentions the bot.

    Args:
        content: The event's content.
        bot: The bot, with its Matrix ID and display name.

    Returns:
        True when m.mentions names the bot, or the text holds its ID or
        ``@`` and its display name.
    """
    body = content.get("body", "")
    mentioned = content.get("m.mentions", {}).get("user_ids", [])
    return bot.id in mentioned or bot.id in body or f"@{bot.name}" in body


def _to_claim(
    event: dict[str, Any],
    place_id: str,
    bot: Bot,
    names: dict[str, str | None],
) -> Claim:
    """Returns one Matrix message event as a claim.

    Matrix bots send m.notice messages, which Hermes ignores too, so such
    a sender counts as a bot. An edit, a reply or a thread message has
    m.relates_to, and an edited message lists its edit under unsigned.

    Args:
        event: A message event from the homeserver.
        place_id: The room the event was read from.
        bot: The bot the message mentions.
        names: Each sender's display name in the room, by Matrix ID.

    Returns:
        The claim. Its text leaves out the bot's mention, and its account
        has no creation time, which Matrix does not report.
    """
    content = event["content"]
    sender = event["sender"]
    msgtype = content.get("msgtype")
    edits = event.get("unsigned", {}).get("m.relations", {})
    account = Account(
        id=sender,
        shown_name=names.get(sender) or sender,
        kind=AccountKind.BOT if msgtype == "m.notice" else AccountKind.PERSON,
        created=None,
    )
    return Claim(
        account=account,
        place_id=place_id,
        text=_remove_mention(content["body"], bot),
        ordinary=msgtype == "m.text"
        and "m.relates_to" not in content
        and "m.replace" not in edits,
    )


def _remove_mention(body: str, bot: Bot) -> str:
    """Returns a message's text without the bot's mention.

    Element writes a mention at the start as the display name and a colon,
    such as ``notes: K7QF-2MXD``.

    Args:
        body: The message's plain text.
        bot: The bot, with its Matrix ID and display name.

    Returns:
        The text without the bot's ID, ``@`` and its display name, or a
        leading display name, and without a leading colon or comma.
    """
    text = body.replace(bot.id, "").replace(f"@{bot.name}", "").strip()
    text = text.removeprefix(bot.name)
    return text.strip().lstrip(":,").strip()
