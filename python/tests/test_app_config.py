"""Tests for the loaders of app.toml, install.toml and people.toml."""

from pathlib import Path

import pytest

from neurokit.app.config import (
    ConfigError,
    load_app_config,
    load_install_config,
    load_people,
)

SAMPLE_APP_TOML = Path(__file__).parent / "sample-app" / "app.toml"
INSTALL = """format = 1
data_dir = "data"
"""
PEOPLE = """format = 1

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
                SAMPLE_APP_TOML.read_text().replace(
                    'name = "sample-app"', 'name = "2nd-name"'
                ),
                "name",
                id="app.toml",
            ),
            pytest.param(
                load_people,
                PEOPLE.replace('name = "admin"', 'name = "2nd-name"'),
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
                load_app_config, SAMPLE_APP_TOML.read_text(), id="app.toml"
            ),
            pytest.param(load_install_config, INSTALL, id="install.toml"),
            pytest.param(load_people, PEOPLE, id="people.toml"),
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
        path.write_text(PEOPLE + friend_with_admin_id)

        with pytest.raises(ConfigError) as refused:
            load_people(path)

        message = f"{path}: people.1.ids: discord:111 is listed twice"
        assert str(refused.value) == message
