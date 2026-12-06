"""Tests for the commands an app's image runs for the host.

A fake Discord stands in for the bot's servers and channel rights.
"""

import io
import json
from pathlib import Path

import pytest

from neurokit import invite, status
from neurokit.cli.main import run_image_command

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_INSTALL = """format = 1
people = "people.toml"
data_dir = "data"

[gateway.chat_apps.discord]
token_env = "SAMPLE_BOT_TOKEN"
"""
_PEOPLE = """format = 2

[bot]
chat_app = "discord"
id = "999"
name = "tvbot"

[[places]]
id = "444"
name = "bots"
parent_id = "555"
parent_name = "home"
registered = 2026-12-04T19:02:11Z

[[places]]
id = "446"
name = "news"
parent_id = "555"
parent_name = "home"
registered = 2026-12-04T19:02:11Z
"""
# View Channel, Send Messages, Embed Links, Attach Files and Read
# Message History.
_ALL_RIGHTS = 117760
_EMBED_LINKS = 16384


class _FakeDiscord:
    """The bot in server home, where #news lacks Embed Links."""

    def list_servers(self) -> dict[str, str]:
        """Returns the one server, home."""
        return {"555": "home"}

    def has_bot_role(self, server_id: str) -> bool:
        """Reports no bot role in any server."""
        return False

    def read_bot_channel_rights(self, place_id: str) -> int:
        """Allows every right in #bots, and all but Embed Links in #news."""
        if place_id == "444":
            return _ALL_RIGHTS
        return _ALL_RIGHTS - _EMBED_LINKS


@pytest.fixture(autouse=True)
def _set_image_variables(tmp_path, monkeypatch) -> None:
    """An app's image whose install.toml is in tmp_path and Discord fake."""
    (tmp_path / "install.toml").write_text(_INSTALL)
    monkeypatch.setenv("NEUROKIT_APP", str(_SAMPLE_APP))
    monkeypatch.setenv("NEUROKIT_INSTALL", str(tmp_path / "install.toml"))
    # status and invite each import the function, so both are replaced.
    for module in (status, invite):
        monkeypatch.setattr(
            module, "make_discord_adapter", lambda install: _FakeDiscord()
        )


def _run(command: str, args: list[str]) -> tuple[int, str]:
    """Runs one in-image command; returns its exit code and stdout."""
    stdout = io.StringIO()
    code = run_image_command(command, args, stdout, io.StringIO())
    return code, stdout.getvalue()


def test_status_reads_newest_connected_as_line(tmp_path) -> None:
    """Status prints the newest "Connected as" text in the host's keys.

    The host's status and restart read connected_as and servers from
    this JSON; another key or an older sign-in line would report a bot
    that is not connected as connected.
    """
    log = tmp_path / "data" / "hermes" / "logs" / "gateway.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "10:00 discord: Connected as oldbot#1\n"
        "10:05 discord: reconnecting\n"
        "10:06 discord: Connected as tvbot#2\n"
    )

    code, out = _run("status", ["--json"])

    assert code == 0
    assert json.loads(out) == {"connected_as": "tvbot#2", "servers": ["home"]}


def test_invite_check_names_channel_lacking_rights(tmp_path) -> None:
    """Invite check exits 1 and names the right one channel lacks.

    Without Embed Links the bot's answers in that channel show no link
    previews or embeds, and the operator needs the channel and the right
    to fix it.
    """
    (tmp_path / "people.toml").write_text(_PEOPLE)

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: ok",
        "#news: the overwrite lacks Embed Links",
    ]
