"""Runs the example app in the design-neurokit-app skill's references.

Agents copy these files to start an app, so a library change that
breaks them should fail here, not in an app's repository.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
REFERENCES = REPO / "skills" / "design-neurokit-app" / "references"
PAGES = ("patterns.md", "mcp-drafts.md", "replay-harness.md")
APP = "expenses-app"
# A block whose first line names its file, such as "# tools/notes.py".
NAMED_BLOCK = re.compile(r"```(?:python|toml)\n# (\S+)\n(.*?)```", re.S)
# A scenario is saved under its name, and the app's skill under its own.
SCENARIO_BLOCK = re.compile(r"```json\n(.*?)```", re.S)
SKILL_BLOCK = re.compile(r"```markdown\n(.*?)```", re.S)
SKILL_NAME = re.compile(r"^name: (\S+)$", re.M)


def write_file(path: Path, text: str) -> None:
    """Writes text to path, making its folders first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def build_example_app(root: Path) -> dict[str, str]:
    """Writes the pages' files under root and returns the env to run it.

    The env puts the core package on PYTHONPATH in place of an install,
    so neurokit mcp's call processes import it too.
    """
    for page in PAGES:
        text = (REFERENCES / page).read_text()
        for name, code in NAMED_BLOCK.findall(text):
            write_file(root / name, code)
        for block in SCENARIO_BLOCK.findall(text):
            name = json.loads(block)["name"]
            write_file(root / "replay" / "scenarios" / f"{name}.json", block)
        for block in SKILL_BLOCK.findall(text):
            name = SKILL_NAME.search(block).group(1)
            write_file(root / APP / "skills" / name / "SKILL.md", block)
    return {**os.environ, "PYTHONPATH": str(root / "src")}


def run_python(root: Path, env: dict[str, str], *args: str) -> str:
    """Runs this Python with args in root, and returns its output.

    It fails the test, showing that output, when the run fails.
    """
    done = subprocess.run(
        [sys.executable, *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
    )
    output = done.stdout + done.stderr

    assert done.returncode == 0, output
    return output


@pytest.fixture(scope="module")
def example_app(tmp_path_factory):
    """The example app with its tools files built, once per module.

    Returns its folder, the env to run it, and what neurokit tools
    printed for each tool file.
    """
    pytest.importorskip("fastmcp")
    root = tmp_path_factory.mktemp("example-app")
    env = build_example_app(root)
    printed = {}
    for tool in ("expenses", "budget", "team_notes"):
        tool_file = f"{APP}/tools/{tool}.py"
        printed[tool] = run_python(
            root, env, "-m", "neurokit.cli", "tools", tool_file
        )
    return root, env, printed


class TestDesignAppExamples:
    """The example app that the design-neurokit-app skill's pages hold."""

    def test_example_tools_build_without_warnings(self, example_app):
        """All example tool files build with no warning from neurokit tools.

        The skill's Final checks allow no warning, so an example that
        printed one would teach agents to ship it.
        """
        _, _, printed = example_app

        for tool, output in printed.items():
            assert "warning:" not in output, f"{tool}: {output}"

    def test_example_app_tests_pass(self, example_app):
        """The example app's unit tests and replay self-test pass.

        Agents copy these tests with the app, so a library change that
        breaks them should fail here first. The self-test starts a real
        neurokit mcp, so this needs the mcp extra.
        """
        root, env, _ = example_app

        run_python(
            root, env, "-m", "pytest", "-p", "no:cacheprovider", "tests"
        )

    def test_harness_declines_in_the_apps_words(self, tmp_path):
        """The replay harness copies the app's words for a No.

        The model reads these words, so a replay that used others would
        test a reply the app never sends.
        """
        pytest.importorskip("fastmcp")
        # Imported here, since approvals needs the mcp extra.
        from neurokit.app.approvals import _build_refusal_message

        build_example_app(tmp_path)
        path = tmp_path / "replay" / "runners.py"
        spec = importlib.util.spec_from_file_location("_runners", path)
        runners = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runners)

        words = runners.DECLINED.format("Delete it")

        assert words == _build_refusal_message("declined", title="Delete it")
