"""Checks the agent skills in skills/ against the map and the docs.

An app's repository installs only the skill folders, so a skill links
each how-to page by its URL on GitHub. These tests check that each URL
names a page in docs/how-to, so a renamed page fails here rather than
in an agent's session.
"""

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = REPO_ROOT / "skills"
SKILL_FILES = sorted(SKILLS_DIR.glob("*/SKILL.md"))
SKILL_IDS = [p.parent.name for p in SKILL_FILES]
DOCS_URL = "https://github.com/henrico813/neurokit/blob/main/"
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)


def read_frontmatter(skill_file: Path) -> dict[str, str]:
    """Returns the top-level `key: value` lines of a skill's frontmatter.

    Args:
        skill_file: The skill's SKILL.md.

    Returns:
        Each top-level key and its value; an empty dict without
        frontmatter.
    """
    found = FRONTMATTER.match(skill_file.read_text(encoding="utf-8"))
    if not found:
        return {}
    pairs = {}
    for line in found.group(1).splitlines():
        if line and not line.startswith(" ") and ":" in line:
            key, value = line.split(":", 1)
            pairs[key] = value.strip()
    return pairs


def test_skills_folder_has_skills() -> None:
    """The skills folder holds at least one skill.

    The tests below run once per skill, so an empty or moved folder
    would pass them all without this test.
    """
    assert SKILL_FILES


@pytest.mark.parametrize("skill_file", SKILL_FILES, ids=SKILL_IDS)
class TestSkill:
    """Each skill that an app's repository installs."""

    def test_name_matches_its_folder(self, skill_file: Path) -> None:
        """The frontmatter name is the folder's name.

        Agents load a skill by its name, and the install command finds
        it by its folder, so the two must agree.
        """
        frontmatter = read_frontmatter(skill_file)

        assert frontmatter.get("name") == skill_file.parent.name
        assert frontmatter.get("description")

    def test_map_lists_the_skill(self, skill_file: Path) -> None:
        """skills/README.md has a table row for the skill.

        An agent picks a skill from the map, so a skill missing there
        is one no agent knows to load.
        """
        readme = (SKILLS_DIR / "README.md").read_text(encoding="utf-8")

        assert f"| `{skill_file.parent.name}` |" in readme

    def test_each_docs_link_names_a_page(self, skill_file: Path) -> None:
        """Each link to neurokit's GitHub names a file in this checkout.

        A skill whose page was renamed sends the agent to a missing
        page, and the agent then guesses the steps.
        """
        text = skill_file.read_text(encoding="utf-8")
        paths = re.findall(re.escape(DOCS_URL) + r"([\w./-]+)", text)

        assert paths
        missing = [p for p in paths if not (REPO_ROOT / p).is_file()]
        assert not missing
