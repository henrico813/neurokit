"""``neurokit invite``: the bot's invite link, or a check of its rights.

On the host, ``run_on_host`` runs this command in a new container of
the app's image. There, ``run_in_image`` asks Discord with the bot's
token.
"""

import os
from collections.abc import Sequence
from typing import TextIO

from neurokit.access.people_file import load_people_file
from neurokit.app.config import InstallConfig, load_image_install
from neurokit.auth.command import make_discord_adapter
from neurokit.cli.commands import USAGES
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    build_image_command,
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


def run_on_host(
    args: Sequence[str],
    app: AppEntry,
    transport: ComposeTransport,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Runs ``neurokit invite`` in a new container of the app's image.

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
    return transport.run(build_image_command(app.service, ["invite", *words]))


def run_in_image(args: Sequence[str], stdout: TextIO, stderr: TextIO) -> int:
    """Prints the invite link, or checks each registered place.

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
        app_id = make_discord_adapter(install).get_app_id()
        print(_INVITE_URL.format(app_id), file=stdout)
        return 0
    if words == ["check"]:
        return _check_invite(install, stdout)
    print(USAGES["invite"], file=stderr)
    return 2


def _check_invite(install: InstallConfig, stdout: TextIO) -> int:
    """Prints ``ok`` or what is missing for each registered place.

    The place's server must have the bot and no bot role, and the bot
    must hold every right in _NEEDED_RIGHTS in the place, whether from
    the server's roles or the place's overwrites.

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
    adapter = make_discord_adapter(install)
    servers = adapter.list_servers()
    passed = True
    for place in places:
        problems = []
        if place.parent_id not in servers:
            problems.append("the bot is not in its server")
        else:
            if adapter.has_bot_role(place.parent_id):
                problems.append(f"{servers[place.parent_id]} has a bot role")
            allowed = adapter.read_bot_channel_rights(place.id)
            missing = [
                name
                for name, bit in _NEEDED_RIGHTS.items()
                if not allowed & bit
            ]
            if missing:
                problems.append(f"the bot lacks {', '.join(missing)}")
        print(f"#{place.name}: {'; '.join(problems) or 'ok'}", file=stdout)
        passed = passed and not problems
    return 0 if passed else 1
