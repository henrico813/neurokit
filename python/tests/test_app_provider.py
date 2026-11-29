"""Tests for ``neurokit app-provider check`` on the sample app.

Each test writes its own install.toml and people.toml, and a Hermes
install record, under its temporary folder, so no test reads the
admin's own files or needs Hermes installed.
"""

import json
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from neurokit.cli import main
from neurokit.hermes import profile
from neurokit.hermes.profile import CHAT_APPS, HERMES_COMMIT

SAMPLE_APP = Path(__file__).parent / "sample-app"
PEOPLE = """format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]

[[people]]
name = "friend1"
role = "user"
ids = ["discord:222"]
"""


def install_hermes_record(site: Path, commit: str, monkeypatch) -> None:
    """Writes the record pip leaves for a git install of Hermes at commit.

    The folder goes first on sys.path, so importlib.metadata finds this
    record before any other Hermes copy.
    """

    record = site / "hermes_agent-0.0.0.dist-info"
    record.mkdir(parents=True)
    (record / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: hermes-agent\nVersion: 0.0.0\n"
    )
    direct_url = {
        "url": "https://github.com/NousResearch/hermes-agent.git",
        "vcs_info": {"vcs": "git", "commit_id": commit},
    }
    (record / "direct_url.json").write_text(json.dumps(direct_url))
    monkeypatch.syspath_prepend(str(site))


def write_install(
    folder: Path,
    *,
    people: str = PEOPLE,
    chat_app: str = "discord",
    token_env: str = "SAMPLE_BOT_TOKEN",
) -> Path:
    """Writes people.toml and an install.toml naming it; returns the latter."""

    (folder / "people.toml").write_text(people)
    install = folder / "install.toml"
    install.write_text(
        f"""format = 1
people = "people.toml"
data_dir = "data"

[hermes.chat_apps.{chat_app}]
token_env = "{token_env}"
"""
    )
    return install


def run_check(app_dir: Path, install: Path, capsys) -> tuple[int, str]:
    """Runs neurokit app-provider check; returns its exit code and stderr."""

    code = main.main(
        ["app-provider", "check", str(app_dir), "--install", str(install)]
    )
    return code, capsys.readouterr().err


@pytest.fixture(autouse=True)
def pinned_hermes(tmp_path, monkeypatch):
    """A Hermes install at the pinned commit, and a set bot token.

    HERMES_PYTHON becomes the running version, so check passes on any
    Python the suite runs on, such as CI's 3.12.
    """

    install_hermes_record(tmp_path / "site", HERMES_COMMIT, monkeypatch)
    monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")
    monkeypatch.setattr(profile, "HERMES_PYTHON", sys.version_info[:2])


class TestAppCheck:
    """The check an admin runs before an app starts in a chat app."""

    def test_app_check_refuses_unlisted_chat_app(self, tmp_path, capsys):
        """A chat app with no CHAT_APPS entry is refused, by name.

        neurokit has no settings for an unlisted chat app, so the admin
        must learn the name is unsupported before the app starts.
        """

        install = write_install(tmp_path, chat_app="telegram")

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "chat app telegram has no entry" in err

    def test_app_check_accepts_listed_chat_app(
        self, tmp_path, capsys, monkeypatch
    ):
        """A chat app passes check once CHAT_APPS has an entry for it.

        Adding a chat app Hermes supports must take one table entry and one
        install.toml table; a check that names discord would refuse it.
        """

        telegram = replace(CHAT_APPS["discord"], name="telegram")
        monkeypatch.setitem(CHAT_APPS, "telegram", telegram)
        install = write_install(
            tmp_path,
            people=PEOPLE.replace("discord:", "telegram:"),
            chat_app="telegram",
        )

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 0
        assert err == ""

    def test_app_check_refuses_no_chat_apps(self, tmp_path, capsys):
        """An install.toml with no chat app table is refused.

        No person could reach the app, so passing it would hide a setup
        that cannot work.
        """

        install = write_install(tmp_path)
        install.write_text(
            'format = 1\npeople = "people.toml"\ndata_dir = "data"\n'
        )

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "no [hermes.chat_apps.<name>] table" in err

    @pytest.mark.parametrize(
        "content, problem",
        [
            pytest.param(None, "cannot read", id="missing-file"),
            pytest.param(b"format = \n", "not valid TOML", id="bad-toml"),
            pytest.param(
                b"format = 2\n",
                "format is 2; this neurokit reads only format = 1",
                id="newer-format",
            ),
        ],
    )
    def test_app_check_refuses_unreadable_people_file(
        self, content, problem, tmp_path, capsys
    ):
        """A people.toml that does not load is refused in one named line.

        An admin who left the file out, broke its TOML or wrote it for a
        newer neurokit must see which file to fix, not a traceback.
        """

        install = write_install(tmp_path)
        people = tmp_path / "people.toml"
        if content is None:
            people.unlink()
        else:
            people.write_bytes(content)

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert f"{people}: {problem}" in err

    def test_app_check_refuses_too_old_python(
        self, tmp_path, capsys, monkeypatch
    ):
        """A Python older than HERMES_PYTHON is refused, naming the version.

        On it pip installs the pinned Hermes without its dependencies, so
        the app would fail only when it starts.
        """

        major, minor = sys.version_info[:2]
        monkeypatch.setattr(profile, "HERMES_PYTHON", (major, minor + 1))
        install = write_install(tmp_path)

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert f"Hermes needs Python {major}.{minor + 1}" in err

    def test_app_check_refuses_pin_mismatch(
        self, tmp_path, capsys, monkeypatch
    ):
        """A Hermes copy at another commit is refused, naming the pin.

        neurokit was tested only at the pinned commit, so another copy
        may break in ways no test has seen.
        """

        other_commit = "0" * 40
        install_hermes_record(tmp_path / "other", other_commit, monkeypatch)
        install = write_install(tmp_path)

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert other_commit in err
        assert HERMES_COMMIT in err

    @pytest.mark.parametrize(
        "people",
        [
            pytest.param(
                PEOPLE.replace('role = "admin"', 'role = "user"'),
                id="no-admin",
            ),
            pytest.param(
                PEOPLE.replace('"discord:111"', '"telegram:111"'),
                id="admin-on-other-chat-app",
            ),
        ],
    )
    def test_app_check_refuses_people_without_admin(
        self, people, tmp_path, capsys
    ):
        """A chat app that no admin ID can reach is refused, by name.

        Hermes's admin list for that chat app would be empty, which leaves
        /yolo and /approvals open to every person in the chat.
        """

        install = write_install(tmp_path, people=people)

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "no admin has a discord: ID" in err

    def test_app_check_warns_on_large_instructions(self, tmp_path, capsys):
        """Instructions over 8 KB get a warning that names both sizes.

        The model reads them on every turn, so the admin should know the
        cost, but a warning alone must not stop the app.
        """

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        sample = (SAMPLE_APP / "app.toml").read_text()
        long_text = "a" * (9 * 1024)
        (app_dir / "app.toml").write_text(
            re.sub(
                r"(?m)^instructions = .*$",
                f'instructions = "{long_text}"',
                sample,
            )
        )
        install = write_install(tmp_path)

        code, err = run_check(app_dir, install, capsys)

        assert code == 0
        assert err.count("\n") == 1
        assert ": warning: " in err
        assert "9216 bytes" in err
        assert "8192-byte limit" in err

    @pytest.mark.parametrize(
        "token_env",
        [
            pytest.param("NEVER_SET_BOT_TOKEN", id="unset"),
            pytest.param("EMPTY_BOT_TOKEN", id="empty"),
        ],
    )
    def test_app_check_refuses_missing_bot_token(
        self, token_env, tmp_path, capsys, monkeypatch
    ):
        """A bot token variable that is unset or empty is refused, by name.

        Hermes would start with no way into the chat app, and the admin
        would see only a silent bot.
        """

        monkeypatch.delenv("NEVER_SET_BOT_TOKEN", raising=False)
        monkeypatch.setenv("EMPTY_BOT_TOKEN", "")
        install = write_install(tmp_path, token_env=token_env)

        code, err = run_check(SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert token_env in err
