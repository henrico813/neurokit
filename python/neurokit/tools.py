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
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, Field, ValidationError

from neurokit.broker import Broker, Command
from neurokit.manifest import build_command_entry

_TOOLS_VERSION = 1
# Set a description limit to reduce token usage by models calling tools.
_MAX_DESCRIPTION_CHARS = 400
_USAGE = """usage: neurokit tools <module file>
example: neurokit tools sample_tools/notes.py
  writes sample_tools/notes.tools.json"""


class _RefusalError(Exception):
    """A refusal to build a tools file; its message says why.

    app_runtime turns it into a ConfigError, and http_server prints its
    message, when they load a tool file.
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
        print(_USAGE, file=stdout)
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print(_USAGE, file=stderr)
        return 2
    path = Path(args[0])
    out = path.with_name(f"{path.stem}.tools.json")
    try:
        _refuse_to_replace_other_file(out)
        tools = build_tools_file(load_tool_broker(path))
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


def load_tool_broker(path: Path) -> Broker:
    """Imports the module file and returns its one Broker.

    The module's code runs during the import, so pass only a file you
    trust.

    Args:
        path: The module file to import.

    Returns:
        The one Broker the module defines.

    Raises:
        _RefusalError: The file is missing or is not a Python module, or it
            defines no Broker or more than one.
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
    brokers = [
        value for value in vars(module).values() if isinstance(value, Broker)
    ]
    if len(brokers) != 1:
        raise _RefusalError(
            f"{path} must define one Broker, not {len(brokers)}"
        )
    return brokers[0]


def build_tools_file(broker: Broker) -> dict:
    """Returns the tools file as a dict, with its commands sorted by name.

    A command the tools file cannot hold stops the build with
    _RefusalError.

    Args:
        broker: The broker whose name, state and commands go into the file.

    Returns:
        The tools file's fields, ready for ``json.dumps``.
    """
    commands = [command for _, command in sorted(broker.commands.items())]
    return {
        "tools_version": _TOOLS_VERSION,
        "tool": broker.name,
        "state": broker.state,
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
        command: The broker's entry for one command.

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
        # the broker routes the same command as add-note.
        "name": name,
        "description": " ".join(docstring.split()),
        "inputSchema": _build_input_schema(command),
        "approval": settings["approval"],
        "annotations": _build_annotations(settings),
        # No command returns a file yet, so the result is always a value.
        "result": "value",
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

    It is built from the manifest's args, so it refuses what the manifest
    refuses, such as ``pattern``, with the same message.

    Args:
        command: The command whose manifest args become the schema.

    Returns:
        An object schema with the argument names as properties.

    Raises:
        _RefusalError: The manifest refuses an argument. The message is
            the manifest's message.
    """
    try:
        args = build_command_entry(command).get("args", {})
    except ValueError as error:
        raise _RefusalError(str(error)) from error
    return _to_object_schema(args)


def _to_object_schema(fields: dict) -> dict:
    """Returns an object schema for manifest args.

    It allows unknown keys; the broker's argument check refuses them.

    Args:
        fields: The manifest args by name, each one a manifest argument.

    Returns:
        An object schema whose required names are the args not marked
        optional.
    """
    return {
        "type": "object",
        "properties": {
            name: _to_json_schema(arg) for name, arg in fields.items()
        },
        "required": [
            name for name, arg in fields.items() if not arg.get("optional")
        ],
    }


def _to_json_schema(arg: dict) -> dict:
    """Returns the JSON Schema of one manifest argument, limits included.

    A list or object argument nests its own arguments, and each nested one
    goes through this function or _to_object_schema.

    Args:
        arg: One manifest argument, such as ``{"type": "integer", ...}``.

    Returns:
        The argument's schema, with its limits such as ``maxLength``.
    """
    match arg["type"]:
        case "string":
            schema = {"type": "string", "maxLength": arg["max_length"]}
            if "min_length" in arg:
                schema["minLength"] = arg["min_length"]
            return schema
        case "integer":
            return {
                "type": "integer",
                "minimum": arg["min"],
                "maximum": arg["max"],
            }
        case "boolean":
            return {"type": "boolean"}
        case "list":
            return {
                "type": "array",
                "items": _to_json_schema(arg["items"]),
                "maxItems": arg["max_items"],
            }
    return _to_object_schema(arg["fields"])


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
