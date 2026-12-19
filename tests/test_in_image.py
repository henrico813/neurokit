"""Tests for the commands an app's image runs for the host.

The invite tests run the real Discord and Matrix adapters against a fake
chat app server, so they check the lines an operator reads. No test
talks to Discord or Matrix.
"""

import io
import json
from pathlib import Path

import pytest
from fake_json_server import serve_json

from neurokit import invite
from neurokit.access.discord import DiscordAdapter
from neurokit.access.matrix import MatrixAdapter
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
_TOKEN = "fake-token"
_MATRIX_API = "/_matrix/client/v3"


@pytest.fixture(autouse=True)
def _set_image_variables(tmp_path, monkeypatch) -> None:
    """An app's image whose install.toml is in tmp_path."""
    (tmp_path / "install.toml").write_text(_INSTALL)
    monkeypatch.setenv("NEUROKIT_APP", str(_SAMPLE_APP))
    monkeypatch.setenv("NEUROKIT_INSTALL", str(tmp_path / "install.toml"))


@pytest.fixture
def discord(monkeypatch):
    """A fake Discord with bot 999 in server home, where #bots has all rights.

    Invite's adapter sends its requests here. A test adds channel 446,
    #news.
    """
    with serve_json(f"Bot {_TOKEN}") as server:
        server.answers |= {
            "GET /users/@me": (200, {"id": "999", "username": "tvbot"}),
            "GET /users/@me/guilds": (200, [{"id": "555", "name": "home"}]),
            # The @everyone role's ID is the server's ID.
            "GET /guilds/555/roles": (
                200,
                [{"id": "555", "permissions": str(_ALL_RIGHTS)}],
            ),
            "GET /guilds/555/members/999": (200, {"roles": []}),
            "GET /channels/444": (
                200,
                {"guild_id": "555", "permission_overwrites": []},
            ),
        }
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(
            invite,
            "make_chat_app_adapter",
            lambda install: DiscordAdapter(_TOKEN, api_url=url),
        )
        yield server


@pytest.fixture
def homeserver(monkeypatch):
    """A fake homeserver where bot @notes:example.org is in no room yet.

    Invite's adapter sends its requests here, and a test adds the joined
    rooms. A room with no power levels lets every member send.
    """
    with serve_json(f"Bearer {_TOKEN}") as server:
        server.answers |= {
            f"GET {_MATRIX_API}/account/whoami": (
                200,
                {"user_id": "@notes:example.org"},
            ),
            f"GET {_MATRIX_API}/profile/@notes:example.org": (
                200,
                {"displayname": "notes"},
            ),
        }
        url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(
            invite,
            "make_chat_app_adapter",
            lambda install: MatrixAdapter(_TOKEN, url, "@notes:example.org"),
        )
        yield server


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


def test_invite_prints_link_for_discord(discord) -> None:
    """Invite prints the Discord invite link, which asks for no permissions.

    The operator adds the bot to a server with this link. A wrong link
    leaves the bot out of the server, and one that asks for permissions
    makes Discord add the bot role that invite check warns about.
    """
    discord.answers["GET /oauth2/applications/@me"] = (200, {"id": "123"})

    code, out = _run("invite", [])

    assert code == 0
    assert out == (
        "https://discord.com/oauth2/authorize"
        "?client_id=123&scope=bot&permissions=0\n"
    )


def test_invite_check_names_channel_lacking_rights(tmp_path, discord) -> None:
    """Invite check exits 1 and names the right one channel lacks.

    Without Embed Links the bot's answers in that channel show no link
    previews or embeds, and the operator needs the channel and the right
    to fix it.
    """
    (tmp_path / "people.toml").write_text(_PEOPLE)
    deny_embeds = {
        "id": "555",
        "type": 0,
        "allow": "0",
        "deny": str(_EMBED_LINKS),
    }
    discord.answers["GET /channels/446"] = (
        200,
        {"guild_id": "555", "permission_overwrites": [deny_embeds]},
    )

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: ok",
        "#news: the bot lacks Embed Links",
    ]


def test_invite_prints_steps_for_matrix(tmp_path, homeserver) -> None:
    """Invite prints the bot's Matrix ID to invite, then the next command.

    A Matrix bot has no invite link, so the Discord path would fail, and
    the operator needs the ID to add the bot to each room.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)

    code, out = _run("invite", [])

    assert code == 0
    assert out == (
        "Invite @notes:example.org to each room the bot should answer in."
        " Next, run:\n  neurokit auth place\n"
    )


def test_invite_check_names_room_without_bot(tmp_path, homeserver) -> None:
    """Invite check exits 1 and names a room the bot is not in.

    A Matrix bot answers only in rooms it joined, and the operator needs
    the room's name to invite it there again.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)
    (tmp_path / "people.toml").write_text(_MATRIX_PEOPLE)
    homeserver.answers[f"GET {_MATRIX_API}/joined_rooms"] = (
        200,
        {"joined_rooms": ["!a:example.org"]},
    )

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: ok",
        "#news: the bot is not in the room",
    ]


def test_invite_check_names_server_without_bot(tmp_path, discord) -> None:
    """Invite check exits 1 when the bot is in none of the registered servers.

    Channels in a server the bot left cannot be answered in, and the
    operator needs to know to invite the bot back.
    """
    (tmp_path / "people.toml").write_text(_PEOPLE)
    discord.answers["GET /users/@me/guilds"] = (200, [])

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: the bot is not in its server",
        "#news: the bot is not in its server",
    ]


def test_invite_check_warns_of_discord_bot_role(tmp_path, discord) -> None:
    """Invite check exits 1 when the server has the role made for the bot.

    Discord makes that role when an invite asks for permissions, and it
    can grant rights the operator did not choose.
    """
    (tmp_path / "people.toml").write_text(_PEOPLE)
    bot_role = {"id": "777", "permissions": "0", "tags": {"bot_id": "999"}}
    discord.answers["GET /guilds/555/roles"] = (
        200,
        [{"id": "555", "permissions": str(_ALL_RIGHTS)}, bot_role],
    )
    discord.answers["GET /channels/446"] = (
        200,
        {"guild_id": "555", "permission_overwrites": []},
    )

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: home has a bot role",
        "#news: home has a bot role",
    ]


def test_invite_check_names_low_power_level(tmp_path, homeserver) -> None:
    """Invite check exits 1 when a joined room's power levels bar the bot.

    The bot would sit in the room and never answer, and the operator
    needs to raise its level.
    """
    (tmp_path / "install.toml").write_text(_MATRIX_INSTALL)
    (tmp_path / "people.toml").write_text(_MATRIX_PEOPLE)
    homeserver.answers[f"GET {_MATRIX_API}/joined_rooms"] = (
        200,
        {"joined_rooms": ["!a:example.org", "!b:example.org"]},
    )
    homeserver.answers[
        f"GET {_MATRIX_API}/rooms/!b:example.org/state/m.room.power_levels"
    ] = (200, {"users_default": 0, "events_default": 50})

    code, out = _run("invite", ["check"])

    assert code == 1
    assert out.splitlines() == [
        "#bots: ok",
        "#news: the bot's power level is too low to send messages",
    ]
