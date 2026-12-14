"""Tests for the commands an app's image runs for the host.

A fake Discord or Matrix adapter stands in for the bot's rights.
"""

import io
import json
from pathlib import Path

import pytest

from neurokit import invite
from neurokit.access.adapter import Bot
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
_MATRIX_INSTALL = """format = 1
people = "people.toml"
data_dir = "data"

[gateway.chat_apps.matrix]
token_env = "SAMPLE_BOT_TOKEN"
homeserver = "https://matrix.example.org"
bot_id = "@notes:example.org"
"""
_MATRIX_PEOPLE = """format = 2

[bot]
chat_app = "matrix"
id = "@notes:example.org"
name = "notes"

[[places]]
id = "!a:example.org"
name = "bots"
registered = 2026-12-04T19:02:11Z

[[places]]
id = "!b:example.org"
name = "news"
registered = 2026-12-04T19:02:11Z
"""
# View Channel, Send Messages, Embed Links, Attach Files and Read
# Message History.
_ALL_RIGHTS = 117760
_EMBED_LINKS = 16384


class _FakeDiscord:
    """The bot in server home, where #news lacks Embed Links."""

    chat_app = "discord"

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


class _FakeMatrix:
    """The bot in room #bots, where it may send, and not in #news."""

    chat_app = "matrix"

    def get_bot(self) -> Bot:
        """Returns the bot, @notes:example.org."""
        return Bot(chat_app="matrix", id="@notes:example.org", name="notes")

    def list_joined_rooms(self) -> set[str]:
        """Returns the one room the bot is in, #bots."""
        return {"!a:example.org"}

    def can_send(self, place_id: str) -> bool:
        """Reports that the bot may send in every room."""
        return True


@pytest.fixture(autouse=True)
def _set_image_variables(tmp_path, monkeypatch) -> None:
    """An app's image whose install.toml is in tmp_path and Discord fake."""
    (tmp_path / "install.toml").write_text(_INSTALL)
    monkeypatch.setenv("NEUROKIT_APP", str(_SAMPLE_APP))
    monkeypatch.setenv("NEUROKIT_INSTALL", str(tmp_path / "install.toml"))
    # Only invite imports the function. Status reads just the log.
    monkeypatch.setattr(
        invite, "make_chat_app_adapter", lambda install: _FakeDiscord()
    )


def _run(command: str, args: list[str]) -> tuple[int, str]:
    """Runs one in-image command; returns its exit code and stdout."""
    stdout = io.StringIO()
    code = run_image_command(command, args, stdout, io.StringIO())
    return code, stdout.getvalue()


def test_status_reads_newest_connected_as_line(tmp_path) -> None:
    """Status prints the newest "Connected as" text in the host's keys.

    The host's status and restart read connected_as from this JSON, and
    an older sign-in line would report a bot that is not connected as
    connected. Asking no chat app keeps the exec free of the bot token.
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
    assert json.loads(out) == {"connected_as": "tvbot#2"}


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("\u2713 matrix connected", id="first-connect"),
        pytest.param(
            "\u2713 matrix reconnected successfully", id="connect-on-retry"
        ),
    ],
)
def test_status_reports_bot_id_for_matrix(tmp_path, line) -> None:
    """Status reports the bot ID once Hermes logs Matrix as connected.

    Hermes's Matrix adapter logs no "Connected as" line, so without this
    a running Matrix bot would read as not connected, and neurokit
    restart would wait for a sign-in it never sees. Hermes retries a
    failed first connect and logs its success in other words.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)
    log = tmp_path / "data" / "hermes" / "logs" / "gateway.log"
    log.parent.mkdir(parents=True)
    log.write_text(f"10:00 INFO gateway.run: {line}\n")

    code, out = _run("status", ["--json"])

    assert code == 0
    assert json.loads(out) == {"connected_as": "@notes:example.org"}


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
        "#news: the bot lacks Embed Links",
    ]


def test_invite_prints_bot_id_for_matrix(tmp_path, monkeypatch) -> None:
    """Invite prints the bot's Matrix ID for the operator to invite.

    A Matrix bot has no invite link, so the Discord path would fail, and
    the operator needs the ID to add the bot to each room.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)
    monkeypatch.setattr(
        invite, "make_chat_app_adapter", lambda install: _FakeMatrix()
    )

    code, out = _run("invite", [])

    assert code == 0
    assert out.startswith("Invite @notes:example.org to each room")


def test_invite_check_names_room_without_bot(tmp_path, monkeypatch) -> None:
    """Invite check exits 1 and names a room the bot is not in.

    A Matrix bot answers only in rooms it joined, and the operator needs
    the room's name to invite it there again.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)
    (tmp_path / "people.toml").write_text(_MATRIX_PEOPLE)
    monkeypatch.setattr(
        invite, "make_chat_app_adapter", lambda install: _FakeMatrix()
    )

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: ok",
        "#news: the bot is not in the room",
    ]
