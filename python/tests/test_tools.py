"""Tests for ``neurokit tools``, which writes a tool's tools file."""

import shutil
from pathlib import Path

from neurokit.cli.main import main

SAMPLE_TOOLS = Path(__file__).parent / "sample_tools"


def write_tool(folder, decorator, docstring="Adds a note."):
    """Writes ``tool.py`` with one ``add_note`` command; returns its path.

    ``decorator`` is put in front of the decorator's limits, such as
    ``title="Add a note",``.
    """
    path = folder / "tool.py"
    path.write_text(
        "from neurokit import Broker\n"
        "\n"
        'broker = Broker("t", broker_url_env="T_URL", max_handlers=1)\n'
        "\n"
        "\n"
        "@broker.command(\n"
        f"    {decorator}\n"
        "    deadline_ms=1, max_body_bytes=1, max_response_bytes=1\n"
        ")\n"
        "def add_note():\n"
        f"    {docstring!r}\n"
    )
    return path


class TestToolsCommand:
    """The ``neurokit tools`` subcommand and the builder it runs."""

    def test_warns_on_long_description_still_writes(self, tmp_path, capsys):
        """A description over 400 characters warns, naming the command.

        Every description goes to the model on every turn, so the author
        needs to hear about a long one, and the file is still written.
        """
        path = write_tool(tmp_path, 'title="Add a note",', "x" * 401)

        code = main(["tools", str(path)])

        assert code == 0
        assert (tmp_path / "tool.tools.json").exists()
        assert "warning: add_note: description is" in capsys.readouterr().err

    def test_refuses_to_replace_non_tools_file(self, tmp_path, capsys):
        """A file at the tools file's path that is not a tools file is kept.

        The author may keep their own file under that name, so the command
        fails, naming the path, instead of replacing its content.
        """
        path = write_tool(tmp_path, 'title="Add a note",')
        other = tmp_path / "tool.tools.json"
        other.write_text('{"hand": "written"}\n')

        code = main(["tools", str(path)])

        assert code == 1
        assert str(other) in capsys.readouterr().err
        assert other.read_text() == '{"hand": "written"}\n'

    def test_notes_sample_matches_committed_tools_file(self, tmp_path, capsys):
        """The notes sample builds exactly its committed tools file.

        The committed file is the builder's expected output, so a change to
        any entry, such as a hint or a state size limit, fails here until
        the file is rebuilt.
        """
        path = tmp_path / "notes.py"
        shutil.copy(SAMPLE_TOOLS / "notes.py", path)

        code = main(["tools", str(path)])

        assert code == 0
        assert capsys.readouterr().err == ""
        written = (tmp_path / "notes.tools.json").read_text()
        committed = (SAMPLE_TOOLS / "notes.tools.json").read_text()
        assert written == committed
