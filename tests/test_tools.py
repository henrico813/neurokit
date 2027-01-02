"""Tests for ``neurokit tools``, which writes a tool's tools file."""

import json
import shutil
from pathlib import Path

from neurokit.cli.main import main

SAMPLE_TOOLS = Path(__file__).parent / "sample_tools"


def write_tool(folder, decorator, docstring="Adds a note."):
    """Writes ``tool.py`` with one ``add_note`` command and returns its path.

    ``decorator`` holds extra decorator arguments, such as
    ``title="Add a note",``.
    """
    path = folder / "tool.py"
    path.write_text(
        "from neurokit import Tool\n"
        "\n"
        'tool = Tool("t", max_handlers=1)\n'
        "\n"
        "\n"
        "@tool.command(\n"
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

        Any change to an entry fails here until the committed file is
        rebuilt.
        """
        path = tmp_path / "notes.py"
        shutil.copy(SAMPLE_TOOLS / "notes.py", path)

        code = main(["tools", str(path)])

        assert code == 0
        assert capsys.readouterr().err == ""
        written = (tmp_path / "notes.tools.json").read_text()
        committed = (SAMPLE_TOOLS / "notes.tools.json").read_text()
        assert written == committed

    def test_writes_argument_details_choices_and_nulls(self, tmp_path, capsys):
        """Tools files include Literal choices, descriptions, defaults, null.

        Small models guess wrong formats and values when the input schema
        omits descriptions, default values, allowed choices or nullability.
        A nullable Literal needs anyOf, since a type list beside enum would
        still refuse null.
        """
        path = tmp_path / "plan.py"
        path.write_text(
            "from typing import Annotated, Literal, TypedDict\n"
            "from pydantic import Field\n"
            "from neurokit import Tool\n"
            "\n"
            "class Slot(TypedDict):\n"
            '    """One slot."""\n'
            "    day: Annotated[str, Field(max_length=10, description='Day')]\n"
            "\n"
            'tool = Tool("plan", max_handlers=1)\n'
            "\n"
            "@tool.command(\n"
            '    title="Book a slot",\n'
            "    deadline_ms=1, max_body_bytes=1, max_response_bytes=1,\n"
            ")\n"
            "def book(\n"
            "    category: Annotated[\n"
            '        Literal["food", "travel"], Field(description="Category")\n'
            "    ],\n"
            '    only: Literal["yes"],\n'
            '    slot: Annotated[Slot, Field(description="Slot to book")],\n'
            "    level: Literal[1, 2] = 1,\n"
            '    dry_run: Annotated[bool, Field(description="Preview")] = False,\n'
            "    month: Annotated[\n"
            '        str, Field(min_length=7, max_length=7, description="Month")\n'
            "    ] | None = None,\n"
            "    note: Annotated[\n"
            "        Annotated[str, Field(max_length=20)] | None,\n"
            '        Field(description="Note"),\n'
            "    ] = None,\n"
            '    mode: Literal["a", "b"] | None = None,\n'
            "    tags: Annotated[\n"
            '        list[Literal["a", "b"]],\n'
            '        Field(max_length=3, description="Tags"),\n'
            "    ] = (),\n"
            "):\n"
            '    """Books a slot."""\n'
        )

        code = main(["tools", str(path)])

        assert code == 0
        assert capsys.readouterr().err == ""
        written = json.loads((tmp_path / "plan.tools.json").read_text())
        schema = written["commands"][0]["inputSchema"]
        assert schema == {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": ["food", "travel"],
                    "description": "Category",
                },
                "only": {"type": "string", "enum": ["yes"]},
                "slot": {
                    "type": "object",
                    "properties": {
                        "day": {
                            "type": "string",
                            "maxLength": 10,
                            "description": "Day",
                        }
                    },
                    "required": ["day"],
                    "description": "Slot to book",
                },
                "level": {
                    "type": "integer",
                    "enum": [1, 2],
                    "default": 1,
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "Preview",
                    "default": False,
                },
                "month": {
                    "anyOf": [
                        {"type": "string", "maxLength": 7, "minLength": 7},
                        {"type": "null"},
                    ],
                    "description": "Month",
                    "default": None,
                },
                "note": {
                    "anyOf": [
                        {"type": "string", "maxLength": 20},
                        {"type": "null"},
                    ],
                    "description": "Note",
                    "default": None,
                },
                "mode": {
                    "anyOf": [
                        {"type": "string", "enum": ["a", "b"]},
                        {"type": "null"},
                    ],
                    "default": None,
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["a", "b"]},
                    "maxItems": 3,
                    "description": "Tags",
                    "default": [],
                },
            },
            "required": ["category", "only", "slot"],
        }
