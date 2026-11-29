"""Tests for the Hermes pin in neurokit.hermes.profile."""

import tomllib
from pathlib import Path

from neurokit.hermes.profile import HERMES_COMMIT


class TestHermesPin:
    """The Hermes commit that the hermes extra installs."""

    def test_hermes_extra_pins_hermes_commit(self):
        """pyproject.toml's hermes extra installs HERMES_COMMIT.

        If the two drift apart, check refuses every install that follows
        the how-to page.
        """

        pyproject = Path(__file__).parents[1] / "pyproject.toml"
        project = tomllib.loads(pyproject.read_text())["project"]

        (hermes,) = project["optional-dependencies"]["hermes"]
        assert hermes.endswith(f"@{HERMES_COMMIT}")
