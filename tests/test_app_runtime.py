"""Tests for ``neurokit gateway start`` on the sample app.

A fake ``hermes`` program, first on PATH, stands in for Hermes's
gateway. It writes its arguments and environment to child.json in its
HERMES_HOME, then exits with the code its test gives. A negative code
kills it with that signal, as a crash would.
"""

import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from neurokit.cli import main
from neurokit.gateway.profile import (
    CHAT_APP_BLOCKS,
    CHAT_APPS,
    ChatApp,
    ChatAppBlock,
)
from neurokit.tools import build_tools_file, load_tool

_SAMPLE_APP = Path(__file__).parent / "sample-app"
_NOTES_TOOLS = _SAMPLE_APP.parent / "sample_tools" / "notes.tools.json"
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
_PEOPLE_FORMAT_2 = """format = 2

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
role = "admin"
id = "111"
shown_name = "ananame"
registered = 2026-12-04T19:05:40Z
place = "444"

[[people]]
name = "sam"
role = "user"
id = "222"
shown_name = "samname"
registered = 2026-12-04T19:09:12Z
place = "444"
"""
_INSTALL = """format = 1
people = "people.toml"
data_dir = "data"
model = "sample-model"

[gateway.chat_apps.discord]
token_env = "SAMPLE_BOT_TOKEN"
"""
_MATRIX_INSTALL = """format = 1
people = "people.toml"
data_dir = "data"
model = "sample-model"

[gateway.chat_apps.matrix]
token_env = "SAMPLE_BOT_TOKEN"
homeserver = "https://matrix.example.org"
bot_id = "@notes:example.org"
channels = ["!room:example.org"]
"""
_MATRIX_PEOPLE = _PEOPLE.replace(
    "discord:111", "matrix:@ana:example.org"
).replace("discord:222", "matrix:@sam:example.org")
# _INSTALL with the model's name in the variable SAMPLE_MODEL.
_MODEL_ENV_INSTALL = _INSTALL.replace(
    'model = "sample-model"', 'model_env = "SAMPLE_MODEL"'
)
_FAKE_HERMES = """#!PYTHON
import json, os, signal, sys, time

home = os.environ["HERMES_HOME"]
with open(os.path.join(home, "child.json"), "w") as file:
    json.dump({"argv": sys.argv[1:], "env": dict(os.environ)}, file)
if WAIT_FOR_SIGTERM:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))
    open(os.path.join(home, "ready"), "w").close()
    time.sleep(10)
if EXIT_CODE < 0:
    os.kill(os.getpid(), -EXIT_CODE)
sys.exit(EXIT_CODE)
"""


def _write_fake_hermes(
    folder: Path, *, exit_code: int = 0, wait_for_sigterm: bool = False
) -> None:
    """Writes the fake hermes into folder/bin.

    With wait_for_sigterm it exits 3 on SIGTERM.
    """
    script = (
        _FAKE_HERMES.replace("PYTHON", sys.executable)
        .replace("WAIT_FOR_SIGTERM", str(wait_for_sigterm))
        .replace("EXIT_CODE", str(exit_code))
    )
    hermes = folder / "bin" / "hermes"
    hermes.write_text(script)
    hermes.chmod(0o755)


def _write_install(folder: Path) -> Path:
    """Writes people.toml and an install.toml naming it; returns the latter."""
    (folder / "people.toml").write_text(_PEOPLE)
    install = folder / "install.toml"
    install.write_text(_INSTALL)
    return install


def _add_other_chat_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, second_id: str
) -> None:
    """Sets up a chat app that has table entries and no Discord settings."""
    monkeypatch.setitem(
        CHAT_APPS,
        "otherchat",
        ChatApp(
            name="otherchat",
            allow_list_env="OTHER_ALLOWED_USERS",
            home_channel_env="OTHER_HOME_CHANNEL",
            admin_keys=(),
            own_toolsets=(),
            max_file_bytes=1024,
            connected_pattern="otherchat is up",
        ),
    )
    monkeypatch.setitem(
        CHAT_APP_BLOCKS,
        "otherchat",
        ChatAppBlock(
            token_env="OTHER_BOT_TOKEN",
            config={},
            id_pattern="[a-z]+",
            places_key="allowed_channels",
        ),
    )
    _write_fake_hermes(tmp_path)
    (tmp_path / "install.toml").write_text(
        _INSTALL.replace("discord", "otherchat")
    )
    (tmp_path / "people.toml").write_text(
        _PEOPLE.replace("discord:111", "otherchat:bob").replace(
            "discord:222", f"otherchat:{second_id}"
        )
    )


def _write_server_app(
    tmp_path: Path, approve: str = "[]", tools_file: Path = _NOTES_TOOLS
) -> Path:
    """Writes an app whose tool, notes by default, runs behind a server.

    The server's URL and token come from TV_SERVER_URL and
    TV_SERVER_TOKEN.

    Args:
        tmp_path: The folder that gets the app folder.
        approve: app.toml's approve list, as TOML text.
        tools_file: The tool's tools file.

    Returns:
        The app folder.
    """
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "app.toml").write_text(
        'format = 1\nname = "tv-app"\ninstructions = "TV."\n'
        f"approve = {approve}\n\n[[tools]]\n"
        'server_url_env = "TV_SERVER_URL"\n'
        'server_token_env = "TV_SERVER_TOKEN"\n'
        f'tools_file = "{tools_file}"\n'
    )
    return app_dir


def _run_start(app_dir: Path, install: Path, capsys) -> tuple[int, str]:
    """Runs neurokit gateway start in process; returns code and stderr."""
    code = main.main(
        ["gateway", "start", str(app_dir), "--install", str(install)]
    )
    return code, capsys.readouterr().err


@pytest.fixture(autouse=True)
def _prepare_container_shell(tmp_path, monkeypatch) -> None:
    """A shell in the Hermes container, with the fake hermes on PATH."""
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.defpath}")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")


class TestStart:
    """What start writes and how it runs the gateway."""

    def test_start_writes_profile_for_discord(self, tmp_path, capsys):
        """The profile holds the Discord settings and a private .env.

        Without these settings the bot could use tools outside the app,
        answer messages that do not mention it, carry one person's facts
        or chat to another, or send host files.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config["tools"] == {"tool_search": {"enabled": "off"}}
        assert config["memory"] == {
            "memory_enabled": False,
            "user_profile_enabled": False,
        }
        assert config["group_sessions_per_user"] is True
        assert config["thread_sessions_per_user"] is True
        assert (profile / ".no-bundled-skills").is_file()
        assert config["agent"]["disabled_toolsets"] == [
            "memory",
            "session_search",
            "kanban",
            "discord",
            "discord_admin",
        ]
        assert config["gateway"] == {
            "strict": True,
            "trust_recent_files": False,
            "media_delivery_allow_dirs": [],
        }
        assert config["unauthorized_dm_behavior"] == "ignore"
        assert config["display"]["busy_input_mode"] == "queue"
        assert config["discord"] == {
            "require_mention": True,
            "thread_require_mention": True,
            "auto_thread": False,
        }
        extra = config["platforms"]["discord"]["extra"]
        assert extra["allow_admin_from"] == ["111"]
        assert extra["group_allow_admin_from"] == ["111"]
        assert extra["history_backfill"] is False
        assert config["plugins"]["enabled"] == ["neurokit_gateway"]
        assert config["platform_toolsets"] == {
            "discord": ["skills", "neurokit-sample-app"]
        }
        lines = (profile / ".env").read_text().splitlines()
        assert "DISCORD_ALLOWED_USERS=111,222" in lines
        assert "DISCORD_BOT_TOKEN=sample-token" in lines

    def test_start_writes_profile_for_matrix(self, tmp_path, capsys):
        """The Matrix profile limits the rooms and requires encryption.

        Without allowed_rooms the bot answers in every room it is in, and
        without the encryption mode the gateway could run without
        encryption and read nothing in an encrypted room. Hermes reads the
        homeserver and the bot ID only from .env.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_MATRIX_INSTALL)
        (tmp_path / "people.toml").write_text(_MATRIX_PEOPLE)
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config["matrix"] == {
            "require_mention": True,
            "auto_thread": False,
            "allowed_rooms": ["!room:example.org"],
        }
        extra = config["platforms"]["matrix"]["extra"]
        assert extra["thread_require_mention"] is True
        assert extra["allow_admin_from"] == ["@ana:example.org"]
        lines = (profile / ".env").read_text().splitlines()
        assert "MATRIX_ACCESS_TOKEN=sample-token" in lines
        assert "MATRIX_HOMESERVER=https://matrix.example.org" in lines
        assert "MATRIX_USER_ID=@notes:example.org" in lines
        assert "MATRIX_E2EE_MODE=required" in lines
        assert "MATRIX_HOME_ROOM=!room:example.org" in lines
        assert (
            "MATRIX_ALLOWED_USERS=@ana:example.org,@sam:example.org" in lines
        )

    @pytest.mark.parametrize(
        (
            "install_text",
            "people_text",
            "chat_app",
            "value",
            "require_mention",
        ),
        [
            pytest.param(
                _INSTALL, _PEOPLE, "discord", "true", False, id="discord-true"
            ),
            pytest.param(
                _MATRIX_INSTALL,
                _MATRIX_PEOPLE,
                "matrix",
                "True",
                False,
                id="matrix-true",
            ),
            pytest.param(
                _INSTALL, _PEOPLE, "discord", "false", True, id="discord-false"
            ),
            pytest.param(
                _INSTALL, _PEOPLE, "discord", None, True, id="discord-unset"
            ),
        ],
    )
    def test_mention_variable_sets_require_mention(
        self,
        tmp_path,
        capsys,
        monkeypatch,
        install_text,
        people_text,
        chat_app,
        value,
        require_mention,
    ):
        """The named variable drops each chat app's mention rule when true.

        Without it, people in a channel or in a Matrix room larger than a DM
        must mention the bot in every message. An unset variable keeps the
        mention rule.
        """
        if value is None:
            monkeypatch.delenv("SAMPLE_ANSWER", raising=False)
        else:
            monkeypatch.setenv("SAMPLE_ANSWER", value)
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(
            install_text
            + '\n[gateway]\nanswer_without_mention_env = "SAMPLE_ANSWER"\n'
        )
        (tmp_path / "people.toml").write_text(people_text)
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config[chat_app]["require_mention"] is require_mention

    @pytest.mark.parametrize(
        ("gateway_text", "session_reset"),
        [
            pytest.param(
                "",
                {
                    "mode": "both",
                    "idle_minutes": 1440,
                    "at_hour": 4,
                    "notify": False,
                },
                id="default",
            ),
            pytest.param(
                "session_idle_minutes = 90\n",
                {
                    "mode": "both",
                    "idle_minutes": 90,
                    "at_hour": 4,
                    "notify": False,
                },
                id="idle-minutes",
            ),
            pytest.param(
                "reset_sessions = false\n",
                {"mode": "none"},
                id="resets-off",
            ),
        ],
    )
    def test_start_writes_session_reset_from_install(
        self, tmp_path, capsys, gateway_text, session_reset
    ):
        """Start writes a silent session_reset block, or mode none if off.

        Hermes resets no chat by default, so one chat's history grows for
        weeks and slows the model. Its default notice tells chat users to
        edit config.yaml, which they cannot reach.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL + "\n[gateway]\n" + gateway_text)
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config["session_reset"] == session_reset

    def test_start_turns_off_hermes_setup_prompts(self, tmp_path, capsys):
        """Hermes gets a home channel and no profile offer.

        Without them the bot offers to build a profile of the user on its
        first message, and asks for /sethome at the start of each chat.
        NeuroKit keeps no user profile and runs no cron jobs that would
        report to a home channel.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL + 'channels = ["555", "444"]\n')
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config["onboarding"] == {"profile_build": "off"}
        lines = (profile / ".env").read_text().splitlines()
        assert "DISCORD_HOME_CHANNEL=444" in lines

    def test_start_turns_off_hermes_background_tasks(self, tmp_path, capsys):
        """The config turns off Hermes title generation and skill review.

        On a model server with one slot, each new chat's title request
        holds up the reply. Skill review after a reply tries to edit the
        app's skills, which the plugin blocks.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        profile = tmp_path / "data" / "hermes"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config = json.loads((profile / "config.yaml").read_text())
        assert config["auxiliary"] == {
            "title_generation": {"enabled": False},
            "background_review": {"enabled": False},
        }

    def test_start_leaves_new_command_unprompted(self, tmp_path, capsys):
        """A first start turns off the /new confirmation, in manual mode.

        A person who moves an app to NeuroKit would otherwise confirm /new
        in every chat, and approvals.mode must stay manual.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        config_path = tmp_path / "data" / "hermes" / "config.yaml"

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        assert json.loads(config_path.read_text())["approvals"] == {
            "mode": "manual",
            "destructive_slash_confirm": False,
        }

    @pytest.mark.parametrize(
        "saved_config",
        [
            pytest.param(
                '{"approvals": {"mode": "yolo",'
                ' "destructive_slash_confirm": true,'
                ' "mcp_reload_confirm": false}}',
                id="json",
            ),
            pytest.param(
                '{"approvals": {"mode": "yolo", "destructive_slash_confirm":'
                ' true,\nmcp_reload_confirm: false}, "display":'
                ' {"busy_input_mode": "queue"}}',
                id="hermes-always-edit",
            ),
        ],
    )
    def test_restart_keeps_answers_resets_manual_mode(
        self, tmp_path, capsys, saved_config
    ):
        """A restart keeps saved "always" answers and sets mode to manual.

        Hermes saves an "always" answer by editing the JSON file in place.
        It keeps the braces and adds the key without quotes, as in the
        second case. Losing the answer undoes the person's choice.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        config_path = tmp_path / "data" / "hermes" / "config.yaml"
        _run_start(_SAMPLE_APP, install, capsys)
        config_path.write_text(saved_config)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        assert json.loads(config_path.read_text())["approvals"] == {
            "mode": "manual",
            "destructive_slash_confirm": True,
            "mcp_reload_confirm": False,
        }

    def test_start_refuses_channel_with_line_break(self, tmp_path, capsys):
        """A channel ID with a line break is refused before .env is written.

        The home channel goes into .env, so a line break could add a line
        such as one that opens the bot to everyone.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(
            _INSTALL + 'channels = ["1\\nDISCORD_ALLOWED_USERS=*"]\n'
        )

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "discord: a channel holds a line break" in err
        assert not (tmp_path / "data" / "hermes" / ".env").exists()

    def test_start_refuses_multiline_bot_id(self, tmp_path, capsys):
        """A Matrix bot ID with a line break is refused before .env is written.

        start copies the bot ID into .env, so a line break could add a
        line such as one that opens the bot to everyone.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(
            _MATRIX_INSTALL.replace(
                '"@notes:example.org"',
                '"@notes:example.org\\nMATRIX_ALLOWED_USERS=*"',
            )
        )
        (tmp_path / "people.toml").write_text(_MATRIX_PEOPLE)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "matrix: bot_id holds a line break" in err
        assert not (tmp_path / "data" / "hermes" / ".env").exists()

    def test_start_resets_env_to_owner_only(self, tmp_path, capsys):
        """A second start makes .env private again after it was opened.

        .env holds the bot token, so a copy readable by all must not stay
        that way across a restart.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        env_file = tmp_path / "data" / "hermes" / ".env"
        _run_start(_SAMPLE_APP, install, capsys)
        env_file.chmod(0o644)

        _run_start(_SAMPLE_APP, install, capsys)

        assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    def test_start_succeeds_after_line_break_refusal(
        self, tmp_path, capsys, monkeypatch
    ):
        """A start refused for a bad token leaves the folder to the next.

        Otherwise the fixed start would call its own folder not a neurokit
        profile, and the admin might delete it by hand.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample\ntoken")
        refused, err = _run_start(_SAMPLE_APP, install, capsys)
        monkeypatch.setenv("SAMPLE_BOT_TOKEN", "sample-token")

        code, _ = _run_start(_SAMPLE_APP, install, capsys)

        assert refused == 1
        assert "holds a line break" in err
        assert code == 0

    def test_start_refuses_discord_id_not_digits(self, tmp_path, capsys):
        """A people.toml Discord ID such as "*" is refused, naming the person.

        Hermes reads "*" in the allow list as everyone, so a stranger
        could talk to the model.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        people = tmp_path / "people.toml"
        people.write_text(_PEOPLE.replace("discord:222", "discord:*"))

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "friend1: discord:* is not a valid discord user ID" in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_start_writes_chat_app_from_table(
        self, tmp_path, capsys, monkeypatch
    ):
        """A chat app with only table entries gets its .env, no Discord key.

        A new chat app is a table entry with no code change, so an ID rule
        or a Discord-only setting kept outside the table would break it.
        """
        _add_other_chat_app(tmp_path, monkeypatch, "amy")

        code, _ = _run_start(_SAMPLE_APP, tmp_path / "install.toml", capsys)

        profile = tmp_path / "data" / "hermes"
        env = (profile / ".env").read_text()
        assert code == 0
        assert "OTHER_BOT_TOKEN=sample-token" in env
        assert "OTHER_ALLOWED_USERS=amy,bob" in env
        assert "history_backfill" not in (profile / "config.yaml").read_text()

    def test_start_refuses_id_outside_table_pattern(
        self, tmp_path, capsys, monkeypatch
    ):
        """An ID that misses the chat app's table pattern is refused.

        Only the table entry says which IDs the chat app can have, so an
        ID rule kept in code would admit bad IDs for a new chat app.
        """
        _add_other_chat_app(tmp_path, monkeypatch, "111")

        code, err = _run_start(_SAMPLE_APP, tmp_path / "install.toml", capsys)

        assert code == 1
        assert "otherchat:111 is not a valid otherchat user ID" in err

    def test_start_adds_variable_channels_and_home(
        self, tmp_path, capsys, monkeypatch
    ):
        """Channels from channels_env join the listed ones in the profile.

        A container that sets its channel only in a variable would
        otherwise run a bot that answers in every channel, and Hermes
        would ask for /sethome, since the first channel is its home.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(
            _INSTALL + 'channels = ["666"]\nchannels_env = "SAMPLE_CHANNELS"\n'
        )
        monkeypatch.setenv("SAMPLE_CHANNELS", "555, 444")

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        profile = tmp_path / "data" / "hermes"
        config = json.loads((profile / "config.yaml").read_text())
        assert config["discord"]["allowed_channels"] == ["444", "555", "666"]
        lines = (profile / ".env").read_text().splitlines()
        assert "DISCORD_HOME_CHANNEL=444" in lines

    def test_start_uses_registered_people_and_places(self, tmp_path, capsys):
        """A format 2 file's people and places set the profile.

        The bot must answer only the people the operator registered, and
        only in their registered places, or a bot moved to a new server
        would keep answering in install.toml's old channels.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL + 'channels = ["666"]\n')
        (tmp_path / "people.toml").write_text(_PEOPLE_FORMAT_2)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        profile = tmp_path / "data" / "hermes"
        config = json.loads((profile / "config.yaml").read_text())
        assert config["discord"]["allowed_channels"] == ["444"]
        extra = config["platforms"]["discord"]["extra"]
        assert extra["allow_admin_from"] == ["111"]
        lines = (profile / ".env").read_text().splitlines()
        assert "DISCORD_ALLOWED_USERS=111,222" in lines
        assert "DISCORD_HOME_CHANNEL=444" in lines

    @pytest.mark.parametrize(
        ("people_text", "shown"),
        [
            pytest.param(
                _PEOPLE_FORMAT_2.replace('name = "ana"', 'name = "Ana"'),
                "people.0: ",
                id="bad-name",
            ),
            pytest.param(
                _PEOPLE_FORMAT_2.split("[[places]]")[0],
                "run neurokit auth place",
                id="no-places",
            ),
            pytest.param(
                _PEOPLE_FORMAT_2 + "color = 1\n",
                "people.1.color: ",
                id="unknown-field",
            ),
        ],
    )
    def test_start_refuses_bad_format_2_file(
        self, tmp_path, capsys, people_text, shown
    ):
        """A hand-edited format 2 file stops start with one refusal line.

        A traceback would not say which line of the file to fix, and a file
        with no places would let the bot answer in every channel.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        (tmp_path / "people.toml").write_text(people_text)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert shown in err
        assert err.count("\n") == 1
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_start_refuses_bad_channel_in_variable(
        self, tmp_path, capsys, monkeypatch
    ):
        """A channels_env item that is not a channel ID stops start unshown.

        Hermes reads "*" in its user allow list as everyone, so only real
        IDs may reach its channel list. The refusal names the item's place,
        so a mistyped variable never puts a secret in the log.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL + 'channels_env = "SAMPLE_CHANNELS"\n')
        monkeypatch.setenv("SAMPLE_CHANNELS", "444,*sk-secret")

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "SAMPLE_CHANNELS: item 2 is not a valid discord" in err
        assert "sk-secret" not in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_model_key_stays_out_of_config(
        self, tmp_path, capsys, monkeypatch
    ):
        """The model's URL and key go to the private .env, not config.yaml.

        config.yaml keeps the default file mode, so a key written there
        could be read by other users of the host.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(
            'format = 1\npeople = "people.toml"\ndata_dir = "data"\n'
            'model = "sample-model"\nmodel_url_env = "SAMPLE_MODEL_URL"\n\n'
            '[gateway]\nmodel_key_env = "SAMPLE_MODEL_KEY"\n\n'
            '[gateway.chat_apps.discord]\ntoken_env = "SAMPLE_BOT_TOKEN"\n'
        )
        monkeypatch.setenv("SAMPLE_MODEL_URL", "http://model.test/v1")
        monkeypatch.setenv("SAMPLE_MODEL_KEY", "sample-key")

        _run_start(_SAMPLE_APP, install, capsys)

        profile = tmp_path / "data" / "hermes"
        config_text = (profile / "config.yaml").read_text()
        assert json.loads(config_text)["model"] == {
            "default": "sample-model",
            "provider": "custom",
            "base_url": "${SAMPLE_MODEL_URL}",
            "api_key": "${SAMPLE_MODEL_KEY}",
        }
        assert "sample-key" not in config_text
        lines = (profile / ".env").read_text().splitlines()
        assert "SAMPLE_MODEL_KEY=sample-key" in lines
        assert "SAMPLE_MODEL_URL=http://model.test/v1" in lines

    @pytest.mark.parametrize(
        ("install_text", "model_table"),
        [
            pytest.param(
                _MODEL_ENV_INSTALL,
                {"default": "vendor/env-model", "provider": "auto"},
                id="built-in-provider",
            ),
            pytest.param(
                _MODEL_ENV_INSTALL.replace(
                    'model_env = "SAMPLE_MODEL"\n',
                    'model_env = "SAMPLE_MODEL"\n'
                    'model_url_env = "SAMPLE_MODEL_URL"\n',
                ),
                {
                    "default": "vendor/env-model",
                    "provider": "custom",
                    "base_url": "${SAMPLE_MODEL_URL}",
                },
                id="custom-endpoint",
            ),
        ],
    )
    def test_model_env_stripped_value_becomes_model(
        self, tmp_path, capsys, monkeypatch, install_text, model_table
    ):
        """The variable model_env names gives config.yaml its model name.

        A host that keeps the name in its settings file, not install.toml,
        would otherwise get a profile with no model, with a built-in
        provider or a custom endpoint. Spaces around the value, which a
        settings file can leave, are dropped.
        """
        monkeypatch.setenv("SAMPLE_MODEL", " vendor/env-model ")
        monkeypatch.setenv("SAMPLE_MODEL_URL", "http://model.test/v1")
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(install_text)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert (code, err) == (0, "")
        config_file = tmp_path / "data" / "hermes" / "config.yaml"
        assert json.loads(config_file.read_text())["model"] == model_table

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(None, id="unset"),
            pytest.param("", id="empty"),
            pytest.param("   ", id="blank"),
        ],
    )
    def test_refuses_unset_or_blank_model_variable(
        self, tmp_path, capsys, monkeypatch, value
    ):
        """An unset, empty or blank model_env variable stops start.

        Without the check, start would write a profile with no model name,
        or an empty one. The line names the field and the variable, so the
        admin knows what to set.
        """
        monkeypatch.delenv("SAMPLE_MODEL", raising=False)
        if value is not None:
            monkeypatch.setenv("SAMPLE_MODEL", value)
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_MODEL_ENV_INSTALL)

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert f"{install}: model_env: SAMPLE_MODEL is unset or empty" in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_start_refuses_install_without_model(self, tmp_path, capsys):
        """A file with neither model nor model_env stops start.

        Without the check, start would write a profile whose model is null.
        The line names both fields, so the admin knows either one fixes it.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL.replace('model = "sample-model"\n', ""))

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert f"{install}: model is not set; set model or model_env" in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_gateway_gets_only_named_variables(
        self, tmp_path, capsys, monkeypatch
    ):
        """The gateway sees four variables, not the admin's whole shell.

        A variable such as DISCORD_ALLOW_ALL_USERS would open the bot to
        everyone, so nothing passes that start does not name.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        monkeypatch.setenv("DISCORD_ALLOW_ALL_USERS", "1")
        monkeypatch.setenv("LANG", "C.UTF-8")

        _run_start(_SAMPLE_APP, install, capsys)

        child_file = tmp_path / "data" / "hermes" / "child.json"
        child = json.loads(child_file.read_text())
        assert set(child["env"]) == {"PATH", "HOME", "LANG", "HERMES_HOME"}

    @pytest.mark.parametrize(
        ("gateway_code", "start_code"),
        [
            pytest.param(7, 7, id="exit-7"),
            pytest.param(-9, 137, id="killed"),
        ],
    )
    def test_start_exits_with_gateway_exit_code(
        self, tmp_path, capsys, gateway_code, start_code
    ):
        """``start`` exits with the gateway's code, so a supervisor sees it.

        The container restarts or reports a gateway that failed only when
        start does not hide its exit code; a kill by signal N gives 128 + N.
        """
        _write_fake_hermes(tmp_path, exit_code=gateway_code)
        install = _write_install(tmp_path)

        code, _ = _run_start(_SAMPLE_APP, install, capsys)

        assert code == start_code

    def test_start_forwards_sigterm_to_gateway(self, tmp_path):
        """A SIGTERM to start reaches the gateway, which then exits.

        A container stop sends SIGTERM to start only; without forwarding,
        the gateway would be killed later with no chance to close cleanly.
        """
        _write_fake_hermes(tmp_path, wait_for_sigterm=True)
        install = _write_install(tmp_path)
        ready = tmp_path / "data" / "hermes" / "ready"
        args = ["gateway", "start", str(_SAMPLE_APP), "--install"]
        start = subprocess.Popen(
            [sys.executable, "-m", "neurokit.cli", *args, str(install)]
        )
        try:
            # Wait until the gateway has set its SIGTERM handler.
            deadline = time.monotonic() + 10
            while not ready.exists() and time.monotonic() < deadline:
                time.sleep(0.05)

            start.send_signal(signal.SIGTERM)

            assert start.wait(timeout=10) == 3
        finally:
            start.kill()

    def test_start_refuses_approve_name_not_command(self, tmp_path, capsys):
        """An approve name that is no command is refused with one line.

        A typo such as clear-notes for clear_notes would otherwise let the
        command run with no approval message.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        tools_dir = _SAMPLE_APP.parent / "sample_tools"
        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / "app.toml").write_text(
            'format = 1\nname = "sample-app"\ninstructions = "Notes."\n'
            'approve = ["clear-notes"]\n\n[[tools]]\n'
            f'path = "{tools_dir / "notes.py"}"\n'
            f'tools_file = "{tools_dir / "notes.tools.json"}"\n'
        )

        code, err = _run_start(app_dir, install, capsys)

        assert code == 1
        assert err.startswith("neurokit gateway start: ")
        assert err.count("\n") == 1
        assert "approve: no command is named clear-notes" in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_start_passes_server_variables_to_gateway(
        self, tmp_path, capsys, monkeypatch
    ):
        """The gateway gets the MCP server's URL and token variables.

        The NeuroKit plugin reads them inside the gateway, so without them
        start would run but every call to the server would fail.
        """
        pytest.importorskip("fastmcp")
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        monkeypatch.setenv("TV_SERVER_URL", "http://tool-server:8000/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", "tv-token")

        code, err = _run_start(_write_server_app(tmp_path), install, capsys)

        assert (code, err) == (0, "")
        child_file = tmp_path / "data" / "hermes" / "child.json"
        env = json.loads(child_file.read_text())["env"]
        assert env["TV_SERVER_URL"] == "http://tool-server:8000/mcp"
        assert env["TV_SERVER_TOKEN"] == "tv-token"

    def test_start_allows_media_from_output_folders(
        self, tmp_path, capsys, monkeypatch
    ):
        """The profile lets Hermes send files from each tool's output folder.

        Hermes's strict mode drops each file outside its allowed folders
        without a word. start runs the check first, so this also shows
        that the check passes a files tool that has its folder.
        """
        pytest.importorskip("fastmcp")
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        install.write_text(_INSTALL + '\n[tool_output_dirs]\nfetch = "out"\n')
        monkeypatch.setenv("TV_SERVER_URL", "http://tool-server:8000/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", "tv-token")
        fetch = _SAMPLE_APP.parent / "sample_tools" / "fetch.py"
        tools_file = tmp_path / "fetch.tools.json"
        tools = build_tools_file(load_tool(fetch))
        tools_file.write_text(json.dumps(tools))
        app_dir = _write_server_app(tmp_path, tools_file=tools_file)

        code, err = _run_start(app_dir, install, capsys)

        assert (code, err) == (0, "")
        profile = tmp_path / "data" / "hermes"
        config = json.loads((profile / "config.yaml").read_text())
        allowed = config["gateway"]["media_delivery_allow_dirs"]
        assert allowed == [str(tmp_path / "out")]

    def test_start_accepts_approve_on_server_command(
        self, tmp_path, capsys, monkeypatch
    ):
        """An approve name on a served command starts the gateway cleanly.

        App authors list served commands under approve in app.toml so the
        gateway asks before calling the server; refusing those names would
        block every guarded server command at startup.
        """
        pytest.importorskip("fastmcp")
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        monkeypatch.setenv("TV_SERVER_URL", "http://tool-server:8000/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", "tv-token")
        app_dir = _write_server_app(tmp_path, approve='["add_note"]')

        code, err = _run_start(app_dir, install, capsys)

        assert (code, err) == (0, "")
        assert (tmp_path / "data" / "hermes" / "child.json").is_file()

    @pytest.mark.parametrize(
        ("other_tool", "refusal"),
        [
            pytest.param(
                "server",
                "add_note is in an earlier tool too",
                id="two-servers",
            ),
            pytest.param(
                "in-process",
                "add_note is in process and behind an MCP server",
                id="in-process-and-server",
            ),
        ],
    )
    def test_start_refuses_name_in_two_tools(
        self, tmp_path, capsys, monkeypatch, other_tool, refusal
    ):
        """Two tools with one command name are refused with one line.

        The gateway keeps one tool per name, so one command would silently
        hide the other.
        """
        pytest.importorskip("fastmcp")
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        monkeypatch.setenv("TV_SERVER_URL", "http://tool-server:8000/mcp")
        monkeypatch.setenv("TV_SERVER_TOKEN", "tv-token")
        app_dir = _write_server_app(tmp_path)
        tools_dir = _SAMPLE_APP.parent / "sample_tools"
        other = (
            'server_url_env = "TV_SERVER_URL"\n'
            'server_token_env = "TV_SERVER_TOKEN"\n'
            if other_tool == "server"
            else f'path = "{tools_dir / "notes.py"}"\n'
        )
        with (app_dir / "app.toml").open("a") as app_toml:
            app_toml.write(
                f"\n[[tools]]\n{other}"
                f'tools_file = "{tools_dir / "notes.tools.json"}"\n'
            )

        code, err = _run_start(app_dir, install, capsys)

        assert code == 1
        assert err.count("\n") == 1
        assert refusal in err
        assert not (tmp_path / "data" / "hermes" / "child.json").exists()

    def test_start_refuses_folder_not_its_own(self, tmp_path, capsys):
        """``start`` leaves alone a data_dir/hermes folder that is not its own.

        start replaces config.yaml and .env and empties skills, so a wrong
        data_dir must not wipe another program's files.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        profile = tmp_path / "data" / "hermes"
        profile.mkdir(parents=True)
        (profile / "config.yaml").write_text("keep: me\n")

        code, err = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 1
        assert "is not a profile neurokit wrote" in err
        assert (profile / "config.yaml").read_text() == "keep: me\n"

    def test_start_moves_last_gateway_log_aside(self, tmp_path, capsys):
        """``start`` renames the last start's gateway.log to gateway.log.1.

        neurokit restart waits for a "Connected as" line in gateway.log;
        a line left from the last start would end that wait before the
        bot signed in again.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        _run_start(_SAMPLE_APP, install, capsys)
        log = tmp_path / "data" / "hermes" / "logs" / "gateway.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text("Connected as tvbot#1\n")

        code, _ = _run_start(_SAMPLE_APP, install, capsys)

        assert code == 0
        assert not log.exists()
        moved = log.with_name("gateway.log.1")
        assert moved.read_text() == "Connected as tvbot#1\n"

    def test_start_reads_default_install_file(self, tmp_path, capsys):
        """Without --install, start reads the app's file under ~/.config.

        init writes install.toml there and the how-to starts the app
        without --install, so another path would refuse an admin who
        followed it.
        """
        _write_fake_hermes(tmp_path)
        folder = tmp_path / ".config" / "neurokit-apps" / "sample-app"
        folder.mkdir(parents=True)
        _write_install(folder)

        code = main.main(["gateway", "start", str(_SAMPLE_APP)])

        assert (code, capsys.readouterr().err) == (0, "")
        assert (folder / "data" / "hermes" / "child.json").is_file()

    def test_start_warns_on_large_instructions(self, tmp_path, capsys):
        """Instructions over 8 KB get one warning naming both sizes.

        The model reads them on every turn, so the admin should know the
        cost, but a warning alone must not stop the app.
        """
        _write_fake_hermes(tmp_path)
        install = _write_install(tmp_path)
        app_dir = tmp_path / "sample-app"
        app_dir.mkdir()
        sample = (_SAMPLE_APP / "app.toml").read_text()
        tools = f'"{_SAMPLE_APP.parent}/sample_tools/'
        (app_dir / "app.toml").write_text(
            sample.replace('"../sample_tools/', tools).replace(
                "Keeps a short list of notes for each chat.", "a" * 9 * 1024
            )
        )

        code, err = _run_start(app_dir, install, capsys)

        assert code == 0
        assert err.count("\n") == 1
        assert ": warning: " in err
        assert "9216 bytes" in err
        assert "8192-byte limit" in err
