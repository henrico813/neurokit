"""Tests for ``neurokit app-provider`` on the sample app.

Each test runs with its temporary folder as its home folder, so no test
reads the admin's own files. The check tests write their own install.toml
and people.toml there; the init tests let init write them.
"""

import json
import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from neurokit.app.config import load_install_config, load_people
from neurokit.cli import main
from neurokit.tools import build_tools_file, load_tool_broker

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

[gateway.chat_apps.{chat_app}]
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


def _init_args(
    app_dir: Path | str,
    *,
    chat_app: str = "discord",
    token_env: str = "SAMPLE_BOT_TOKEN",
    admin_id: str = "111",
    channels: Sequence[str] = (),
    install: Path | None = None,
) -> list[str]:
    """The arguments of a good init run, with any one value replaced."""
    args = [
        "app-provider",
        "init",
        str(app_dir),
        "--chat-app",
        chat_app,
        "--token-env",
        token_env,
        "--admin-id",
        admin_id,
    ]
    for channel in channels:
        args += ["--channel", channel]
    if install is not None:
        args += ["--install", str(install)]
    return args


def _write_people_args(people: Path) -> list[str]:
    """The arguments of write-people for Discord IDs in BOT_USER_IDS."""
    return [
        "app-provider",
        "write-people",
        str(people),
        "--chat-app",
        "discord",
        "--ids-env",
        "BOT_USER_IDS",
    ]


@pytest.fixture(autouse=True)
def _prepare_admin_shell(tmp_path, monkeypatch) -> None:
    """An admin's shell with a set bot token and its own home folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")


class TestAppCheck:
    """The check an admin runs before an app starts in a chat app."""

    def test_check_refuses_only_unlisted_chat_app(self, tmp_path, capsys):
        """A chat app with no CHAT_APPS entry is refused alone, by name.

        neurokit has no settings for an unlisted chat app, so the admin
        must learn the name is unsupported, and the token and admin checks
        must not add lines about an app it cannot run.
        """
        install = _write_install(tmp_path, chat_app="telegram")

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.startswith("neurokit app-provider check: ")
        assert err.count("\n") == 1
        assert "chat app telegram has no entry" in err

    def test_check_app_reads_default_install_file(self, tmp_path, capsys):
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

    def test_check_app_refuses_no_chat_apps(self, tmp_path, capsys):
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
        assert "no [gateway.chat_apps.<name>] table" in err

    @pytest.mark.parametrize(
        "content, problem",
        [
            pytest.param(None, "cannot read", id="missing-file"),
            pytest.param(b"format = \n", "not valid TOML", id="bad-toml"),
        ],
    )
    def test_check_app_refuses_unreadable_people_file(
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
    def test_check_app_refuses_adminless_chat_app(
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
    def test_check_app_refuses_missing_bot_token(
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

    def test_check_refuses_files_tool_without_folder(
        self, tmp_path, capsys, monkeypatch
    ):
        """A server tool that returns files needs an output folder.

        Without one the gateway cannot find the tool's files, so each
        file it returns would fail in chat instead of at setup.
        """
        monkeypatch.setenv("FETCH_SERVER_URL", "http://fetch-server:8000/mcp")
        monkeypatch.setenv("FETCH_SERVER_TOKEN", "fetch-token")
        fetch = _SAMPLE_APP.parent / "sample_tools" / "fetch.py"
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        tools_file = build_tools_file(load_tool_broker(fetch))
        (app_dir / "fetch.tools.json").write_text(json.dumps(tools_file))
        (app_dir / "app.toml").write_text(
            'format = 1\nname = "fetch-app"\ninstructions = "Pages."\n\n'
            '[[tools]]\nserver_url_env = "FETCH_SERVER_URL"\n'
            'server_token_env = "FETCH_SERVER_TOKEN"\n'
            'tools_file = "fetch.tools.json"\n'
        )
        install = _write_install(tmp_path)

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 1
        assert err == (
            f"neurokit app-provider check: {install}: tool_output_dirs: fetch"
            " returns files but has no output folder, so its files cannot"
            " reach the chat\n"
        )

    @pytest.mark.parametrize(
        "value",
        [pytest.param(None, id="unset"), pytest.param("", id="empty")],
    )
    def test_check_app_refuses_missing_channels_variable(
        self, tmp_path, capsys, monkeypatch, value
    ):
        """A channels_env variable that is unset or empty is refused, by name.

        A container that lost the variable would start a bot with no
        channel limit, so it would answer in every channel it can read.
        """
        if value is None:
            monkeypatch.delenv("NEVER_SET_CHANNELS", raising=False)
        else:
            monkeypatch.setenv("NEVER_SET_CHANNELS", value)
        install = _write_install(tmp_path)
        install.write_text(
            install.read_text() + 'channels_env = "NEVER_SET_CHANNELS"\n'
        )

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "NEVER_SET_CHANNELS is unset or empty" in err


class TestWritePeople:
    """The command a container runs to list a bot's people before start."""

    def test_first_id_admin_others_users(self, tmp_path, capsys, monkeypatch):
        """The first listed ID is the admin and the others are users.

        start refuses a chat app with no admin, and an admin role on the
        wrong ID would hand /approvals to a friend.
        """
        monkeypatch.setenv("BOT_USER_IDS", "111, 222")
        people = tmp_path / "people.toml"

        code = main.main(_write_people_args(people))

        assert code == 0
        assert "wrote 2 people" in capsys.readouterr().out
        assert {
            platform_id: (person.name, person.role)
            for platform_id, person in load_people(
                people
            ).by_platform_id.items()
        } == {
            "discord:111": ("discord-111", "admin"),
            "discord:222": ("discord-222", "user"),
        }

    def test_replaces_existing_file(self, tmp_path, monkeypatch):
        """A second run replaces the file with the new list.

        A container runs it before each start, so a refusal to overwrite
        would stop every restart, and a merge would keep removed people.
        """
        people = tmp_path / "people.toml"
        monkeypatch.setenv("BOT_USER_IDS", "111,222")
        main.main(_write_people_args(people))
        monkeypatch.setenv("BOT_USER_IDS", "333")

        code = main.main(_write_people_args(people))

        assert code == 0
        assert list(load_people(people).by_platform_id) == ["discord:333"]

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(None, id="unset"),
            pytest.param("111,abc", id="not-digits"),
        ],
    )
    def test_refuses_bad_ids_keeping_old_file(
        self, value, tmp_path, capsys, monkeypatch
    ):
        """A bad list is refused, and the old people file stays as it was.

        A file written from a bad list could drop the admin or hold an ID
        start refuses, so the bot would not come back after a restart.
        """
        if value is None:
            monkeypatch.delenv("BOT_USER_IDS", raising=False)
        else:
            monkeypatch.setenv("BOT_USER_IDS", value)
        people = tmp_path / "people.toml"
        people.write_text(_PEOPLE)

        code = main.main(_write_people_args(people))

        assert code == 1
        assert capsys.readouterr().err.startswith(
            "neurokit app-provider write-people: "
        )
        assert people.read_text() == _PEOPLE

    def test_refuses_format_2_file_keeping_it(
        self, tmp_path, capsys, monkeypatch
    ):
        """A people file that neurokit auth wrote is never replaced.

        A start command that still runs write-people would otherwise wipe
        every proven registration and bring typed IDs back at each start.
        """
        monkeypatch.setenv("BOT_USER_IDS", "111")
        people = tmp_path / "people.toml"
        people.write_text("format = 2\n")

        code = main.main(_write_people_args(people))

        assert code == 1
        assert "[no-id-input]" in capsys.readouterr().err
        assert people.read_text() == "format = 2\n"

    def test_keeps_file_it_cannot_read(self, tmp_path, capsys, monkeypatch):
        """A people file whose TOML a hand edit broke is never replaced.

        Such a file may hold proven registrations, which a replacement
        would wipe with no line in the log.
        """
        monkeypatch.setenv("BOT_USER_IDS", "111")
        people = tmp_path / "people.toml"
        people.write_text("format = 2\n[bot\n")

        code = main.main(_write_people_args(people))

        assert code == 1
        assert "[no-id-input]" in capsys.readouterr().err
        assert people.read_text() == "format = 2\n[bot\n"

    def test_refusal_names_item_not_value(self, tmp_path, capsys, monkeypatch):
        """The refusal line names the item's place, never its value.

        A mistyped variable name, such as the bot token's, would
        otherwise put the token in the container's log.
        """
        monkeypatch.setenv("BOT_USER_IDS", "111,sk-secret-token")

        code = main.main(_write_people_args(tmp_path / "people.toml"))

        err = capsys.readouterr().err
        assert code == 1
        assert "item 2" in err
        assert "sk-secret-token" not in err


class TestInit:
    """The command that writes an app's files for a chat app."""

    def test_init_default_files_pass_check(self, tmp_path, capsys):
        """``init``'s files pass a later check that names no install file.

        The how-to runs init once and check after it, so files that only
        init could find would make every admin's first check fail.
        """
        app_dir = tmp_path / "notes-app"

        code = main.main(_init_args(app_dir))

        assert code == 0
        capsys.readouterr()

        code = main.main(["app-provider", "check", str(app_dir)])
        captured = capsys.readouterr()

        assert code == 0
        assert captured.err == ""
        assert "no problems found" in captured.out

    def test_init_keeps_existing_people_file(self, tmp_path):
        """``init`` leaves an existing people.toml byte for byte unchanged.

        The host's other apps list their people there, so overwriting the
        file would drop every person but the one admin, unasked.
        """
        home_people = tmp_path / ".config/neurokit/people.toml"
        home_people.parent.mkdir(parents=True)
        existing = (
            'format = 1\n\n[[people]]\nname = "first-admin"\nrole = "admin"\n'
            'ids = ["discord:999"]\n'
        ).encode()
        home_people.write_bytes(existing)
        app_dir = tmp_path / "notes-app"
        app_dir.mkdir()

        code = main.main(_init_args(app_dir))

        assert code == 0
        assert home_people.read_bytes() == existing

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("2bad-app", id="leading-digit"),
            pytest.param("notes-app\n", id="newline"),
        ],
    )
    def test_init_refuses_bad_name_writing_nothing(
        self, name, tmp_path, capsys
    ):
        """``init`` refuses a folder whose name is not a valid app name.

        The default install path uses the name, so a bad name strands
        files check cannot find, and a late refusal leaves a half setup.
        A pattern ending in $ would accept a trailing newline.
        """
        app_dir = tmp_path / name
        app_dir.mkdir()

        code = main.main(_init_args(app_dir))
        captured = capsys.readouterr()

        assert code == 1
        assert "app name" in captured.err
        assert not (app_dir / "app.toml").exists()
        assert not (tmp_path / ".config").exists()

    @pytest.mark.parametrize(
        "where",
        [
            pytest.param("notes-app/app.toml", id="app-toml-exists"),
            pytest.param(
                ".config/neurokit-apps/notes-app/install.toml",
                id="install-toml-exists",
            ),
        ],
    )
    def test_init_refuses_existing_files_writing_nothing(
        self, where, tmp_path, capsys
    ):
        """An existing app.toml or install.toml stops init before any write.

        Re-running init after a failed attempt must not overwrite the
        setup it finds, so the admin deletes the named file on purpose to
        start over.
        """
        app_toml = tmp_path / "notes-app/app.toml"
        install = tmp_path / ".config/neurokit-apps/notes-app/install.toml"
        target = tmp_path / where
        other = install if target == app_toml else app_toml
        original = b'format = 1\nname = "keep-me"\n'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(original)

        code = main.main(_init_args(tmp_path / "notes-app"))
        captured = capsys.readouterr()

        assert code == 1
        assert where in captured.err
        assert target.read_bytes() == original
        assert not other.exists()
        assert not (tmp_path / ".config/neurokit/people.toml").exists()

    @pytest.mark.parametrize(
        "flag, overrides",
        [
            pytest.param(
                "--chat-app", {"chat_app": "telegram"}, id="unsupported-app"
            ),
            pytest.param("--admin-id", {"admin_id": ""}, id="empty-admin-id"),
            pytest.param(
                "--admin-id", {"admin_id": "1 1"}, id="spaced-admin-id"
            ),
            pytest.param(
                "--admin-id", {"admin_id": "\udcff"}, id="surrogate-admin-id"
            ),
            pytest.param("--channel", {"channels": [""]}, id="empty-channel"),
            pytest.param(
                "--channel", {"channels": ["\udcff"]}, id="surrogate-channel"
            ),
        ],
    )
    def test_init_refuses_bad_flag_writing_nothing(
        self, flag, overrides, tmp_path, capsys
    ):
        """A flag value no bot could use stops init before any write.

        A half-written setup whose bot cannot sign in costs the admin a
        rerun and a cleanup, so init checks every value first and names
        the flag it refused. A lone surrogate would otherwise fail
        halfway through a write.
        """
        app_dir = tmp_path / "notes-app"
        app_dir.mkdir()

        code = main.main(_init_args(app_dir, **overrides))
        captured = capsys.readouterr()

        assert code == 1
        assert flag in captured.err
        assert not (app_dir / "app.toml").exists()
        install = tmp_path / ".config/neurokit-apps/notes-app/install.toml"
        assert not install.exists()
        assert not (tmp_path / ".config/neurokit/people.toml").exists()

    @pytest.mark.parametrize(
        "token_env",
        [
            pytest.param("T\n", id="newline"),
            pytest.param("MTE4.Gx7-pasted.token", id="pasted-token"),
        ],
    )
    def test_init_refuses_without_echoing_token_env(
        self, token_env, tmp_path, capsys
    ):
        """A bad --token-env value is refused, and its text is not printed.

        The value may itself be a pasted bot token, and init's output can
        land in a terminal log or CI output.
        """
        app_dir = tmp_path / "notes-app"

        code = main.main(_init_args(app_dir, token_env=token_env))
        captured = capsys.readouterr()

        assert code == 1
        assert "--token-env" in captured.err
        assert token_env not in captured.out + captured.err

    def test_init_unset_token_writes_then_fails(
        self, tmp_path, capsys, monkeypatch
    ):
        """``init`` ends with check's exit code, so an unset variable exits 1.

        Every written file is valid, so init must write them all and
        still exit 1 with the line naming the variable: what the admin
        fixes is the shell, not a file.
        """
        monkeypatch.delenv("UNSET_BOT_TOKEN", raising=False)

        code = main.main(
            _init_args(tmp_path / "notes-app", token_env="UNSET_BOT_TOKEN")
        )
        captured = capsys.readouterr()

        assert code == 1
        assert "UNSET_BOT_TOKEN is unset or empty" in captured.err
        assert (tmp_path / "notes-app/app.toml").exists()
        install = tmp_path / ".config/neurokit-apps/notes-app/install.toml"
        assert install.exists()
        assert (tmp_path / ".config/neurokit/people.toml").exists()

    def test_init_writes_install_file_at_flag(self, tmp_path):
        """--install places install.toml at the named file.

        An admin who keeps install files outside ``~/.config`` would
        otherwise find the file in a folder they never named.
        """
        app_dir = tmp_path / "notes-app"
        install = tmp_path / "chosen-install.toml"

        code = main.main(_init_args(app_dir, install=install))

        assert code == 0
        assert install.exists()
        assert not (tmp_path / ".config/neurokit-apps").exists()

    def test_init_round_trips_channels_with_escapes(self, tmp_path):
        """Channels with a quote and a backslash load as typed.

        TOML refuses both of these raw, and check reads the same file back,
        so one written wrongly would refuse an admin's own setup.
        """
        install = tmp_path / "install.toml"
        channels = ["9002", 'a"b', "c\\d"]

        code = main.main(
            _init_args(
                tmp_path / "notes-app", channels=channels, install=install
            )
        )
        config = load_install_config(install)

        assert code == 0
        assert config.gateway.chat_apps["discord"].channels == frozenset(
            channels
        )

    def test_init_dot_names_app_after_folder(self, tmp_path, monkeypatch):
        """``init .`` names the app after the real folder, not after the dot.

        The default install path is built from that name, so a name of
        "." would store install.toml where no check ever reads.
        """
        app_dir = tmp_path / "notes-app"
        app_dir.mkdir()
        monkeypatch.chdir(app_dir)

        code = main.main(_init_args("."))

        assert code == 0
        assert (app_dir / "app.toml").exists()
        assert (
            tmp_path / ".config/neurokit-apps/notes-app/install.toml"
        ).exists()

    def test_init_failure_removes_only_new_files(self, tmp_path, capsys):
        """A failed third write removes only the files this run made.

        The third write, people.toml, fails because a plain file sits where
        its folder goes. A left-over app.toml would make a rerun refuse
        forever, and removing what the admin already had would lose it.
        """
        config = tmp_path / ".config"
        config.mkdir()
        blocker = config / "neurokit"
        blocker.write_text("a file, where a folder must go")
        app_dir = tmp_path / "notes-app"

        code = main.main(_init_args(app_dir))
        captured = capsys.readouterr()

        assert code == 1
        assert str(blocker / "people.toml") in captured.err
        assert not app_dir.exists()
        assert not (config / "neurokit-apps").exists()
        assert config.is_dir()
        assert blocker.read_text() == "a file, where a folder must go"

    def test_app_check_refuses_unset_server_variables(
        self, tmp_path, capsys, monkeypatch
    ):
        """A server entry's unset or empty URL or token variable is refused.

        The app could not reach the tool's MCP server, so every call to it
        would fail in chat with no word of why.
        """
        monkeypatch.delenv("NEVER_SET_SERVER_URL", raising=False)
        monkeypatch.setenv("EMPTY_SERVER_TOKEN", "")
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "app.toml").write_text(
            """format = 1
name = "server-app"
instructions = "Fetches pages."

[[tools]]
server_url_env = "NEVER_SET_SERVER_URL"
server_token_env = "EMPTY_SERVER_TOKEN"
tools_file = "fetch.tools.json"
"""
        )
        install = _write_install(tmp_path)

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 1
        assert err.count("\n") == 2
        assert "tools.0: NEVER_SET_SERVER_URL is unset or empty" in err
        assert "tools.0: EMPTY_SERVER_TOKEN is unset or empty" in err


class TestAppProviderUsage:
    """The app-provider command's help and usage mistakes."""

    def test_app_provider_without_subcommand_exits_two(self, capsys):
        """Without a subcommand, app-provider exits 2 with the usage line.

        A usage mistake exits 2, not the 1 of a refusal, so a script can
        tell them apart, and the usage line on stderr shows the admin the flags.
        """
        assert main.main(["app-provider"]) == 2

        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("usage: neurokit app-provider check")
