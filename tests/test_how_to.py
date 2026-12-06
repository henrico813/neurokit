"""Runs the example tool from the how-to, so its steps keep working."""

import json
import re
import subprocess
import sys
from pathlib import Path

from neurokit.manifest import build_manifest
from neurokit.server.manifest_checks import parse_and_validate
from neurokit.tools import load_tool

REPO = Path(__file__).resolve().parents[1]
HOW_TO = REPO / "docs" / "how-to" / "write-a-python-tool.md"
# A Python block whose first line names its file, such as "# notes.py".
NAMED_BLOCK = re.compile(r"```python\n# (\S+\.py)\n(.*?)```", re.DOTALL)


class TestHowTo:
    """The page that walks a new tool author through one tool."""

    def test_example_tool_passes_its_own_tests(self, tmp_path):
        """The how-to's Python files work as written, and its tool loads.

        Authors copy these blocks to start their first tool. A library
        change that breaks them should fail here, not in an author's app.
        """
        for name, code in NAMED_BLOCK.findall(HOW_TO.read_text()):
            (tmp_path / name).write_text(code)

        tests = subprocess.run(
            [sys.executable, "-m", "pytest", "test_notes.py"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )

        assert tests.returncode == 0, tests.stdout + tests.stderr

        tool = load_tool(tmp_path / "notes.py")
        parse_and_validate(json.dumps(build_manifest(tool)).encode())
