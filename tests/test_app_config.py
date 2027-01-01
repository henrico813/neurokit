"""Tests for the loaders of app.toml, install.toml and people.toml."""

import json
from pathlib import Path

import pytest

from neurokit.app.config import (
    AppConfig,
    ChatAppInstall,
    ConfigError,
    GatewayInstall,
    InstallConfig,
    People,
    Person,
    ToolRef,
    load_app_config,
    load_install_config,
    load_people,
)

_SAMPLE_APP_TOML = Path(__file__).parent / "sample-app" / "app.toml"
_INSTALL = """format = 1
data_dir = "data"
"""
_PEOPLE = """format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]
"""


class TestConfig:
    """The rules that app.toml, install.toml and people.toml share."""

    @pytest.mark.parametrize(
        "load, text, where",
        [
            pytest.param(
                load_app_config,
                _SAMPLE_APP_TOML.read_text().replace(
                    'name = "sample-app"', 'name = "2nd-name"'
                ),
                "name",
                id="app.toml",
            ),
            pytest.param(
                load_people,
                _PEOPLE.replace('name = "admin"', 'name = "2nd-name"'),
                "people.0.name",
                id="people.toml",
            ),
        ],
    )
    def test_name_not_starting_with_letter_refused(
        self, load, text, where, tmp_path
    ):
        """An app or person named 2nd-name is refused at load, naming the file.

        One rule covers both files. For an app it also keeps the default
        install path, which is built from the app name, to plain letters.
        """
        path = tmp_path / "config.toml"
        path.write_text(text)

        with pytest.raises(ConfigError) as refused:
            load(path)

        assert str(refused.value).startswith(f"{path}: {where}: ")
        assert "2nd-name must start with a lowercase letter" in str(
            refused.value
        )

    @pytest.mark.parametrize(
        "load, text, field",
        [
            pytest.param(
                load_app_config,
                'colour = "blue"\n' + _SAMPLE_APP_TOML.read_text(),
                "colour",
                id="app.toml",
            ),
            pytest.param(
                load_install_config,
                'colour = "blue"\n' + _INSTALL,
                "colour",
                id="install.toml",
            ),
            pytest.param(
                load_people,
                'colour = "blue"\n' + _PEOPLE,
                "colour",
                id="people.toml",
            ),
            pytest.param(
                load_install_config,
                _INSTALL
                + """
[gateway.chat_apps.discord]
token_env = "T"
channel = ["1"]
""",
                "gateway.chat_apps.discord.channel",
                id="install.toml-nested-table",
            ),
        ],
    )
    def test_unknown_config_field_is_refused(
        self, load, text, field, tmp_path
    ):
        """A misspelled field is refused with its name, however nested.

        A field the loader ignored would leave a setting quietly unset,
        and the admin would not learn why the app behaves differently.
        """
        path = tmp_path / "config.toml"
        path.write_text(text)

        with pytest.raises(ConfigError) as refused:
            load(path)

        assert str(refused.value) == f"{path}: {field}: unknown field"

    @pytest.mark.parametrize(
        "load, text, where, value",
        [
            pytest.param(
                load_install_config,
                _INSTALL + "\n[gateway.chat_apps.discord]\ntoken_env = {}\n",
                "gateway.chat_apps.discord.token_env",
                "T\n",
                id="newline",
            ),
            pytest.param(
                load_install_config,
                _INSTALL + "\n[gateway.chat_apps.discord]\ntoken_env = {}\n",
                "gateway.chat_apps.discord.token_env",
                "MTE4.Gx7-pasted.token",
                id="pasted-token",
            ),
            pytest.param(
                load_install_config,
                _INSTALL + "\n[gateway]\nmodel_key_env = {}\n",
                "gateway.model_key_env",
                "sk-pasted.key",
                id="pasted-model-key",
            ),
            pytest.param(
                load_app_config,
                _SAMPLE_APP_TOML.read_text() + "server_token_env = {}\n",
                "tools.0.server_token_env",
                "sk-pasted.key",
                id="pasted-server-token",
            ),
        ],
    )
    def test_loaders_refuse_env_name_without_echo(
        self, load, text, where, value, tmp_path
    ):
        r"""A variable name setting that is not a name is refused, unechoed.

        A pattern ending in $ matches before a trailing newline, so
        ``"T\n"`` once passed the check that a pasted bot token fails.
        The refusal names the field but not the value, which may be a secret.
        """
        path = tmp_path / "config.toml"
        path.write_text(text.replace("{}", json.dumps(value)))

        with pytest.raises(ConfigError) as refused:
            load(path)

        message = str(refused.value)
        assert where in message
        assert value not in message

    @pytest.mark.parametrize(
        "load, text, where",
        [
            pytest.param(
                load_app_config,
                _SAMPLE_APP_TOML.read_text().replace(
                    "[[tools]]", "approve = [[1]]\n\n[[tools]]"
                ),
                "approve.0",
                id="app-approve",
            ),
            pytest.param(
                load_install_config,
                _INSTALL
                + """
[gateway.chat_apps.discord]
token_env = "T"
channels = [{ a = 1 }]
""",
                "gateway.chat_apps.discord.channels.0",
                id="install-channels",
            ),
        ],
    )
    def test_loaders_refuse_non_string_set_element(
        self, load, text, where, tmp_path
    ):
        """A list holding a non-string is refused in one line, not a crash.

        Elements that cannot be hashed once raised a TypeError out of the
        loader, so check and init printed a traceback instead of the file
        and field to fix.
        """
        path = tmp_path / "config.toml"
        path.write_text(text)

        with pytest.raises(ConfigError) as refused:
            load(path)

        assert str(refused.value) == (
            f"{path}: {where}: Input should be a valid string"
        )

    def test_config_refuses_newer_format(self, tmp_path):
        """A file with format = 2 is refused by its number, not a field.

        An admin with a file from a newer neurokit must learn the install
        is old, not that some field is unknown.
        """
        path = tmp_path / "install.toml"
        path.write_text(_INSTALL.replace("format = 1", "format = 2"))

        with pytest.raises(ConfigError) as refused:
            load_install_config(path)

        assert str(refused.value) == (
            f"{path}: format is 2; this neurokit reads only format = 1"
        )

    @pytest.mark.parametrize(
        "tool_fields",
        [
            pytest.param(
                'path = "../sample_tools/notes.py"\n'
                'server_url_env = "NOTES_URL"',
                id="path-and-server",
            ),
            pytest.param(
                'server_url_env = "NOTES_URL"',
                id="url-without-token",
            ),
        ],
    )
    def test_tool_entry_with_bad_fields_refused(self, tool_fields, tmp_path):
        """A tool entry mixing both kinds, or with half a server, is refused.

        The how-to says a tool sets path, or both server fields. A server
        entry with no token variable would load, and later code would call
        the server with no token.
        """
        path = tmp_path / "app.toml"
        path.write_text(
            _SAMPLE_APP_TOML.read_text().replace(
                'path = "../sample_tools/notes.py"', tool_fields
            )
        )

        with pytest.raises(ConfigError) as refused:
            load_app_config(path)

        message = (
            f"{path}: tools.0: set path, or both server_url_env and "
            "server_token_env"
        )
        assert str(refused.value) == message

    def test_tool_entry_with_kind_mcp_loads(self, tmp_path):
        """A server entry with kind "mcp" loads, marking it imported.

        An imported MCP server answers in plain MCP, so the gateway must
        know the entry is imported before it reads any reply.
        """
        path = tmp_path / "app.toml"
        path.write_text(
            _SAMPLE_APP_TOML.read_text().replace(
                'path = "../sample_tools/notes.py"',
                'kind = "mcp"\nserver_url_env = "NOTES_URL"\n'
                'server_token_env = "NOTES_TOKEN"',
            )
        )

        app = load_app_config(path)

        assert app.tools[0].kind == "mcp"

    def test_kind_mcp_with_path_refused(self, tmp_path):
        """Kind "mcp" on an in-process tool is refused at load.

        Kind "mcp" means an imported server reached by URL, and an
        in-process tool has no server, so the mark is a mistake.
        """
        path = tmp_path / "app.toml"
        path.write_text(
            _SAMPLE_APP_TOML.read_text().replace(
                'path = "../sample_tools/notes.py"',
                'kind = "mcp"\npath = "../sample_tools/notes.py"',
            )
        )

        with pytest.raises(ConfigError) as refused:
            load_app_config(path)

        assert str(refused.value) == (
            f'{path}: tools.0: kind = "mcp" needs server fields, not path'
        )

    def test_loaders_return_every_field_of_file(self, tmp_path):
        """Each loader returns every field of a full file, paths resolved.

        Later code reads tools, channels, people and the model settings
        only through these results, so a dropped or swapped field would
        break it with no refusal at load. Install paths come back absolute,
        taken from install.toml's folder.
        """
        app_toml = tmp_path / "app.toml"
        app_toml.write_text(
            """format = 1
name = "notes-app"
instructions = "Keep notes."
approve = ["delete-note"]
skills = "my-skills"

[[tools]]
path = "../sample_tools/notes.py"
tools_file = "notes.tools.json"

[[tools]]
server_url_env = "FETCH_SERVER_URL"
server_token_env = "FETCH_SERVER_TOKEN"
tools_file = "fetch.tools.json"
"""
        )
        install_toml = tmp_path / "install.toml"
        install_toml.write_text(
            """format = 1
people = "people.toml"
data_dir = "data"
model = "some-model"
model_url_env = "MODEL_URL"

[gateway]
model_key_env = "MODEL_KEY"

[gateway.chat_apps.discord]
token_env = "NOTES_BOT_TOKEN"
channels = ["333", "444"]
"""
        )
        people_toml = tmp_path / "people.toml"
        people_toml.write_text(_PEOPLE)

        app = load_app_config(app_toml)
        install = load_install_config(install_toml)
        people = load_people(people_toml)

        assert app == AppConfig(
            format=1,
            name="notes-app",
            instructions="Keep notes.",
            tools=(
                ToolRef(
                    path=Path("../sample_tools/notes.py"),
                    tools_file=Path("notes.tools.json"),
                ),
                ToolRef(
                    server_url_env="FETCH_SERVER_URL",
                    server_token_env="FETCH_SERVER_TOKEN",
                    tools_file=Path("fetch.tools.json"),
                ),
            ),
            approve=frozenset({"delete-note"}),
            skills=Path("my-skills"),
        )
        assert install == InstallConfig(
            format=1,
            people=tmp_path / "people.toml",
            data_dir=tmp_path / "data",
            model="some-model",
            model_url_env="MODEL_URL",
            gateway=GatewayInstall(
                model_key_env="MODEL_KEY",
                chat_apps={
                    "discord": ChatAppInstall(
                        token_env="NOTES_BOT_TOKEN",
                        channels=frozenset({"333", "444"}),
                    )
                },
            ),
        )
        admin = Person(name="admin", role="admin", ids=("discord:111",))
        assert people == People(by_platform_id={"discord:111": admin})


class TestInstall:
    """The rules only install.toml has."""

    def test_people_path_defaults_to_config_folder(
        self, tmp_path, monkeypatch
    ):
        """With no people line, the people path is the config default.

        The how-to names the default, so another default would refuse a
        people.toml an admin wrote by following the page.
        """
        monkeypatch.setenv("HOME", str(tmp_path))
        path = tmp_path / "install.toml"
        path.write_text('format = 1\ndata_dir = "data"\n')

        config = load_install_config(path)

        assert config.people == tmp_path / ".config/neurokit/people.toml"

    def test_install_paths_expand_to_absolute(self, tmp_path, monkeypatch):
        """People and data paths expand: ``~`` to home, relative to the file.

        The how-to's sample starts paths with ``~``, and the page says a
        relative path is taken from install.toml's folder. An unexpanded
        path would look for a folder named ``~``.
        """
        monkeypatch.setenv("HOME", str(tmp_path))
        path = tmp_path / "install.toml"
        path.write_text(
            'format = 1\npeople = "~/people.toml"\ndata_dir = "data"\n'
        )

        config = load_install_config(path)

        assert config.people == tmp_path / "people.toml"
        assert config.data_dir == tmp_path / "data"

    def test_delete_files_from_refuses_unknown_tool(self, tmp_path):
        """A delete_files_from name with no output folder is refused.

        A misspelt name would leave the real tool's files to fill the
        folder while the admin believes the gateway deletes them.
        """
        path = tmp_path / "install.toml"
        path.write_text(
            'format = 1\ndata_dir = "data"\n'
            'delete_files_from = ["fecth"]\n'
            '\n[tool_output_dirs]\nfetch = "out"\n'
        )

        with pytest.raises(ConfigError) as refused:
            load_install_config(path)

        assert str(refused.value) == (
            f"{path}: delete_files_from: fecth has no output folder in"
            " tool_output_dirs"
        )

    def test_model_env_refused_beside_model(self, tmp_path):
        """A file that sets both model and model_env is refused.

        With two sources for the model's name, the admin could change one
        and see no effect, since start would use the other.
        """
        path = tmp_path / "install.toml"
        path.write_text(
            'format = 1\ndata_dir = "data"\n'
            'model = "vendor/model-name"\nmodel_env = "MODEL"\n'
        )

        with pytest.raises(ConfigError) as refused:
            load_install_config(path)

        assert str(refused.value) == (
            f"{path}: model_env: set model or model_env, not both"
        )

    def test_idle_minutes_refused_with_resets_off(self, tmp_path):
        """A file that sets idle minutes and turns resets off is refused.

        The admin who set the minutes would expect chats to reset, but
        reset_sessions = false turns resets off.
        """
        path = tmp_path / "install.toml"
        path.write_text(
            'format = 1\ndata_dir = "data"\n'
            "\n[gateway]\nsession_idle_minutes = 60\nreset_sessions = false\n"
        )

        with pytest.raises(ConfigError) as refused:
            load_install_config(path)

        assert str(refused.value) == (
            f"{path}: gateway: set session_idle_minutes or"
            " reset_sessions = false, not both"
        )

    def test_idle_minutes_over_one_year_refused(self, tmp_path):
        """An idle time over 525600 minutes, one year, is refused.

        Hermes adds the idle time to a date on every message, so a value
        with a few extra zeros would make every message fail.
        """
        path = tmp_path / "install.toml"
        path.write_text(
            'format = 1\ndata_dir = "data"\n'
            "\n[gateway]\nsession_idle_minutes = 5000000000\n"
        )

        with pytest.raises(ConfigError) as refused:
            load_install_config(path)

        assert str(refused.value) == (
            f"{path}: gateway.session_idle_minutes: Input should be less"
            " than or equal to 525600"
        )


class TestPeople:
    """The rules only people.toml has."""

    def test_platform_id_listed_twice_is_refused(self, tmp_path):
        """An ID that two people share is refused, naming the ID.

        A copied [[people]] block that keeps its ID would otherwise give
        the ID to the later person, so an admin could lose admin rights
        with no error.
        """
        friend_with_admin_id = """
[[people]]
name = "friend1"
role = "user"
ids = ["discord:111"]
"""
        path = tmp_path / "people.toml"
        path.write_text(_PEOPLE + friend_with_admin_id)

        with pytest.raises(ConfigError) as refused:
            load_people(path)

        message = f"{path}: people.1.ids: discord:111 is listed twice"
        assert str(refused.value) == message

    def test_name_listed_twice_is_refused(self, tmp_path):
        """A name that two people share is refused, naming the name.

        The how-to says each name appears once, so a copied [[people]]
        block that keeps the name must not pass as a second person.
        """
        friend_with_admin_name = """
[[people]]
name = "admin"
role = "user"
ids = ["discord:222"]
"""
        path = tmp_path / "people.toml"
        path.write_text(_PEOPLE + friend_with_admin_name)

        with pytest.raises(ConfigError) as refused:
            load_people(path)

        message = f"{path}: people.1.name: admin is listed twice"
        assert str(refused.value) == message

    def test_platform_id_wrong_form_refused(self, tmp_path):
        """An ID without a colon is refused, naming the ID.

        The how-to teaches the <platform>:<id> form, so a bare pasted ID
        such as ``111`` must be refused by name, not read as a platform
        with no admin.
        """
        path = tmp_path / "people.toml"
        path.write_text(_PEOPLE.replace('"discord:111"', '"111"'))

        with pytest.raises(ConfigError) as refused:
            load_people(path)

        message = f"{path}: people.0.ids: '111' is not in <platform>:<id> form"
        assert str(refused.value) == message
