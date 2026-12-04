"""Builds manifest.json from a Broker, reading limits through pydantic.

Each parameter's type hint, such as ``Annotated[str, Field(max_length=200)]``,
becomes pydantic's JSON Schema, which maps onto a manifest argument. A limit
the manifest cannot hold, such as ``pattern``, is refused, never dropped.
"""

import inspect
import typing

from pydantic import BaseModel, TypeAdapter

from neurokit.context import Call

# The manifest format version; serve refuses any other.
_SPEC = 1
# The JSON Schema keys each type maps; any other key is refused.
_MAPPED_KEYS = {
    "string": {"minLength", "maxLength"},
    "integer": {"minimum", "maximum"},
    "boolean": set(),
    "array": {"items", "maxItems"},
    "object": {"properties", "required"},
}
_REQUIRED_LIMITS = {
    "string": {"maxLength"},
    "integer": {"minimum", "maximum"},
    "array": {"maxItems"},
}
# Keys that limit nothing. ``default`` is not listed, so
# ``Field(default=...)`` is refused: the broker never fills in a default. A
# Python default on the parameter works and makes the argument optional.
_IGNORED_KEYS = {"type", "title", "description", "$defs"}


class _ManifestCommand(BaseModel):
    """One command's manifest settings, without the tools file settings.

    build_command_entry validates the settings through this model.
    exclude_defaults then keeps unset settings out of the manifest, as a
    hand-written manifest would.
    """

    deadline_ms: int | None = None
    max_body_bytes: int | None = None
    max_response_bytes: int | None = None
    mutating: bool = False
    lock: str | None = None
    approval: bool = False
    errors: list[str] = []


def build_manifest(broker, module_name):
    """Returns the manifest as a dict, telling serve to import module_name.

    A parameter with no manifest form makes the build raise ValueError,
    with a one-line message such as
    ``f(name): the manifest cannot hold ['pattern']``.

    Args:
        broker: The Broker whose name, settings and commands go into the
            manifest.
        module_name: The module that serve imports to load the tool.

    Returns:
        The manifest in manifest.json form, with each command's entry
        keyed by its name.
    """
    runner = ["python3", "-m", "neurokit"]
    return {
        "name": broker.name,
        "spec": _SPEC,
        "broker_url_env": broker.broker_url_env,
        "max_handlers": broker.max_handlers,
        "program": [*runner, "handle", module_name],
        "check": [*runner, "check", module_name],
        "commands": {
            name: build_command_entry(command)
            for name, command in sorted(broker.commands.items())
        },
    }


def build_command_entry(command):
    """Returns one command's manifest entry, with args from its type hints.

    The parameter typed ``Call`` is left out, since the model never gives it.

    Args:
        command: The Command, with its function and its settings.

    Returns:
        The command's entry. It has an args key only when the function
        takes parameters that the model fills in.

    Raises:
        ValueError: A parameter has no type hint.
    """
    # Settings left at their defaults stay out, as in a hand-written manifest.
    entry = _ManifestCommand(**command.settings).model_dump(
        exclude_defaults=True
    )
    hints = typing.get_type_hints(command.function, include_extras=True)
    call_parameter = find_call_parameter(command.function)
    args = {}
    for param in inspect.signature(command.function).parameters.values():
        if param.name == call_parameter:
            continue
        where = f"{command.function.__name__}({param.name})"
        if param.name not in hints:
            raise ValueError(f"{where}: needs a type hint")
        schema = TypeAdapter(hints[param.name]).json_schema()
        defs = schema.get("$defs", {})
        args[param.name] = _to_manifest_arg(
            _drop_none_option(schema, param.default, where), defs, where
        )
        if param.default is not param.empty:
            args[param.name]["optional"] = True
    if args:
        entry["args"] = args
    return entry


def find_call_parameter(function):
    """Returns the name of the function's parameter typed ``Call``, or None.

    The manifest leaves that parameter out, since the model never gives it.

    Args:
        function: The command function to inspect.

    Returns:
        The parameter's name, or None when no parameter is typed Call.
    """
    for name, hint in typing.get_type_hints(function).items():
        if name != "return" and hint is Call:
            return name
    return None


def _drop_none_option(schema, default, where):
    """Returns X's schema for a parameter typed ``X | None = None``.

    A schema that is not a union comes back as is. The manifest holds only
    X, because the broker refuses null; the function gets a value or its
    default None.

    Args:
        schema: The JSON Schema of the parameter's type hint.
        default: The parameter's default value.
        where: The function and parameter name, for error messages.

    Returns:
        The schema of X, or schema itself when it is not a union.

    Raises:
        ValueError: The parameter is any other union, ``X | None`` without
            the default None, or sets a key on the whole union, such as
            ``Field(default=...)``.
    """
    if "anyOf" not in schema:
        return schema
    unmapped = set(schema) - {"anyOf"} - _IGNORED_KEYS
    if unmapped:
        raise ValueError(
            f"{where}: the manifest cannot hold {sorted(unmapped)}"
        )
    options = [
        option for option in schema["anyOf"] if option != {"type": "null"}
    ]
    if default is not None or len(options) != 1:
        raise ValueError(f"{where}: a union must be X | None = None")
    return options[0]


def _to_manifest_arg(schema, defs, where):
    """Returns the manifest argument for one JSON Schema.

    The result is a dict with the argument's type and its limits.

    Args:
        schema: The JSON Schema to convert. A $ref is looked up in defs.
        defs: The $defs table that $ref names point into.
        where: The function and parameter path, such as ``plan(name)``,
            for error messages.

    Returns:
        The manifest argument as a dict.

    Raises:
        ValueError: The schema has no manifest form; the message starts
            with where, such as ``plan(name)``.
    """
    if "$ref" in schema:
        schema = defs[schema["$ref"].rsplit("/", 1)[-1]]
    kind = schema.get("type")
    if kind not in _MAPPED_KEYS:
        raise ValueError(f"{where}: the manifest has no type for {schema}")
    unmapped = set(schema) - _MAPPED_KEYS[kind] - _IGNORED_KEYS
    if unmapped:
        raise ValueError(
            f"{where}: the manifest cannot hold {sorted(unmapped)}"
        )
    missing = _REQUIRED_LIMITS.get(kind, set()) - set(schema)
    if missing:
        raise ValueError(f"{where}: needs a Field limit for {sorted(missing)}")
    if kind == "string":
        arg = {"type": "string", "max_length": schema["maxLength"]}
        if "minLength" in schema:
            arg["min_length"] = schema["minLength"]
        return arg
    if kind == "integer":
        return {
            "type": "integer",
            "min": schema["minimum"],
            "max": schema["maximum"],
        }
    if kind == "boolean":
        return {"type": "boolean"}
    if kind == "array":
        return {
            "type": "list",
            "items": _to_manifest_arg(schema["items"], defs, where),
            "max_items": schema["maxItems"],
        }
    required = set(schema.get("required", []))
    fields = {}
    for name, field in schema["properties"].items():
        fields[name] = _to_manifest_arg(field, defs, f"{where}.{name}")
        if name not in required:
            fields[name]["optional"] = True
    return {"type": "object", "fields": fields}
