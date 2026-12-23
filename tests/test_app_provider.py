"""Tests for ``neurokit init`` and ``neurokit gateway start``.

Each test runs with its temporary folder as its home folder, so no test
reads the admin's own files. The check tests write their own install.toml
and people.toml there and stop at start's refusal; the init tests let
init write its files.
"""

import json
from pathlib import Path

import pytest

from neurokit.app.config import load_install_config
from neurokit.cli import commands, main
from neurokit.tools import build_tools_file, load_tool

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_HOMESERVER = "https://matrix.example.org"
# A Matrix access token pasted into the wrong flag.
_PASTED_TOKEN = "pasted.access.token"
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


def _write_server_app(folder: Path, monkeypatch, *tools: str) -> Path:
    """Writes an app whose named sample tools each run on an MCP server.

    Args:
        folder: The folder that gets the new ``app`` folder.
        monkeypatch: Sets the server's URL and token variables.
        tools: Sample tool names, such as ``fetch``.

    Returns:
        The app folder, with app.toml and one tools file per tool.
    """
    monkeypatch.setenv("SAMPLE_SERVER_URL", "http://tool-server:8000/mcp")
    monkeypatch.setenv("SAMPLE_SERVER_TOKEN", "server-token")
    app_dir = folder / "app"
    app_dir.mkdir()
    app_toml = 'format = 1\nname = "server-app"\ninstructions = "Pages."\n'
    for name in tools:
        module = _SAMPLE_APP.parent / "sample_tools" / f"{name}.py"
        tools_file = build_tools_file(load_tool(module))
        (app_dir / f"{name}.tools.json").write_text(json.dumps(tools_file))
        app_toml += (
            '\n[[tools]]\nserver_url_env = "SAMPLE_SERVER_URL"\n'
            'server_token_env = "SAMPLE_SERVER_TOKEN"\n'
            f'tools_file = "{name}.tools.json"\n'
        )
    (app_dir / "app.toml").write_text(app_toml)
    return app_dir


def _run_check(app_dir: Path, install: Path, capsys) -> tuple[int, str, str]:
    """Runs neurokit gateway start; returns code, stdout and stderr.

    Each caller's setup has a refusal, so start never runs the gateway.
    """
    code = main.main(
        ["gateway", "start", str(app_dir), "--install", str(install)]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _init_args(
    app_dir: Path | str,
    *,
    chat_app: str = "discord",
    token_env: str = "SAMPLE_BOT_TOKEN",
    install: Path | None = None,
    homeserver: str | None = None,
    bot_id: str | None = None,
) -> list[str]:
    """The arguments of a good init run, with any one value replaced."""
    args = [
        "init",
        str(app_dir),
        "--chat-app",
        chat_app,
        "--token-env",
        token_env,
    ]
    if install is not None:
        args += ["--install", str(install)]
    if homeserver is not None:
        args += ["--homeserver", homeserver]
    if bot_id is not None:
        args += ["--bot-id", bot_id]
    return args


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
        assert err.startswith("neurokit gateway start: ")
        assert err.count("\n") == 1
        assert "chat app telegram has no entry" in err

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
        app_dir = _write_server_app(tmp_path, monkeypatch, "fetch")
        install = _write_install(tmp_path)

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 1
        assert err == (
            f"neurokit gateway start: {install}: tool_output_dirs: fetch"
            " returns files but has no output folder, so its files cannot"
            " reach the chat\n"
        )

    def test_check_refuses_misspelt_call_limit_tool(
        self, tmp_path, capsys, monkeypatch
    ):
        """A tool_call_seconds name with no server tool is refused by name.

        A misspelt name would leave the real tool at 120 seconds, and the
        admin would learn it only when a long call fails in chat. The
        right name beside it is not refused.
        """
        app_dir = _write_server_app(tmp_path, monkeypatch, "fetch")
        install = _write_install(tmp_path)
        with install.open("a") as file:
            file.write(
                '\n[tool_output_dirs]\nfetch = "out"\n'
                "\n[tool_call_seconds]\nfetch = 600\nfecth = 600\n"
            )

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 1
        assert err == (
            f"neurokit gateway start: {install}: tool_call_seconds: fecth is"
            " not a tool on the app's MCP servers, so its limit is unused\n"
        )

    def test_check_refuses_in_process_tool_limit(self, tmp_path, capsys):
        """A tool_call_seconds name of an in-process tool is refused by name.

        Only a call to an MCP server has this limit, so the entry would
        change nothing while the admin believes the tool has longer.
        """
        install = _write_install(tmp_path)
        with install.open("a") as file:
            file.write("\n[tool_call_seconds]\nnotes = 600\n")

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err == (
            f"neurokit gateway start: {install}: tool_call_seconds: notes is"
            " not a tool on the app's MCP servers, so its limit is unused\n"
        )

    def test_check_refuses_call_limit_over_maximum(
        self, tmp_path, capsys, monkeypatch
    ):
        """A tool_call_seconds limit over 1800 seconds is refused, with why.

        Hermes can end a chat turn after 30 minutes, so a longer call
        could fail in chat with no error from NeuroKit. The limit of
        exactly 1800 beside it is not refused.
        """
        app_dir = _write_server_app(tmp_path, monkeypatch, "fetch", "notes")
        install = _write_install(tmp_path)
        with install.open("a") as file:
            file.write(
                '\n[tool_output_dirs]\nfetch = "out"\n'
                "\n[tool_call_seconds]\nfetch = 1800\nnotes = 1801\n"
            )

        code, out, err = _run_check(app_dir, install, capsys)

        assert code == 1
        assert err == (
            f"neurokit gateway start: {install}: tool_call_seconds: notes is"
            " 1801 seconds, over the 1800-second limit; Hermes can end a"
            " chat turn after 30 minutes, so a longer call can fail with no"
            " error\n"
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

    def test_check_app_refuses_bad_mention_variable(
        self, tmp_path, capsys, monkeypatch
    ):
        """A mention variable that is not true or false is refused, by name.

        A typo such as "ture" would otherwise silently keep or drop the
        mention rule. The value stays out of the line, since a mistyped
        name could point at a secret.
        """
        monkeypatch.setenv("SAMPLE_ANSWER", "sk-secret")
        install = _write_install(tmp_path)
        install.write_text(
            install.read_text()
            + '\n[gateway]\nanswer_without_mention_env = "SAMPLE_ANSWER"\n'
        )

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "SAMPLE_ANSWER must be true or false" in err
        assert "sk-secret" not in err

    def test_check_app_refuses_matrix_without_homeserver(
        self, tmp_path, capsys
    ):
        """A matrix table with no homeserver is refused, by key.

        Hermes reads the homeserver only from .env, so a bot started
        without it never reaches Matrix and the admin sees a silent bot.
        """
        install = _write_install(
            tmp_path,
            people=_PEOPLE.replace("discord:111", "matrix:@ana:example.org"),
            chat_app="matrix",
        )
        install.write_text(install.read_text() + 'bot_id = "@n:example.org"\n')

        code, out, err = _run_check(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert "chat app matrix: homeserver is not set" in err


class TestInit:
    """The command that writes an app's files for a chat app."""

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
            pytest.param(
                "--bot-id",
                {"chat_app": "matrix", "homeserver": _HOMESERVER},
                id="matrix-without-bot-id",
            ),
            pytest.param(
                "--homeserver",
                {
                    "chat_app": "matrix",
                    "homeserver": "matrix.example.org",
                    "bot_id": "@notes:example.org",
                },
                id="homeserver-without-scheme",
            ),
            pytest.param(
                "--bot-id",
                {
                    "chat_app": "matrix",
                    "homeserver": _HOMESERVER,
                    "bot_id": "notes:example.org",
                },
                id="bot-id-without-at",
            ),
        ],
    )
    def test_init_refuses_bad_flag_writing_nothing(
        self, flag, overrides, tmp_path, capsys
    ):
        """A flag value no bot could use stops init before any write.

        A half-written setup whose bot cannot sign in costs the admin a
        rerun and a cleanup, so init checks every value first and names
        the flag it refused.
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

    @pytest.mark.parametrize(
        "flag, overrides",
        [
            pytest.param(
                "--homeserver", {"homeserver": _PASTED_TOKEN}, id="homeserver"
            ),
            pytest.param("--bot-id", {"bot_id": _PASTED_TOKEN}, id="bot-id"),
        ],
    )
    def test_init_refuses_without_echoing_matrix_flags(
        self, flag, overrides, tmp_path, capsys
    ):
        """A bad --homeserver or --bot-id is refused without its text.

        A pasted access token can land in either flag, and init's output
        can land in a terminal log or CI output.
        """
        flags = {"homeserver": _HOMESERVER, "bot_id": "@notes:example.org"}
        app_dir = tmp_path / "notes-app"

        code = main.main(
            _init_args(app_dir, chat_app="matrix", **(flags | overrides))
        )
        captured = capsys.readouterr()

        assert code == 1
        assert flag in captured.err
        assert _PASTED_TOKEN not in captured.out + captured.err

    def test_init_prints_auth_steps_without_check(
        self, tmp_path, capsys, monkeypatch
    ):
        """``init`` skips the check, writes no people file, names auth steps.

        A new app has no channels or admin yet, so a check here would
        always fail; the unset token shows that none runs. The auth
        commands write the people file, so the admin needs them next.
        """
        monkeypatch.delenv("UNSET_BOT_TOKEN", raising=False)

        code = main.main(
            _init_args(tmp_path / "notes-app", token_env="UNSET_BOT_TOKEN")
        )
        captured = capsys.readouterr()

        assert code == 0
        assert "neurokit auth admin <person>" in captured.out
        assert (tmp_path / "notes-app/app.toml").exists()
        install = tmp_path / ".config/neurokit-apps/notes-app/install.toml"
        assert load_install_config(install).people.name == "people.toml"
        assert not (tmp_path / ".config/neurokit/people.toml").exists()

    def test_init_writes_matrix_settings_to_install(self, tmp_path):
        """``init`` writes --homeserver and --bot-id into the matrix table.

        start refuses a matrix table without them, and Hermes needs both
        to sign in, so an init that dropped one would leave an app that
        never starts.
        """
        install = tmp_path / "install.toml"
        args = _init_args(
            tmp_path / "notes-app",
            chat_app="matrix",
            install=install,
            homeserver=_HOMESERVER,
            bot_id="@notes:example.org",
        )

        code = main.main(args)

        assert code == 0
        matrix = load_install_config(install).gateway.chat_apps["matrix"]
        assert matrix.homeserver == _HOMESERVER
        assert matrix.bot_id == "@notes:example.org"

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
        """A failed second write removes only the files this run made.

        The second write, install.toml, fails because a plain file sits
        where its folder goes. A left-over app.toml would make a rerun
        refuse forever, and removing what the admin already had would lose
        it.
        """
        config = tmp_path / ".config"
        config.mkdir()
        blocker = config / "neurokit-apps"
        blocker.write_text("a file, where a folder must go")
        app_dir = tmp_path / "notes-app"

        code = main.main(_init_args(app_dir))
        captured = capsys.readouterr()

        assert code == 1
        assert str(blocker / "notes-app") in captured.err
        assert not app_dir.exists()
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


class TestAppProviderWords:
    """The 1.x app-provider words, which 2.0 replaced."""

    def test_app_provider_init_names_its_replacement(self, capsys):
        """``app-provider init`` exits 2 and names ``neurokit init``.

        A 1.x setup script that still runs it then fails with the new
        command in its output, not with a bare usage line.
        """
        assert main.main(["app-provider", "init"]) == 2

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "replacement: neurokit init" in captured.err

    def test_app_provider_start_runs_gateway_start(self, capsys):
        """The hidden ``app-provider start`` still runs ``gateway start``.

        1.x images start with these words. No other test reaches the
        gateway's start module through them, so a stale import there
        would stop every such image at start.
        """
        code = main.main(["app-provider", "start", "--help"])

        assert code == 0
        usage = commands.GATEWAY_START_USAGE + "\n"
        assert capsys.readouterr().out == usage
