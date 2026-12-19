"""Reports Discord facts through Discord's web API, with no access decisions.

For invite check, it also says which rights the bot needs in a channel.
json_api.py makes the requests. The adapter never sleeps. It raises
ChatAppNoAnswer with the wait Discord asked for instead.
"""

import importlib.metadata
import re
from datetime import UTC, datetime
from enum import IntEnum
from typing import Any

from neurokit.access.adapter import (
    Account,
    AccountKind,
    Bot,
    Claim,
    Mark,
    Place,
)
from neurokit.access.json_api import JsonApi

_API_URL = "https://discord.com/api/v10"
# No permissions, so Discord makes no bot role in the server.
_INVITE_URL = (
    "https://discord.com/oauth2/authorize?client_id={}&scope=bot&permissions=0"
)
# The rights the bot must hold in each picked channel.
_NEEDED_RIGHTS = {
    "View Channel": 1 << 10,
    "Send Messages": 1 << 11,
    "Embed Links": 1 << 14,
    "Attach Files": 1 << 15,
    "Read Message History": 1 << 16,
}
# Message type 0 is a plain message, not a reply or a system message.
_PLAIN_MESSAGE = 0
# Channel types 0 and 5 are text and announcement channels.
_TEXT_CHANNELS = {0, 5}
# A Discord ID holds its creation time in milliseconds since 2015.
_DISCORD_EPOCH_MS = 1_420_070_400_000
# A role with Administrator holds every right in every channel.
_ADMINISTRATOR = 1 << 3
# ~0 is -1 in Python, which has every bit set, so rights & bit is never 0.
_EVERY_RIGHT = ~0


class _OverwriteType(IntEnum):
    """Whose rights a channel's permission overwrite sets, by Discord number.

    ROLE overwrites set a role's rights, and MEMBER overwrites set one
    member's, such as the bot's.
    """

    ROLE = 0
    MEMBER = 1


class DiscordAdapter:
    """Reports Discord facts and keeps the bot token out of every error."""

    chat_app = "discord"

    def __init__(self, token: str, api_url: str = _API_URL) -> None:
        """Keeps the bot token for each request's Authorization header.

        Spaces and line breaks around the token, as a token file may
        end, are dropped.

        Args:
            token: The Discord bot token.
            api_url: Discord's API root; tests pass a local fake server.
        """
        self._api = JsonApi(
            api_url,
            token,
            auth_scheme="Bot",
            label="Discord",
            read_error_body=_read_error_body,
            headers={"User-Agent": _build_user_agent()},
        )
        self._bot: Bot | None = None

    def get_bot(self) -> Bot:
        """Returns the bot that owns the token.

        Returns:
            The bot's Discord ID and username.
        """
        user = self._api.send("GET", "/users/@me")
        with self._api.expect_shape():
            self._bot = Bot(
                chat_app="discord", id=user["id"], name=user["username"]
            )
        return self._bot

    def list_places(self) -> list[Place]:
        """Lists the text channels of each server the bot is in.

        Discord leaves out channels the bot may not view.

        Returns:
            The channels, server by server, each with its server as parent.
        """
        places = []
        with self._api.expect_shape():
            for guild in self._api.send("GET", "/users/@me/guilds"):
                server = (guild["id"], guild["name"])
                for channel in self._api.send(
                    "GET", f"/guilds/{guild['id']}/channels"
                ):
                    if channel["type"] in _TEXT_CHANNELS:
                        places.append(
                            Place(channel["id"], channel["name"], *server)
                        )
        return places

    def join_place(self, place_id: str) -> None:
        """Does nothing, as the bot is already in each place list_places lists.

        Args:
            place_id: The channel's ID.
        """

    def mark_newest_message(self, place_id: str) -> Mark:
        """Reads where a channel's messages end, before the code is shown.

        Args:
            place_id: The channel's ID.

        Returns:
            A mark after the newest message, or after the channel's own
            ID when it has none, since each message ID is newer.
        """
        newest = self._api.send(
            "GET", f"/channels/{place_id}/messages?limit=1"
        )
        with self._api.expect_shape():
            after = newest[0]["id"] if newest else place_id
        return Mark(place_id=place_id, after=after)

    def read_claims(self, mark: Mark) -> list[Claim]:
        """Returns the messages after the mark that mention the bot.

        One read returns at most the 100 messages after the mark.

        Args:
            mark: The mark taken before the code was shown.

        Returns:
            The messages, oldest first.
        """
        bot_id = self._load_bot_once().id
        mention = re.compile(rf"<@!?{bot_id}>")
        messages = self._api.send(
            "GET",
            f"/channels/{mark.place_id}/messages?after={mark.after}&limit=100",
        )
        with self._api.expect_shape():
            return [
                _to_claim(message, mark.place_id, mention)
                for message in sorted(messages, key=lambda m: int(m["id"]))
                if any(user["id"] == bot_id for user in message["mentions"])
            ]

    def describe_invite(self) -> str:
        """Returns the bot's invite link, which asks for no permissions.

        Returns:
            The link, with the bot's application ID as its client_id.
        """
        return _INVITE_URL.format(self.get_app_id())

    def read_place_access(self, places: list[Place]) -> list[list[str]]:
        """Reads what keeps the bot from answering in each channel.

        A channel's server must have the bot and no bot role, and the bot
        must hold every right in _NEEDED_RIGHTS in the channel, whether
        from the server's roles or the channel's overwrites.

        Args:
            places: The registered channels, each with its server as
                parent.

        Returns:
            One list of problem lines per channel, in the same order.
        """
        servers = self.list_servers()
        return [self._read_channel_access(place, servers) for place in places]

    def get_app_id(self) -> str:
        """Returns the ID of the Discord application that owns the bot.

        An invite link names the bot by this ID.

        Returns:
            The application's ID.
        """
        application = self._api.send("GET", "/oauth2/applications/@me")
        with self._api.expect_shape():
            return application["id"]

    def list_servers(self) -> dict[str, str]:
        """Maps each server the bot is in to its name.

        Returns:
            Each server's name by its ID, such as ``{"555": "home"}``.
        """
        guilds = self._api.send("GET", "/users/@me/guilds")
        with self._api.expect_shape():
            return {guild["id"]: guild["name"] for guild in guilds}

    def has_bot_role(self, server_id: str) -> bool:
        """Tells whether the server has the role Discord made for the bot.

        Discord makes that role when an invite asks for permissions; the
        role's tags name the bot.

        Args:
            server_id: The server's ID.

        Returns:
            True when such a role exists, otherwise False.
        """
        bot_id = self._load_bot_once().id
        roles = self._api.send("GET", f"/guilds/{server_id}/roles")
        with self._api.expect_shape():
            return any(
                (role.get("tags") or {}).get("bot_id") == bot_id
                for role in roles
            )

    def read_bot_channel_rights(self, place_id: str) -> int:
        """Returns the rights the bot holds in a channel, as Discord adds them.

        The server's @everyone role and the bot's roles give the starting
        rights. The channel's overwrites for @everyone, for those roles and
        for the bot then take rights away and add them, in that order.

        Args:
            place_id: The channel's ID.

        Returns:
            The rights as Discord's permission bits; every bit is set when
            one of the bot's roles has Administrator.
        """
        bot_id = self._load_bot_once().id
        channel = self._api.send("GET", f"/channels/{place_id}")
        with self._api.expect_shape():
            server_id = channel["guild_id"]
        roles = self._api.send("GET", f"/guilds/{server_id}/roles")
        member = self._api.send("GET", f"/guilds/{server_id}/members/{bot_id}")
        with self._api.expect_shape():
            return _compute_channel_rights(
                # The @everyone role's ID is the server's ID.
                everyone_id=server_id,
                bot_id=bot_id,
                bot_role_ids=member["roles"],
                role_rights={
                    role["id"]: int(role["permissions"]) for role in roles
                },
                overwrites=channel["permission_overwrites"],
            )

    def _read_channel_access(
        self, place: Place, servers: dict[str, str]
    ) -> list[str]:
        """Reads what keeps the bot from answering in one channel.

        Args:
            place: The registered channel.
            servers: The bot's servers' names, by server ID.

        Returns:
            The lines naming what the channel lacks, or an empty list.
        """
        if place.parent_id not in servers:
            return ["the bot is not in its server"]
        problems = []
        if self.has_bot_role(place.parent_id):
            problems.append(f"{servers[place.parent_id]} has a bot role")
        allowed = self.read_bot_channel_rights(place.id)
        missing = [
            name for name, bit in _NEEDED_RIGHTS.items() if not allowed & bit
        ]
        if missing:
            problems.append(f"the bot lacks {', '.join(missing)}")
        return problems

    def _load_bot_once(self) -> Bot:
        """Returns the bot, asking Discord only on the first call.

        Returns:
            The bot that owns the token.
        """
        return self._bot or self.get_bot()


def _build_user_agent() -> str:
    """Returns the User-Agent Discord asks each bot to send.

    Discord's form is ``DiscordBot (<url>, <version>)``. The package name
    stands in for the URL, so the code holds no repository address.

    Returns:
        The header value, such as ``DiscordBot (neurokit, 1.5.0)``.
    """
    try:
        version = importlib.metadata.version("neurokit")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    return f"DiscordBot (neurokit, {version})"


def _compute_channel_rights(
    everyone_id: str,
    bot_id: str,
    bot_role_ids: list[str],
    role_rights: dict[str, int],
    overwrites: list[dict[str, Any]],
) -> int:
    """Returns the bot's rights in one channel, in Discord's order.

    Args:
        everyone_id: The ID of the server's @everyone role.
        bot_id: The bot's Discord ID.
        bot_role_ids: The IDs of the bot's own roles in the server.
        role_rights: Each server role's permission bits, by role ID.
        overwrites: The channel's permission overwrites, as Discord
            sends them.

    Returns:
        Discord's permission bits, or every bit when a role the bot
        holds has Administrator.
    """
    rights = 0
    for role_id in [everyone_id, *bot_role_ids]:
        rights |= role_rights.get(role_id, 0)
    if rights & _ADMINISTRATOR:
        return _EVERY_RIGHT
    by_target = {
        (_OverwriteType(item["type"]), item["id"]): item for item in overwrites
    }
    steps = [
        [(_OverwriteType.ROLE, everyone_id)],
        [(_OverwriteType.ROLE, role_id) for role_id in bot_role_ids],
        [(_OverwriteType.MEMBER, bot_id)],
    ]
    for step in steps:
        found = [by_target[key] for key in step if key in by_target]
        rights = _apply_overwrites(rights, found)
    return rights


def _apply_overwrites(rights: int, overwrites: list[dict[str, Any]]) -> int:
    """Returns rights after one step of a channel's overwrites.

    Discord takes away every deny of the step before it adds any allow,
    so one role's allow wins over another role's deny.

    Args:
        rights: Discord's permission bits before this step.
        overwrites: The step's overwrites, each with ``allow`` and
            ``deny`` bits.

    Returns:
        The permission bits after the step.
    """
    for overwrite in overwrites:
        rights &= ~int(overwrite["deny"])
    for overwrite in overwrites:
        rights |= int(overwrite["allow"])
    return rights


def _read_error_body(body: dict[str, Any]) -> tuple[str | None, float | None]:
    """Returns Discord's reason for an error answer, and any asked wait.

    Discord's error body holds a message, such as Missing Access. A rate
    limit's body also holds retry_after in seconds; any other value counts
    as no wait.

    Args:
        body: The error answer's JSON object.

    Returns:
        The message, and the wait in seconds; either may be None.
    """
    reason = body.get("message")
    wait = body.get("retry_after")
    # type() rather than isinstance(), since True is an int in Python.
    if type(wait) not in (int, float):
        return reason, None
    return reason, float(wait)


def _to_claim(
    message: dict[str, Any], place_id: str, mention: re.Pattern[str]
) -> Claim:
    """Returns one Discord message as a claim.

    A webhook's message has a webhook_id and a bot account has bot set,
    so both count as bots.

    Args:
        message: A message object from Discord.
        place_id: The channel the message was read from.
        mention: Matches the bot's mention in the message text.

    Returns:
        The claim.
    """
    author = message["author"]
    milliseconds = (int(author["id"]) >> 22) + _DISCORD_EPOCH_MS
    is_bot = message.get("webhook_id") is not None or author.get("bot", False)
    account = Account(
        id=author["id"],
        shown_name=author["username"],
        kind=AccountKind.BOT if is_bot else AccountKind.PERSON,
        created=datetime.fromtimestamp(milliseconds / 1000, UTC),
    )
    return Claim(
        account=account,
        place_id=place_id,
        text=mention.sub("", message["content"]).strip(),
        ordinary=message["type"] == _PLAIN_MESSAGE
        and message.get("edited_timestamp") is None,
    )
