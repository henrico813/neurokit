"""Tests for ``neurokit auth`` on the sample app.

A fake chat app stands in for Discord. test_access_core.py tests the
claim, places and roles behind these commands.
"""

import io
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from neurokit.access.adapter import Bot
from neurokit.access.people_file import (
    BotEntry,
    PeopleFile,
    PersonEntry,
    PlaceEntry,
    write_people_file,
)
from neurokit.app.config import load_people
from neurokit.auth import command, grant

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

[[people]]
name = "ana"
role = "user"
id = "111"
shown_name = "ananame"
registered = 2026-12-04T19:05:40Z
place = "444"
"""


class _Terminal(io.StringIO):
    """The operator's typed answers, read from a terminal."""

    def isatty(self) -> bool:
        """Reports a terminal, so the command asks its questions."""
        return True


class _FakeDiscord:
    """A chat app that reports the bot the sample people file names."""

    def __init__(self, token: str) -> None:
        """Takes the token as DiscordAdapter does, and ignores it."""

    def get_bot(self) -> Bot:
        """Returns the bot tvbot."""
        return Bot(chat_app="discord", id="999", name="tvbot")


def _person(name: str, role: Literal["admin", "user"]) -> PersonEntry:
    """A person proved in the place bots, with the given role."""
    return PersonEntry(
        name=name,
        role=role,
        id=f"{name}-id",
        shown_name=f"{name}name",
        registered=datetime(2026, 12, 4, 19, 5, 40, tzinfo=UTC),
        place="444",
    )


@pytest.fixture(autouse=True)
def _set_image_variables(tmp_path, monkeypatch) -> None:
    """The variables an app's image sets, naming the sample app."""
    install = tmp_path / "install.toml"
    install.write_text(_INSTALL)
    monkeypatch.setenv("NEUROKIT_APP", str(_SAMPLE_APP))
    monkeypatch.setenv("NEUROKIT_INSTALL", str(install))


def _run_auth(args: list[str], stdin: io.StringIO) -> tuple[int, str, str]:
    """Runs one auth command on the sample app; returns code, out and err."""
    stdout, stderr = io.StringIO(), io.StringIO()
    code = command.run_in_image(args, stdin, stdout, stderr)
    return code, stdout.getvalue(), stderr.getvalue()


class TestAuthCommands:
    """What the operator's auth commands accept and write."""

    def test_place_refuses_input_not_from_terminal(self, tmp_path):
        """The place command refuses standard input that is not a terminal.

        A script could otherwise pick places or answer the shown-name
        question, so no operator would see the account before it gets
        access.
        """
        code, _, err = _run_auth(["place"], io.StringIO("1\n"))

        assert code == 1
        assert err.startswith("neurokit auth place: [terminal-only]")
        assert not (tmp_path / "people.toml").exists()

    @pytest.mark.parametrize(
        ("earlier", "hint_shown"),
        [
            pytest.param([], True, id="first-person"),
            pytest.param([_person("bo", "admin")], False, id="admin-exists"),
        ],
    )
    def test_grant_hints_admin_only_without_admin(
        self, tmp_path, monkeypatch, earlier, hint_shown
    ):
        """Grant's last line names auth admin only while no admin exists.

        A new bot has no admin until the operator runs auth admin, so the
        hint gives the next step; once an admin exists it would mislead.
        """
        bot = BotEntry(chat_app="discord", id="999", name="tvbot")
        people = [*earlier, _person("ana", "user")]
        added = PeopleFile(format=2, bot=bot, people=people)
        monkeypatch.setattr(command, "DiscordAdapter", _FakeDiscord)
        monkeypatch.setattr(grant, "register_person", lambda *args: added)
        monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")

        code, out, _ = _run_auth(["grant", "ana"], _Terminal())

        assert code == 0
        hint = "tvbot has no admin, so run neurokit auth admin ana"
        assert (hint in out) is hint_shown

    def test_admin_promotes_after_typed_shown_name(
        self, tmp_path, monkeypatch
    ):
        """The admin command promotes a user once the shown name is typed.

        Start reads the admins from this file, so a promotion that
        load_people cannot read would leave the bot with no admin.
        """
        monkeypatch.setattr(command, "DiscordAdapter", _FakeDiscord)
        monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")
        people = tmp_path / "people.toml"
        people.write_text(_PEOPLE)

        code, _, err = _run_auth(["admin", "ana"], _Terminal("ananame\n"))

        assert (code, err) == (0, "")
        ana = load_people(people).by_platform_id["discord:111"]
        assert ana.role == "admin"

    def test_revoke_refuses_input_not_from_terminal(self, tmp_path):
        """The revoke command refuses standard input that is not a terminal.

        A script could otherwise take people's access away with no
        operator at the terminal.
        """
        people = tmp_path / "people.toml"
        people.write_text(_PEOPLE)

        code, _, err = _run_auth(["revoke", "ana"], io.StringIO())

        assert code == 1
        assert err.startswith("neurokit auth revoke: [terminal-only]")
        assert people.read_text() == _PEOPLE

    def test_revoke_removes_person_without_bot_token(
        self, tmp_path, monkeypatch
    ):
        """Revoke removes only the named person and says so, with no token.

        Operators revoke when the chat app is down or the token is gone,
        so a revoke that needs the token fails when it is needed most.
        """
        monkeypatch.delenv("SAMPLE_BOT_TOKEN", raising=False)
        people = tmp_path / "people.toml"
        bot = BotEntry(chat_app="discord", id="999", name="tvbot")
        place = PlaceEntry(
            id="444",
            name="bots",
            registered=datetime(2026, 12, 4, 19, 2, 11, tzinfo=UTC),
        )
        entries = [_person("bo", "admin"), _person("ana", "user")]
        write_people_file(
            people,
            PeopleFile(format=2, bot=bot, places=[place], people=entries),
        )

        code, out, err = _run_auth(["revoke", "ana"], _Terminal())

        assert (code, err) == (0, "")
        assert out == (
            "neurokit auth revoke: removed ana; "
            "this takes effect when the gateway next starts\n"
        )
        assert list(load_people(people).by_platform_id) == ["discord:bo-id"]

    @pytest.mark.parametrize(
        ("removed", "hint_shown"),
        [
            pytest.param("bo", True, id="last-admin"),
            pytest.param("ana", False, id="admin-stays"),
        ],
    )
    def test_revoke_hints_admin_only_without_admin(
        self, tmp_path, removed, hint_shown
    ):
        """Revoke's last line says the bot has no admin only when none is left.

        The gateway will not start with no admin, so the operator needs
        the next step. The user cy stays in both cases, so a line that
        shows whenever a user is left fails here.
        """
        bot = BotEntry(chat_app="discord", id="999", name="tvbot")
        people = [
            _person("bo", "admin"),
            _person("ana", "user"),
            _person("cy", "user"),
        ]
        write_people_file(
            tmp_path / "people.toml",
            PeopleFile(format=2, bot=bot, people=people),
        )

        code, out, err = _run_auth(["revoke", removed], _Terminal())

        assert (code, err) == (0, "")
        hint = (
            "tvbot has no admin and stops answering until you run "
            "neurokit auth admin"
        )
        assert (hint in out) is hint_shown
