"""``neurokit invite``: how to invite the bot, or a check of its rights.

On the host, ``run_on_host`` runs this command in the app's
admin service. There, ``run_in_image`` asks Discord or the Matrix
homeserver with the bot's token.
"""

import os
from collections.abc import Sequence
from typing import TextIO

from neurokit.access.discord import DiscordAdapter
from neurokit.access.matrix import MatrixAdapter
from neurokit.access.people_file import PlaceEntry, load_people_file
from neurokit.app.config import InstallConfig, load_image_install
from neurokit.auth.command import make_chat_app_adapter
from neurokit.cli.commands import USAGES
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    build_admin_command,
)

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
# A Matrix bot has no invite link, so a room member invites it by ID.
_MATRIX_INVITE = """Invite {} to each room the bot should answer in. Next, run:
  neurokit auth place"""


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Runs ``neurokit invite`` in the app's admin service.

    Args:
        args: The words after ``invite``, with ``--app`` removed.
        app: The saved app.
        transport: Runs the compose call.
        stdout: Unused; the container writes the lines itself.
        stderr: Where a usage mistake is printed.

    Returns:
        The container command's exit code, or 2 for a usage mistake.
    """
    words = list(args)
    if words not in ([], ["check"]):
        print(USAGES["invite"], file=stderr)
        return 2
    return transport.run(build_admin_command(app, ["invite", *words]))


def run_in_image(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Prints the invite link or the bot's ID, or checks each place.

    Args:
        args: The words after ``invite``.
        stdout: Where the link or the check lines are printed.
        stderr: Where a usage mistake is printed.

    Returns:
        0 on success, 1 for a failed check, or 2 for a usage mistake.
    """
    install = load_image_install(os.environ)
    words = list(args)
    if not words:
        adapter = make_chat_app_adapter(install)
        if adapter.chat_app == "matrix":
            print(_MATRIX_INVITE.format(adapter.get_bot().id), file=stdout)
        else:
            print(_INVITE_URL.format(adapter.get_app_id()), file=stdout)
        return 0
    if words == ["check"]:
        return _check_invite(install, stdout)
    print(USAGES["invite"], file=stderr)
    return 2


def _check_invite(install: InstallConfig, stdout: TextIO) -> int:
    """Prints ``ok`` or what is missing for each registered place.

    Args:
        install: The image's install.toml, which names the people file.
        stdout: Where one line per place is printed.

    Returns:
        0 when every place passes, 1 when one fails or none is
        registered.
    """
    places = load_people_file(install.people).places
    if not places:
        print("no place is registered; run neurokit auth place", file=stdout)
        return 1
    adapter = make_chat_app_adapter(install)
    if adapter.chat_app == "matrix":
        joined = adapter.list_joined_rooms()
        problems = {
            place.id: _find_room_problems(adapter, place, joined)
            for place in places
        }
    else:
        servers = adapter.list_servers()
        problems = {
            place.id: _find_channel_problems(adapter, place, servers)
            for place in places
        }
    for place in places:
        found = "; ".join(problems[place.id]) or "ok"
        print(f"#{place.name}: {found}", file=stdout)
    return 1 if any(problems.values()) else 0


def _find_channel_problems(
    adapter: DiscordAdapter, place: PlaceEntry, servers: dict[str, str]
) -> list[str]:
    """Returns what keeps the bot from answering in one Discord channel.

    The channel's server must have the bot and no bot role, and the bot
    must hold every right in _NEEDED_RIGHTS in the channel, whether from
    the server's roles or the channel's overwrites.

    Args:
        adapter: The Discord adapter.
        place: The registered channel.
        servers: The bot's servers' names, by server ID.

    Returns:
        One line per problem, or an empty list.
    """
    if place.parent_id not in servers:
        return ["the bot is not in its server"]
    problems = []
    if adapter.has_bot_role(place.parent_id):
        problems.append(f"{servers[place.parent_id]} has a bot role")
    allowed = adapter.read_bot_channel_rights(place.id)
    missing = [
        name for name, bit in _NEEDED_RIGHTS.items() if not allowed & bit
    ]
    if missing:
        problems.append(f"the bot lacks {', '.join(missing)}")
    return problems


def _find_room_problems(
    adapter: MatrixAdapter, place: PlaceEntry, joined: set[str]
) -> list[str]:
    """Returns what keeps the bot from answering in one Matrix room.

    Args:
        adapter: The Matrix adapter.
        place: The registered room.
        joined: The IDs of the rooms the bot is in.

    Returns:
        One line per problem, or an empty list.
    """
    if place.id not in joined:
        return ["the bot is not in the room"]
    if not adapter.can_send(place.id):
        return ["the bot's power level is too low to send messages"]
    return []
