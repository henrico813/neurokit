"""Tests for ``neurokit app-provider check`` on the sample app.

Each test writes its own install.toml and people.toml under its
temporary folder, which is also its home folder. So no test reads the
admin's own files.
"""

import re
from dataclasses import replace
from pathlib import Path

import pytest

from neurokit.cli import main
from neurokit.hermes.profile import CHAT_APPS

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_PEOPLE = """format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]

[[people]]
name = "friend1"
role = "user"
ids = ["discord:222"]
"""


def _write_install(
    folder: Path,
    *,
    people: str = _PEOPLE,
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


def _run_check(app_dir: Path, install: Path, capsys) -> tuple[int, str, str]:
    """Runs neurokit app-provider check; returns code, stdout and stderr."""

    code = main.main(
        ["app-provider", "check", str(app_dir), "--install", str(install)]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture(autouse=True)
def _prepare_admin_shell(tmp_path, monkeypatch) -> None:
    """An admin's shell with a set bot token and its own home folder."""

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")


class TestAppCheck:
    """The check an admin runs before an app starts in a chat app."""

    def test_app_check_refuses_unlisted_chat_app(self, tmp_path, capsys):
        """A chat app with no CHAT_APPS entry is refused, by name.

        neurokit has no settings for an unlisted chat app, so the admin
        must learn the name is unsupported before the app starts.
        """

        install = _write_install(tmp_path, chat_app="telegram")

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.startswith("neurokit app-provider check: ")
        assert err.count("\n") == 1
        assert "chat app telegram has no entry" in err

    def test_app_check_accepts_listed_chat_app(
        self, tmp_path, capsys, monkeypatch
    ):
        """A chat app passes check once CHAT_APPS has an entry for it.

        Adding a chat app Hermes supports must take one table entry and one
        install.toml table; a check hard-coded to discord would refuse a
        new chat app.
        """

        telegram = replace(CHAT_APPS["discord"], name="telegram")
        monkeypatch.setitem(CHAT_APPS, "telegram", telegram)
        install = _write_install(
            tmp_path,
            people=_PEOPLE.replace("discord:", "telegram:"),
            chat_app="telegram",
        )

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 0
        assert err == ""
        assert "no problems found" in out

    def test_app_check_reads_default_install_file(self, tmp_path, capsys):
        """Without --install, check reads the app's file in ~/.config.

        The how-to runs check this way, so another path would refuse an
        admin who followed it.
        """

        folder = tmp_path / ".config/neurokit-apps/sample-app"
        folder.mkdir(parents=True)
        _write_install(folder)

        code = main.main(["app-provider", "check", str(_SAMPLE_APP)])
        captured = capsys.readouterr()

        assert code == 0
        assert captured.err == ""
        assert "no problems found" in captured.out

    def test_app_check_refuses_no_chat_apps(self, tmp_path, capsys):
        """An install.toml with no chat app table is refused.

        No person could reach the app, so passing it would hide a setup
        that cannot work.
        """

        install = _write_install(tmp_path)
        install.write_text(
            'format = 1\npeople = "people.toml"\ndata_dir = "data"\n'
        )

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "no [hermes.chat_apps.<name>] table" in err

    @pytest.mark.parametrize(
        "content, problem",
        [
            pytest.param(None, "cannot read", id="missing-file"),
            pytest.param(b"format = \n", "not valid TOML", id="bad-toml"),
        ],
    )
    def test_app_check_refuses_unreadable_people_file(
        self, content, problem, tmp_path, capsys
    ):
        """A people.toml that does not load is refused in one named line.

        An admin who left the file out or broke its TOML must see which
        file to fix, not a traceback.
        """

        install = _write_install(tmp_path)
        people = tmp_path / "people.toml"
        if content is None:
            people.unlink()
        else:
            people.write_bytes(content)

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert f"{people}: {problem}" in err

    @pytest.mark.parametrize(
        "people",
        [
            pytest.param(
                _PEOPLE.replace('role = "admin"', 'role = "user"'),
                id="no-admin",
            ),
            pytest.param(
                _PEOPLE.replace('"discord:111"', '"telegram:111"'),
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

        install = _write_install(tmp_path, people=people)

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert f"{tmp_path / 'people.toml'}: no admin has a discord: ID" in err

    def test_large_instructions_warn_without_refusing(self, tmp_path, capsys):
        """Instructions over 8 KB get a warning that names both sizes.

        The model reads them on every turn, so the admin should know the
        cost, but a warning alone must not stop the app.
        """

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        sample = (_SAMPLE_APP / "app.toml").read_text()
        long_text = "a" * (9 * 1024)
        (app_dir / "app.toml").write_text(
            re.sub(
                r"(?m)^instructions = .*$",
                f'instructions = "{long_text}"',
                sample,
            )
        )
        install = _write_install(tmp_path)

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 0
        assert err.count("\n") == 1
        assert out == ""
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
        install = _write_install(tmp_path, token_env=token_env)

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert token_env in err

    def test_app_check_hides_pasted_bot_token(self, tmp_path, capsys):
        """A bot token pasted where its variable name goes is refused unseen.

        The refusal can land in a container log or CI output, so it must
        name the field without repeating the token.
        """

        pasted = "MTE4.Gx7-pasted.token"
        install = _write_install(tmp_path, token_env=pasted)

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "hermes.chat_apps.discord.token_env" in err
        assert pasted not in out + err


class TestAppProviderUsage:
    """The app-provider command's help and usage mistakes."""

    def test_app_provider_help_prints_usage(self, capsys):
        """``check --help`` exits 0 and prints the usage line on stdout.

        The how-to says ``neurokit app-provider check --help`` prints the
        usage line, so an admin can read the flags before a check.
        """

        args = ["app-provider", "check", str(_SAMPLE_APP), "--help"]

        assert main.main(args) == 0

        assert capsys.readouterr().out.startswith(
            "usage: neurokit app-provider check"
        )

    def test_app_provider_without_subcommand_refused(self, capsys):
        """Without a subcommand, app-provider exits 2 with the usage line.

        The how-to promises a usage mistake exits 2 and prints the usage
        line, so an admin who leaves out ``check`` sees the flags.
        """

        assert main.main(["app-provider"]) == 2

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("usage: neurokit app-provider check")

    def test_app_provider_check_without_folder_refused(self, capsys):
        """``check`` with no app folder exits 2 with the usage line.

        Leaving out the folder is the likeliest usage mistake, and it
        reaches the flag parser, not the subcommand branch that the
        other usage test covers.
        """

        assert main.main(["app-provider", "check"]) == 2

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "usage: neurokit app-provider check" in captured.err
