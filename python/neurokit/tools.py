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

from neurokit.broker import Broker, Command
from neurokit.manifest import build_command_entry

TOOLS_VERSION = 1
# Every description goes to the model on every turn, so a long one costs
# every call.
MAX_DESCRIPTION_CHARS = 400
USAGE = """usage: neurokit tools <module file>
example: neurokit tools sample_tools/notes.py
  writes sample_tools/notes.tools.json"""


class RefusalError(Exception):
    """A refusal that ``neurokit tools`` prints as one line, with exit 1.

    It is not a ``ValueError``, so a ``ValueError`` from the tool module's
    own code still ends with Python's traceback.
    """


def run_tools_command(
    args: Sequence[str], stdout: TextIO, stderr: TextIO
) -> int:
    """Writes the tools file of the module file in args; returns exit code.

    A usage mistake prints USAGE on stderr and returns 2. A refusal, such
    as an untitled command, or a failed write returns 1.
    """
    if list(args) in (["-h"], ["--help"]):
        print(USAGE, file=stdout)
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print(USAGE, file=stderr)
        return 2
    path = Path(args[0])
    out = path.with_name(f"{path.stem}.tools.json")
    try:
        refuse_to_replace_other_file(out)
        tools = build_tools_file(load_broker(path))
    except RefusalError as error:
        print(f"neurokit tools: {error}", file=stderr)
        return 1
    for warning in warn_long_descriptions(tools):
        print(f"neurokit tools: warning: {warning}", file=stderr)
    try:
        out.write_text(json.dumps(tools, indent=2) + "\n")
    except OSError as error:
        print(f"neurokit tools: {error}", file=stderr)
        return 1
    print(f"wrote {out}", file=stdout)
    return 0


def refuse_to_replace_other_file(out: Path) -> None:
    """Raises RefusalError when ``out`` exists and is not a tools file.

    A symlink is refused too, so the write never replaces the file it
    points to.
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
    raise RefusalError(f"{out} is not a tools file; move it first")


def load_broker(path: Path) -> Broker:
    """Imports the module file and returns its one Broker.

    Raises:
        RefusalError: The file is missing or is not a Python module, or it
            defines no Broker or more than one.
    """
    if not path.is_file():
        raise RefusalError(f"{path}: no such file")
    name = f"_neurokit_tool_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RefusalError(f"{path} is not a Python module")
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs, so pydantic can find the module's types.
    # The private name keeps a file such as json.py from replacing json.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    brokers = [
        value for value in vars(module).values() if isinstance(value, Broker)
    ]
    if len(brokers) != 1:
        raise RefusalError(
            f"{path} must define one Broker, not {len(brokers)}"
        )
    return brokers[0]


def build_tools_file(broker: Broker) -> dict:
    """Returns the tools file as a dict, with its commands sorted by name.

    Raises:
        RefusalError: A command has no title, sets a state cap on a tool
            with no state scope, or has an argument with no manifest form.
            The message starts with the function's name.
    """
    commands = [command for _, command in sorted(broker.commands.items())]
    for command in commands:
        if command.max_state_bytes and broker.state is None:
            name = command.function.__name__
            raise RefusalError(
                f"{name}: max_state_bytes= needs Broker(state=)"
            )
    return {
        "tools_version": TOOLS_VERSION,
        "tool": broker.name,
        "state": broker.state,
        "commands": [build_tools_entry(command) for command in commands],
    }


def build_tools_entry(command: Command) -> dict:
    """Returns one command's entry in the tools file."""
    name = command.function.__name__
    if not command.title:
        raise RefusalError(f"{name}: needs title= on its command decorator")
    docstring = inspect.getdoc(command.function) or ""
    entry = {
        # The tools file uses the MCP name with underscores, add_note, while
        # the broker routes the same command as add-note.
        "name": name,
        "title": command.title,
        # All lines and paragraphs join into one line for the model.
        "description": " ".join(docstring.split()),
        "inputSchema": build_input_schema(command),
        "approval": command.settings["approval"],
    }
    if command.max_state_bytes:
        entry["max_state_bytes"] = command.max_state_bytes
    entry["annotations"] = build_annotations(command.settings)
    # A command returns a plain value or Done, or raises Fail; none returns
    # a file yet.
    entry["result"] = "value"
    return entry


def build_input_schema(command: Command) -> dict:
    """Returns the JSON Schema of the command's arguments.

    It is built from the manifest's args, so it refuses what the manifest
    refuses, such as ``pattern``, with the same message.
    """
    try:
        args = build_command_entry(command).get("args", {})
    except ValueError as error:
        raise RefusalError(str(error)) from error
    return to_object_schema(args)


def to_object_schema(fields: dict) -> dict:
    """Returns an object schema for manifest args; it allows unknown keys.

    The broker's argument check refuses an unknown key, so the schema is not
    that check.
    """
    return {
        "type": "object",
        "properties": {
            name: to_json_schema(arg) for name, arg in fields.items()
        },
        "required": [
            name for name, arg in fields.items() if not arg.get("optional")
        ],
    }


def to_json_schema(arg: dict) -> dict:
    """Returns the JSON Schema of one manifest argument, limits included."""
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
                "items": to_json_schema(arg["items"]),
                "maxItems": arg["max_items"],
            }
    return to_object_schema(arg["fields"])


def build_annotations(settings: dict) -> dict:
    """Returns readOnlyHint and destructiveHint from mutating and approval.

    Both are always written, since MCP reads a missing destructiveHint as
    true.
    """
    return {
        "readOnlyHint": not settings["mutating"],
        "destructiveHint": settings["approval"],
    }


def warn_long_descriptions(tools: dict) -> list[str]:
    """Returns one warning per command whose description is too long."""
    return [
        f"{entry['name']}: description is {len(entry['description'])} "
        f"characters, over {MAX_DESCRIPTION_CHARS}"
        for entry in tools["commands"]
        if len(entry["description"]) > MAX_DESCRIPTION_CHARS
    ]
