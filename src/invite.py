"""``neurokit invite``: how to invite the bot, or a check of its rights.

On the host, ``run_on_host`` runs this command in the app's
admin service. There, ``run_in_image`` asks the chat app with the
bot's token, through the adapter make_chat_app_adapter builds.
"""

import os
from collections.abc import Sequence
from typing import TextIO

from neurokit.access.adapter import Place, PlaceAccess
from neurokit.access.people_file import load_people_file
from neurokit.app.config import InstallConfig, load_image_install
from neurokit.auth.command import make_chat_app_adapter
from neurokit.cli.commands import USAGES
from neurokit.cli.transport import (
    AppEntry,
    ComposeTransport,
    build_admin_command,
)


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
    """Prints how to invite the bot, or checks each place.

    Args:
        args: The words after ``invite``.
        stdout: Where the invite text or the check lines are printed.
        stderr: Where a usage mistake is printed.

    Returns:
        0 on success, 1 for a failed check, or 2 for a usage mistake.
    """
    install = load_image_install(os.environ)
    words = list(args)
    if not words:
        print(make_chat_app_adapter(install).describe_invite(), file=stdout)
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
    entries = load_people_file(install.people).places
    if not entries:
        print("no place is registered; run neurokit auth place", file=stdout)
        return 1
    places = [
        Place(**entry.model_dump(exclude={"registered"})) for entry in entries
    ]
    accesses = make_chat_app_adapter(install).read_place_access(places)
    problems = [_list_problems(access) for access in accesses]
    for place, found in zip(places, problems, strict=True):
        print(f"#{place.name}: {'; '.join(found) or 'ok'}", file=stdout)
    return 1 if any(problems) else 0


def _list_problems(access: PlaceAccess) -> list[str]:
    """Returns one line per problem the chat app reported for a place.

    Args:
        access: What keeps the bot from answering in the place.

    Returns:
        The lines, such as ``the bot lacks Embed Links``, or an empty
        list.
    """
    if access.missing_from is not None:
        return [f"the bot is not in {access.missing_from}"]
    problems = list(access.other_problems)
    if access.missing_rights:
        problems.append(f"the bot lacks {', '.join(access.missing_rights)}")
    return problems
