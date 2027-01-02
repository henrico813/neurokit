"""Builds a tool's tools file, which lists its commands for a model.

Run on a tool's module file, it writes the tools file beside it::

    neurokit tools sample_tools/notes.py

That writes ``sample_tools/notes.tools.json``. Read ``run_tools_command``
first.
"""

import importlib.util
import inspect
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, Field, ValidationError

from neurokit.cli.commands import TOOLS_USAGE
from neurokit.manifest import CommandArg, build_command_args
from neurokit.tool import Command, Tool

_TOOLS_VERSION = 1
# Set a description limit to reduce token usage by models calling tools.
_MAX_DESCRIPTION_CHARS = 400


class _RefusalError(Exception):
    """A refusal to build a tools file; its message says why.

    app_tools turns it into a ConfigError, and ``neurokit mcp`` prints
    its message, when they load a tool file.
    """

    pass


class _ToolsEntry(BaseModel):
    """One command's entry in the tools file.

    A missing title fails its check.
    """

    name: str
    title: str
    description: str
    input_schema: dict = Field(alias="inputSchema")
    approval: bool
    max_state_bytes: int | None = None
    annotations: dict
    result: str


def run_tools_command(
    args: Sequence[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Writes the tools file of the module file in args; returns exit code.

    A usage mistake returns 2. A refusal or a failed write returns 1.

    Args:
        args: The command-line arguments, which must be one module file
            path, or ``-h`` or ``--help``.
        stdout: Where the path of the written file, or the usage, is
            printed.
        stderr: Where usage mistakes, warnings and errors are printed.

    Returns:
        0 when the file is written or help is printed, 1 for a refusal or
        a failed write, and 2 for a usage mistake.
    """
    if list(args) in (["-h"], ["--help"]):
        print(TOOLS_USAGE, file=stdout)
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print(TOOLS_USAGE, file=stderr)
        return 2
    path = Path(args[0])
    out = path.with_name(f"{path.stem}.tools.json")
    try:
        _refuse_to_replace_other_file(out)
        tools = build_tools_file(load_tool(path))
    except _RefusalError as error:
        print(f"neurokit tools: {error}", file=stderr)
        return 1
    for warning in _warn_long_descriptions(tools):
        print(f"neurokit tools: warning: {warning}", file=stderr)
    try:
        out.write_text(json.dumps(tools, indent=2) + "\n")
    except OSError as error:
        print(f"neurokit tools: {error}", file=stderr)
        return 1
    print(f"wrote {out}", file=stdout)
    return 0


def load_tool(path: Path) -> Tool:
    """Imports the module file and returns its one Tool.

    The module's code runs during the import, so pass only a file you
    trust.

    Args:
        path: The module file to import.

    Returns:
        The one Tool the module defines.

    Raises:
        _RefusalError: The file is missing or is not a Python module, or it
            defines no Tool or more than one.
    """
    if not path.is_file():
        raise _RefusalError(f"{path}: no such file")
    name = f"_neurokit_tool_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise _RefusalError(f"{path} is not a Python module")
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs, so pydantic can find the module's types.
    # The private name keeps a file such as json.py from replacing json.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    found = [
        value for value in vars(module).values() if isinstance(value, Tool)
    ]
    if len(found) != 1:
        raise _RefusalError(f"{path} must define one Tool, not {len(found)}")
    return found[0]


def build_tools_file(tool: Tool) -> dict:
    """Returns the tools file as a dict, with its commands sorted by name.

    A command the tools file cannot hold stops the build with
    _RefusalError.

    Args:
        tool: The tool whose name, state and commands go into the file.

    Returns:
        The tools file's fields, ready for ``json.dumps``.
    """
    commands = [command for _, command in sorted(tool.commands.items())]
    return {
        "tools_version": _TOOLS_VERSION,
        "tool": tool.name,
        "state": tool.state,
        "commands": [_build_tools_entry(command) for command in commands],
    }


def _refuse_to_replace_other_file(out: Path) -> None:
    """Raises _RefusalError when ``out`` exists and is not a tools file.

    A symlink is refused too, so the write never replaces the file it
    points to.

    Args:
        out: The tools file path that the write would replace.

    Raises:
        _RefusalError: When ``out`` exists and is not a tools file.
    """
    if not out.exists() and not out.is_symlink():
        return
    if out.is_file() and not out.is_symlink():
        try:
            old = json.loads(out.read_text())
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and "tools_version" in old:
            return
    raise _RefusalError(f"{out} is not a tools file; move it first")


def _build_tools_entry(command: Command) -> dict:
    """Returns one command's entry in the tools file, ready for JSON.

    The keys follow the MCP names, such as ``inputSchema``, so the entry
    is checked against the same fields the tools file uses.

    Args:
        command: The tool's entry for one command.

    Returns:
        The entry as a dict, keyed by the tools file's field names.

    Raises:
        _RefusalError: An entry field is missing or the wrong type, most
            often the title. The message starts with the function's name.
    """
    name = command.function.__name__
    settings = command.settings
    docstring = inspect.getdoc(command.function) or ""
    entry = {
        # The tools file uses the MCP name with underscores, add_note, while
        # the tool names the same command add-note.
        "name": name,
        "description": " ".join(docstring.split()),
        "inputSchema": _build_input_schema(command),
        "approval": settings["approval"],
        "annotations": _build_annotations(settings),
        "result": "files" if settings["returns_files"] else "value",
    }
    if settings["title"]:
        entry["title"] = settings["title"]
    if settings["max_state_bytes"]:
        entry["max_state_bytes"] = settings["max_state_bytes"]
    try:
        model = _ToolsEntry.model_validate(entry)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in problem['loc'])}: "
            f"{problem['msg']}"
            for problem in error.errors()
        )
        raise _RefusalError(f"{name}: {problems}") from error
    return model.model_dump(by_alias=True, exclude_none=True)


def _build_input_schema(command: Command) -> dict:
    """Returns the JSON Schema of the command's arguments.

    It is built from ``build_command_args``, so it refuses what the
    manifest refuses, such as ``pattern``, with the same message.

    Args:
        command: The command whose parsed arguments become the schema.

    Returns:
        An object schema with the argument names as properties.

    Raises:
        _RefusalError: The manifest refuses an argument. The message is
            the manifest's message.
    """
    try:
        args = build_command_args(command.function)
    except ValueError as error:
        raise _RefusalError(str(error)) from error
    return _to_object_schema(args)


def _to_object_schema(fields: Mapping[str, CommandArg]) -> dict:
    """Returns an object schema for parsed command arguments.

    It allows unknown keys; the manifest's argument check refuses them.

    Args:
        fields: The parsed arguments by name, each one a CommandArg.

    Returns:
        An object schema whose required names are the args not marked
        optional.
    """
    return {
        "type": "object",
        "properties": {
            name: _to_json_schema(arg) for name, arg in fields.items()
        },
        "required": [name for name, arg in fields.items() if not arg.optional],
    }


def _to_json_schema(arg: CommandArg) -> dict:
    """Returns the JSON Schema of one argument, details included.

    A nullable argument wraps its base schema in ``anyOf`` with null.
    Any description and Python default sit on the outer property object.

    Args:
        arg: One parsed argument from ``build_command_args``.

    Returns:
        The argument's JSON Schema, with limits, choices, description
        and default where present.
    """
    base = _to_base_schema(arg)
    schema: dict[str, object] = (
        {"anyOf": [base, {"type": "null"}]} if arg.nullable else base
    )
    if arg.description:
        schema["description"] = arg.description
    if arg.has_default:
        schema["default"] = arg.default
    return schema


def _to_base_schema(arg: CommandArg) -> dict:
    """Returns the non-null JSON Schema of one parsed argument.

    A list or object argument nests its own arguments, and each nested one
    goes through ``_to_json_schema`` or ``_to_object_schema``.

    Args:
        arg: One parsed argument from ``build_command_args``.

    Returns:
        The base JSON Schema with its type, limits or enum choices.
    """
    if arg.choices is not None:
        return {"type": arg.type, "enum": list(arg.choices)}
    match arg.type:
        case "string":
            schema: dict[str, object] = {
                "type": "string",
                "maxLength": arg.max_length,
            }
            if arg.min_length is not None:
                schema["minLength"] = arg.min_length
            return schema
        case "integer":
            return {
                "type": "integer",
                "minimum": arg.min,
                "maximum": arg.max,
            }
        case "boolean":
            return {"type": "boolean"}
        case "list":
            return {
                "type": "array",
                "items": _to_json_schema(arg.items),
                "maxItems": arg.max_items,
            }
    return _to_object_schema(arg.fields)


def _build_annotations(settings: dict) -> dict:
    """Returns readOnlyHint and destructiveHint from mutating and approval.

    Both are always written, since MCP reads a missing destructiveHint as
    true.

    Args:
        settings: The command's settings, with ``mutating`` and ``approval``.

    Returns:
        The two hint fields as a dict.
    """
    return {
        "readOnlyHint": not settings["mutating"],
        "destructiveHint": settings["approval"],
    }


def _warn_long_descriptions(tools: dict) -> list[str]:
    """Returns one warning per command whose description is too long.

    The limit keeps tool descriptions short, which saves tokens on every
    model call that reads them.

    Args:
        tools: The tools file dict from build_tools_file.

    Returns:
        One warning line per long description, or an empty list.
    """
    return [
        f"{entry['name']}: description is {len(entry['description'])} "
        f"characters, over {_MAX_DESCRIPTION_CHARS}"
        for entry in tools["commands"]
        if len(entry["description"]) > _MAX_DESCRIPTION_CHARS
    ]
