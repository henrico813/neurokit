"""The Adapter interface a chat app implements, and the facts it reports.

An adapter, such as ``discord.py`` or ``matrix.py``, reports what the
chat app says, and for invite check what keeps the bot from a place.
``register.py`` and ``rules.py`` make every access decision.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol


class AccountKind(Enum):
    """Whether an account belongs to a person, a bot or an unknown sender."""

    PERSON = "person"
    BOT = "bot"  # Includes a webhook.
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Bot:
    """The bot identity reported by a chat app."""

    chat_app: str
    id: str
    name: str


@dataclass(frozen=True)
class Account:
    """A chat account; ``created`` is None when the chat app does not say."""

    id: str
    shown_name: str
    kind: AccountKind
    created: datetime | None


@dataclass(frozen=True)
class Place:
    """A place where the bot may answer, such as a channel in a server.

    A Discord channel's parent is its server. A Matrix room has no
    parent, so ``parent_id`` and ``parent_name`` are None.
    """

    id: str
    name: str
    parent_id: str | None
    parent_name: str | None


@dataclass(frozen=True)
class Mark:
    """A position in one place's message order, never a host clock time."""

    place_id: str
    after: str


@dataclass(frozen=True)
class Claim:
    """A message that mentions the bot, as the chat app reports it.

    ``text`` leaves out the bot's mention. ``ordinary`` is False for an
    edited message, a reply or a system message. Matrix also counts a
    message in a thread, or one that is not text, as not ordinary.
    ``rules.py`` refuses a claim whose ``ordinary`` is not True.
    """

    account: Account
    place_id: str
    text: str
    ordinary: bool | None


@dataclass(frozen=True)
class PlaceAccess:
    """What keeps the bot from answering in one place, for invite check.

    An empty one means the bot can answer there. ``missing_from`` is
    what the bot is not in, such as ``its server`` for a Discord channel
    or ``the room`` for a Matrix room; the other fields stay empty then.
    ``missing_rights`` names each right the bot lacks, and
    ``other_problems`` holds the rest as whole lines, such as ``home has
    a bot role``.
    """

    missing_from: str | None = None
    missing_rights: tuple[str, ...] = ()
    other_problems: tuple[str, ...] = ()


class ChatAppNoAnswer(Exception):
    """The chat app gave no usable answer, such as a refusal or a rate limit.

    An adapter raises it instead of sleeping, so the caller decides
    whether to wait.
    """

    def __init__(self, message: str, wait_seconds: float | None = None):
        """Keeps the message and the wait the chat app asked for.

        Args:
            message: What went wrong, never holding the bot token.
            wait_seconds: The asked wait in seconds, or None.
        """
        super().__init__(message)
        self.wait_seconds = wait_seconds


class Adapter(Protocol):
    """Asks one chat app for facts; each method may raise ChatAppNoAnswer."""

    chat_app: str

    def get_bot(self) -> Bot:
        """Returns the bot that owns the token.

        Returns:
            The bot.
        """
        ...

    def list_places(self) -> list[Place]:
        """Returns the places the bot can see or is invited to.

        Returns:
            The places.
        """
        ...

    def join_place(self, place_id: str) -> None:
        """Joins a place from list_places that the bot is only invited to.

        Args:
            place_id: The place to join. A place the bot is in already
                stays as it is.
        """
        ...

    def mark_newest_message(self, place_id: str) -> Mark | None:
        """Reads where the place's messages end, before the code is shown.

        Args:
            place_id: The place to mark.

        Returns:
            The mark, or None when neurokit cannot read the place's
            messages, such as in an encrypted Matrix room.
        """
        ...

    def read_claims(self, mark: Mark) -> list[Claim]:
        """Returns the messages after the mark that mention the bot.

        Args:
            mark: The mark taken before the code was shown.

        Returns:
            The messages, oldest first.
        """
        ...

    def describe_invite(self) -> str:
        """Returns how an operator adds the bot, such as an invite link.

        Returns:
            The text ``neurokit invite`` prints, one or more lines.
        """
        ...

    def read_place_access(self, places: list[Place]) -> list[PlaceAccess]:
        """Reads what keeps the bot from answering in each place.

        Args:
            places: The registered places.

        Returns:
            One PlaceAccess per place, in the same order.
        """
        ...
