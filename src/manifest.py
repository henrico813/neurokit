"""Builds a manifest from a Tool, reading limits through pydantic.

Each parameter's type hint, such as ``Annotated[str, Field(max_length=200)]``,
becomes pydantic's JSON Schema, which maps onto a manifest argument. A limit
the manifest cannot hold, such as ``pattern``, is refused, never dropped.
"""

import inspect
import json
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum

from pydantic import BaseModel, TypeAdapter

from neurokit.context import Call

# The manifest format version; the manifest check refuses any other.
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
# The primitive JSON Schema types that may declare Literal choices.
_CHOICE_TYPES: Mapping[str, type] = {
    "string": str,
    "integer": int,
    "boolean": bool,
}
# Keys that limit nothing. ``default`` is not listed, so
# ``Field(default=...)`` is refused, while a Python default on the
# parameter works and makes the argument optional.
_IGNORED_KEYS = {"type", "title", "description", "$defs"}


@dataclass(frozen=True)
class CommandArg:
    """One checked argument parsed from a command's type hints.

    Both ``build_command_entry`` and ``neurokit tools`` read this shape,
    so both enforce the same hint rules. ``description``, ``has_default``
    and ``default`` go only into the tools file.
    """

    type: str
    optional: bool = False
    nullable: bool = False
    choices: tuple[str | int | bool, ...] | None = None
    min_length: int | None = None
    max_length: int | None = None
    min: int | None = None
    max: int | None = None
    items: "CommandArg | None" = None
    max_items: int | None = None
    fields: Mapping[str, "CommandArg"] = field(default_factory=dict)
    description: str | None = None
    has_default: bool = False
    default: object = None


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


def build_manifest(tool):
    """Returns the manifest as a dict, with each command's limits.

    A parameter with no manifest form makes the build raise ValueError,
    with a one-line message such as
    ``f(name): the manifest cannot hold ['pattern']``.

    Args:
        tool: The Tool whose name, settings and commands go into the
            manifest.

    Returns:
        The manifest as a dict, with each command's entry keyed by its
        name.
    """
    return {
        "name": tool.name,
        "spec": _SPEC,
        "max_handlers": tool.max_handlers,
        "commands": {
            name: build_command_entry(command)
            for name, command in sorted(tool.commands.items())
        },
    }


def build_command_entry(command):
    """Returns one command's manifest entry, with args from its type hints.

    The parameter typed ``Call`` is left out, since the model never gives it,
    and settings left at their defaults stay out as in a hand-written
    manifest. Any hint error from ``build_command_args`` passes through
    unchanged.

    Args:
        command: The Command, with its function and its settings.

    Returns:
        The command's entry. It has an args key only when the function
        takes parameters that the model fills in.
    """
    entry = _ManifestCommand(**command.settings).model_dump(
        exclude_defaults=True
    )
    parsed = build_command_args(command.function)
    if parsed:
        entry["args"] = {
            name: _to_manifest_arg(arg) for name, arg in parsed.items()
        }
    return entry


def build_command_args(
    function: Callable[..., object],
) -> dict[str, CommandArg]:
    """Returns each non-Call parameter parsed into a checked CommandArg.

    Args:
        function: The command function whose parameters to inspect.

    Returns:
        Each parameter name mapped to its checked CommandArg, in
        signature order.

    Raises:
        ValueError: A parameter has no type hint, uses an unsupported
            hint or union, sets default None without ``| None``, or uses
            a non-JSON default value.
    """
    hints = typing.get_type_hints(function, include_extras=True)
    call_parameter = find_call_parameter(function)
    args: dict[str, CommandArg] = {}
    for param in inspect.signature(function).parameters.values():
        if param.name == call_parameter:
            continue
        where = f"{function.__name__}({param.name})"
        if param.name not in hints:
            raise ValueError(f"{where}: needs a type hint")
        hint = hints[param.name]
        is_enum_class = _is_enum_class(hint)
        holds_enum_member = _holds_enum_literal(hint)
        if is_enum_class or holds_enum_member:
            raise ValueError(f"{where}: the manifest cannot hold ['enum']")
        schema = TypeAdapter(hint).json_schema()
        defs = schema.get("$defs", {})
        inner, nullable, outer_desc = _drop_none_option(
            schema, param.default, where
        )
        arg = _parse_arg_schema(inner, defs, where)
        if outer_desc:
            arg = replace(arg, description=outer_desc)
        if param.default is not param.empty:
            is_none_default = param.default is None
            if is_none_default and not nullable:
                raise ValueError(
                    f"{where}: default None needs X | None = None"
                )
            arg = replace(
                arg,
                optional=True,
                nullable=nullable,
                has_default=True,
                default=_normalize_default(param.default, where),
            )
        args[param.name] = arg
    return args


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


def _is_enum_class(hint: object) -> bool:
    """Returns whether hint is an Enum class, which pydantic writes inline.

    Args:
        hint: A parameter's type hint, with any Annotated extras.

    Returns:
        True for a bare Enum class such as ``Color``, else False.
    """
    return isinstance(hint, type) and issubclass(hint, Enum)


def _holds_enum_literal(hint: object) -> bool:
    """Returns whether a Literal inside hint holds an Enum member.

    Pydantic writes ``Literal[Color.RED]`` inline as the plain value, so
    the function would get ``"red"``, never ``Color.RED``.

    Args:
        hint: A parameter's type hint, with any Annotated extras.

    Returns:
        True when a Literal in hint, or in a union, list or TypedDict
        field inside it, holds an Enum member, else False.
    """
    if typing.get_origin(hint) is typing.Literal:
        values = typing.get_args(hint)
        return any(isinstance(value, Enum) for value in values)
    if typing.is_typeddict(hint):
        field_hints = typing.get_type_hints(hint, include_extras=True)
        return any(_holds_enum_literal(item) for item in field_hints.values())
    return any(_holds_enum_literal(item) for item in typing.get_args(hint))


def _drop_none_option(
    schema: dict, default: object, where: str
) -> tuple[dict, bool, str | None]:
    """Returns X's schema, whether it is nullable, and its outer description.

    A schema that is not a union comes back as is with nullable false. For
    ``X | None = None``, the manifest marks the argument nullable so JSON
    null passes None. Any other union, or a default other than None, is
    refused.

    Args:
        schema: The JSON Schema of the parameter's type hint.
        default: The parameter's default value.
        where: The function and parameter name, for error messages.

    Returns:
        A tuple of the unwrapped schema, whether the parameter accepts
        null, and any description set on the outer union.

    Raises:
        ValueError: The parameter is any other union, ``X | None`` without
            the default None, or sets a key on the whole union, such as
            ``Field(default=...)``.
    """
    if "anyOf" not in schema:
        return schema, False, None
    unmapped = set(schema) - {"anyOf"} - _IGNORED_KEYS
    if unmapped:
        raise ValueError(
            f"{where}: the manifest cannot hold {sorted(unmapped)}"
        )
    options = [
        option for option in schema["anyOf"] if option != {"type": "null"}
    ]
    is_non_none_default = default is not None
    is_not_single_option = len(options) != 1
    if is_non_none_default or is_not_single_option:
        raise ValueError(f"{where}: a union must be X | None = None")
    return options[0], True, _read_description(schema)


def _parse_arg_schema(schema: dict, defs: dict, where: str) -> CommandArg:
    """Returns the checked CommandArg for one JSON Schema node.

    Args:
        schema: The JSON Schema to convert. A $ref is looked up in defs.
        defs: The $defs table that $ref names point into.
        where: The function and parameter path, such as ``plan(name)``,
            for error messages.

    Returns:
        The parsed CommandArg with type, limits, choices and description.

    Raises:
        ValueError: The schema has no manifest form; the message starts
            with where, such as ``plan(name)``.
    """
    if "$ref" in schema:
        unmapped = set(schema) - {"$ref"} - _IGNORED_KEYS
        if unmapped:
            raise ValueError(
                f"{where}: the manifest cannot hold {sorted(unmapped)}"
            )
        outer_desc = _read_description(schema)
        target = defs[schema["$ref"].rsplit("/", 1)[-1]]
        # Pydantic writes an Enum class as a $ref, except as a bare hint,
        # which build_command_args refuses. The function would get the
        # plain value, never the Enum member.
        enum_keys = sorted({"enum", "const"} & set(target))
        if enum_keys:
            raise ValueError(f"{where}: the manifest cannot hold {enum_keys}")
        arg = _parse_arg_schema(target, defs, where)
        return replace(arg, description=outer_desc) if outer_desc else arg
    kind = schema.get("type")
    if kind not in _MAPPED_KEYS:
        raise ValueError(f"{where}: the manifest has no type for {schema}")
    has_enum = "enum" in schema
    has_const = "const" in schema
    if has_enum or has_const:
        return _parse_choice_arg(schema, kind, where)
    unmapped = set(schema) - _MAPPED_KEYS[kind] - _IGNORED_KEYS
    if unmapped:
        raise ValueError(
            f"{where}: the manifest cannot hold {sorted(unmapped)}"
        )
    missing = _REQUIRED_LIMITS.get(kind, set()) - set(schema)
    if missing:
        raise ValueError(f"{where}: needs a Field limit for {sorted(missing)}")
    description = _read_description(schema)
    if kind == "string":
        return CommandArg(
            type="string",
            max_length=schema["maxLength"],
            min_length=schema.get("minLength"),
            description=description,
        )
    if kind == "integer":
        return CommandArg(
            type="integer",
            min=schema["minimum"],
            max=schema["maximum"],
            description=description,
        )
    if kind == "boolean":
        return CommandArg(type="boolean", description=description)
    if kind == "array":
        return CommandArg(
            type="list",
            items=_parse_arg_schema(schema["items"], defs, where),
            max_items=schema["maxItems"],
            description=description,
        )
    required = set(schema.get("required", []))
    fields = {}
    for name, field_schema in schema["properties"].items():
        parsed = _parse_arg_schema(field_schema, defs, f"{where}.{name}")
        if name not in required:
            parsed = replace(parsed, optional=True)
        fields[name] = parsed
    return CommandArg(type="object", fields=fields, description=description)


def _parse_choice_arg(schema: dict, kind: str, where: str) -> CommandArg:
    """Returns a CommandArg for a Literal schema with enum or const.

    Args:
        schema: The JSON Schema holding ``enum`` or ``const``.
        kind: The schema's JSON type name.
        where: The function and parameter path, for error messages.

    Returns:
        The parsed CommandArg with its choices tuple and description.

    Raises:
        ValueError: The type cannot hold choices, extra constraint keys
            are present, or a choice has the wrong Python type.
    """
    if kind not in _CHOICE_TYPES:
        bad = sorted({"enum", "const"} & set(schema))
        raise ValueError(f"{where}: the manifest cannot hold {bad}")
    choice_key = "enum" if "enum" in schema else "const"
    unmapped = set(schema) - {choice_key} - _IGNORED_KEYS
    if unmapped:
        raise ValueError(
            f"{where}: the manifest cannot hold {sorted(unmapped)}"
        )
    raw = schema["enum"] if choice_key == "enum" else [schema["const"]]
    expected = _CHOICE_TYPES[kind]
    is_empty = not raw
    has_wrong_type = any(type(item) is not expected for item in raw)
    if is_empty or has_wrong_type:
        raise ValueError(f"{where}: the manifest has no type for {schema}")
    return CommandArg(
        type=kind,
        choices=tuple(raw),
        description=_read_description(schema),
    )


def _read_description(schema: dict) -> str | None:
    """Returns a non-empty description from schema, or None.

    Args:
        schema: One JSON Schema node.

    Returns:
        The description string when non-empty, otherwise None.
    """
    description = schema.get("description")
    is_text = isinstance(description, str)
    if is_text and description:
        return description
    return None


def _normalize_default(value: object, where: str) -> object:
    """Returns value as a plain JSON value for the tools file.

    Converts a tuple default such as ``()`` to a list and refuses
    non-JSON defaults or NaN and Infinity.

    Args:
        value: The Python parameter default value.
        where: The function and parameter name, for error messages.

    Returns:
        The default value decoded back from strict JSON.

    Raises:
        ValueError: When value cannot be written as strict JSON.
    """
    try:
        encoded = json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{where}: default must be a JSON value") from error
    return json.loads(encoded)


def _to_manifest_arg(arg: CommandArg) -> dict:
    """Returns one manifest argument dict from a parsed CommandArg.

    Args:
        arg: The checked argument parsed from a command's type hints.

    Returns:
        The manifest argument dict with type, limits, choices and
        optional or nullable flags.
    """
    if arg.choices is not None:
        result: dict[str, object] = {
            "type": arg.type,
            "choices": list(arg.choices),
        }
    elif arg.type == "string":
        result = {"type": "string", "max_length": arg.max_length}
        if arg.min_length is not None:
            result["min_length"] = arg.min_length
    elif arg.type == "integer":
        result = {"type": "integer", "min": arg.min, "max": arg.max}
    elif arg.type == "boolean":
        result = {"type": "boolean"}
    elif arg.type == "list":
        result = {
            "type": "list",
            "items": _to_manifest_arg(arg.items),
            "max_items": arg.max_items,
        }
    else:
        result = {
            "type": "object",
            "fields": {
                name: _to_manifest_arg(field_arg)
                for name, field_arg in arg.fields.items()
            },
        }
    if arg.optional:
        result["optional"] = True
    if arg.nullable:
        result["nullable"] = True
    return result
