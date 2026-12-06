"""Commands an app's image runs for the host: status, logs and invite.

The host's ``neurokit status``, ``logs`` and ``invite`` call these
through docker compose. Read ``run_in_image_command`` first.
"""

import json
import os
from collections.abc import Sequence
from typing import TextIO

from neurokit.access.adapter import ChatAppNoAnswer
from neurokit.access.people_file import PeopleFileError, load_people_file
from neurokit.app.app_runtime import GATEWAY_LOG
from neurokit.app.auth_commands import make_discord_adapter
from neurokit.app.config import ConfigError, InstallConfig, load_image_install
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.operator import USAGES

# No permissions, so Discord makes no bot role in the server.
_INVITE_URL = (
    "https://discord.com/oauth2/authorize?client_id={}&scope=bot&permissions=0"
)
# The rights each picked channel's overwrite must allow the bot.
_NEEDED_RIGHTS = {
    "View Channel": 1 << 10,
    "Send Messages": 1 << 11,
    "Embed Links": 1 << 14,
    "Attach Files": 1 << 15,
    "Read Message History": 1 << 16,
}
_CONNECTED = "Connected as "


def run_in_image_command(
    command: str, args: Sequence[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Runs ``status --json``, ``logs`` or ``invite`` in the app's image.

    Args:
        command: ``status``, ``logs`` or ``invite``.
        args: The words after the command.
        stdout: Where results are printed.
        stderr: Where failures and usage mistakes are printed.

    Returns:
        0 on success, 1 for a failed check or call, or 2 for a usage
        mistake. ``logs`` returns only for a mistake, since tail
        replaces this process.
    """
    words = list(args)
    try:
        install = load_image_install(os.environ)
        match command:
            case "status" if words == ["--json"]:
                return _print_status(install, stdout)
            case "logs":
                return _show_log_file(words, install, stderr)
            case "invite" if not words:
                app_id = make_discord_adapter(install).get_app_id()
                print(_INVITE_URL.format(app_id), file=stdout)
                return 0
            case "invite" if words == ["check"]:
                return _check_invite(install, stdout)
    # OSError is a log file that cannot be read or a missing tail.
    except (ConfigError, ChatAppNoAnswer, PeopleFileError, OSError) as error:
        print(f"neurokit {command}: {error}", file=stderr)
        return 1
    print(USAGES[command], file=stderr)
    return 2


def _print_status(install: InstallConfig, stdout: TextIO) -> int:
    """Prints the newest "Connected as" text and the bot's servers as JSON.

    For example ``{"connected_as": "notes#1", "servers": ["home"]}``.
    connected_as is null until Hermes signs in after its last start,
    since start moves the older log aside.

    Args:
        install: The image's install.toml.
        stdout: Where the JSON is printed.

    Returns:
        0, since the host decides what counts as down.
    """
    connected = None
    log = install.data_dir / GATEWAY_LOG
    if log.exists():
        text = log.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if _CONNECTED in line:
                connected = line.partition(_CONNECTED)[2].strip()
    servers = sorted(make_discord_adapter(install).list_servers().values())
    report = {"connected_as": connected, "servers": servers}
    print(json.dumps(report), file=stdout)
    return 0


def _show_log_file(
    words: list[str], install: InstallConfig, stderr: TextIO
) -> int:
    """Replaces this process with tail on the gateway's log file.

    Args:
        words: The words after ``logs``, such as ``["-n", "50", "-f"]``.
        install: The image's install.toml.
        stderr: Where flag mistakes are printed.

    Returns:
        2 for a flag mistake; otherwise tail runs in this process's place.
    """
    parser = FlagParser("neurokit logs")
    parser.add_argument("-n", type=int, default=50)
    parser.add_argument("-f", action="store_true")
    try:
        flags = parser.parse_args(words)
    except FlagError as error:
        print(f"neurokit logs: {error}", file=stderr)
        return 2
    # -F keeps following after start moves the file aside.
    follow = ["-F"] if flags.f else []
    log = str(install.data_dir / GATEWAY_LOG)
    os.execvp("tail", ["tail", "-n", str(flags.n), *follow, log])


def _check_invite(install: InstallConfig, stdout: TextIO) -> int:
    """Prints ``ok`` or what is missing for each registered place.

    The place's server must have the bot and no bot role, and the
    place's overwrite for the bot member must allow every right in
    _NEEDED_RIGHTS.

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
                problems.append(f"the overwrite lacks {', '.join(missing)}")
        print(f"#{place.name}: {'; '.join(problems) or 'ok'}", file=stdout)
        passed = passed and not problems
    return 0 if passed else 1
