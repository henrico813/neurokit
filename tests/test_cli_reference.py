"""Tests for docs/reference/cli.md and the command table it comes from."""

import io

import pytest

from neurokit.cli import reference
from neurokit.cli.commands import COMMANDS


@pytest.mark.parametrize("command", COMMANDS, ids=[c.name for c in COMMANDS])
def test_command_has_summary_and_example(command):
    """Each command has a summary and an example that runs it.

    The help and the reference page show both; a missing summary leaves
    a blank help line, and an example of another command misleads.
    """
    assert command.summary
    assert command.example.startswith(f"neurokit {command.name}")


def test_reference_check_rejects_stale_page(tmp_path, monkeypatch):
    """``--check`` exits 1 for a stale page and 0 once it is rewritten.

    CI runs ``--check``; if it passed a stale page, the reference would
    drift from ``--help`` with no build failing.
    """
    monkeypatch.chdir(tmp_path)
    page = tmp_path / "docs" / "reference" / "cli.md"
    page.parent.mkdir(parents=True)
    page.write_text("# old reference\n")
    stderr = io.StringIO()

    stale = reference.main(["--check"], io.StringIO(), stderr)
    reference.main([], io.StringIO(), io.StringIO())
    current = reference.main(["--check"], io.StringIO(), io.StringIO())

    assert stale == 1
    assert "docs/reference/cli.md differs" in stderr.getvalue()
    assert current == 0
