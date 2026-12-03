"""Tests for the loaders of app.toml, install.toml and people.toml."""

from pathlib import Path

import pytest

from neurokit.app.config import (
    AppConfig,
    ChatAppInstall,
    ConfigError,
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

        The default install path uses the app name, so a bad name must stop
        the load.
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
        "load, text",
        [
            pytest.param(
                load_app_config, _SAMPLE_APP_TOML.read_text(), id="app.toml"
            ),
            pytest.param(load_install_config, _INSTALL, id="install.toml"),
            pytest.param(load_people, _PEOPLE, id="people.toml"),
        ],
    )
    def test_unknown_config_field_is_refused(self, load, text, tmp_path):
        """A misspelled top-level field is refused with its name.

        A field the loader ignored would leave a setting quietly unset,
        and the admin would not learn why the app behaves differently.
        """

        path = tmp_path / "config.toml"
        path.write_text('colour = "blue"\n' + text)

        with pytest.raises(ConfigError) as refused:
            load(path)

        assert str(refused.value) == f"{path}: colour: unknown field"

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

    def test_loaders_return_every_field_as_written(self, tmp_path):
        """Each loader returns every field of a full file as written.

        Later code reads tools, channels and people only through these
        results, so a dropped or swapped field would break it with no
        refusal at load.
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

[hermes.chat_apps.discord]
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
            name="notes-app",
            instructions="Keep notes.",
            tools=(
                ToolRef(
                    path=Path("../sample_tools/notes.py"),
                    server_url_env=None,
                    server_token_env=None,
                    tools_file=Path("notes.tools.json"),
                ),
                ToolRef(
                    path=None,
                    server_url_env="FETCH_SERVER_URL",
                    server_token_env="FETCH_SERVER_TOKEN",
                    tools_file=Path("fetch.tools.json"),
                ),
            ),
            approve=frozenset({"delete-note"}),
            skills=Path("my-skills"),
        )
        assert install == InstallConfig(
            people=tmp_path / "people.toml",
            data_dir=tmp_path / "data",
            chat_apps={
                "discord": ChatAppInstall(
                    token_env="NOTES_BOT_TOKEN",
                    channels=frozenset({"333", "444"}),
                )
            },
        )
        admin = Person(name="admin", role="admin")
        assert people == People(by_platform_id={"discord:111": admin})


class TestInstall:
    """The rules only install.toml has."""

    def test_model_settings_are_kept(self, tmp_path):
        """An install.toml with all three model settings loads as written.

        The how-to says check accepts the file with or without each of
        the three, so a loader that dropped a field would refuse a good
        file with "unknown field".
        """

        path = tmp_path / "install.toml"
        path.write_text(
            """format = 1
people = "people.toml"
data_dir = "data"
model = "some-model"
model_url_env = "MODEL_URL"

[hermes]
model_key_env = "MODEL_KEY"
"""
        )

        config = load_install_config(path)

        assert config.model == "some-model"
        assert config.model_url_env == "MODEL_URL"
        assert config.model_key_env == "MODEL_KEY"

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
