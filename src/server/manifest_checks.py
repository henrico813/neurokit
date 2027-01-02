"""Reads a tool's manifest strictly and checks each call's arguments.

Read ``parse_and_validate`` and ``validate_args_against_fields`` first.
A manifest that would let a command run without limits is refused with
one line.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Optional

from neurokit.server.wire import (
    RawNumber,
    decode_one_json_value,
    is_json_text,
    is_shared_code,
    quote_like_go,
)

SPEC_V1 = 1
_MAX_MANIFEST_BYTES = 1 << 20


_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_INT_TEXT = re.compile(r"-?[0-9]+")

# Each pattern is used with fullmatch. A Python "$" also matches before
# a final newline, which Go's "$" does not.
_COMMAND_NAME = re.compile(r"[a-z][a-z0-9-]*")
_ARG_NAME = re.compile(r"[a-z][a-z0-9_]*")
_CODE_NAME = re.compile(r"[a-z]+(-[a-z]+)*")
_CHOICE_TYPES: Mapping[str, type] = {
    "string": str,
    "integer": int,
    "boolean": bool,
}


@dataclass(frozen=True)
class Arg:
    """One declared argument, as the manifest's ``args`` map holds it.

    ``min`` and ``max`` are an integer's bounds, None when undeclared;
    validation requires both for an integer without ``choices``.
    ``min_length`` 0 means no lower text bound, while ``max_length`` and
    ``max_items`` must be positive for a string without ``choices`` and
    a list. ``optional`` lets the argument be absent, ``nullable`` lets
    an optional argument accept JSON null, and ``choices`` lists the
    exact values a Literal argument allows.
    """

    type: str
    optional: bool = False
    nullable: bool = False
    choices: tuple[str | int | bool, ...] | None = None
    min_length: int = 0
    max_length: int = 0
    min: Optional[int] = None
    max: Optional[int] = None
    items: Optional["Arg"] = None
    max_items: int = 0
    fields: Mapping[str, "Arg"] = field(default_factory=dict)


@dataclass(frozen=True)
class Command:
    """One command's limits, flags and arguments.

    ``mutating`` commands change provider state, so their replies carry
    a write outcome. ``approval`` accepts an ``approval`` label from the
    caller for the audit entry, and only a mutating command may declare
    it. ``lock`` is "", "read" or "write"; "write" takes every handler
    slot. ``deadline_ms`` is the whole request budget in milliseconds,
    positive once validated. ``errors`` are codes a handler of this
    command may send beyond the shared ones.
    """

    mutating: bool = False
    lock: str = ""
    approval: bool = False
    max_body_bytes: int = 0
    max_response_bytes: int = 0
    deadline_ms: int = 0
    args: Mapping[str, Arg] = field(default_factory=dict)
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Manifest:
    """A whole manifest: its limits and commands.

    ``_read_manifest_fields`` builds it, so a command entry can be None
    until ``_validate_manifest`` refuses that; a manifest leaves
    ``parse_and_validate`` only once it passed every check.
    """

    name: str
    spec: int
    max_handlers: int
    commands: Mapping[str, Command]


class ManifestError(ValueError):
    """One line on why a manifest, or a request's args, was refused.

    ``neurokit mcp`` reports its message, since it catches ``ValueError``.
    """


def parse_and_validate(data: bytes) -> Manifest:
    """Checks the spec first, then decodes strictly, then checks each rule.

    A spec this version does not know is refused before strict decoding,
    so a newer manifest gets a spec error, not "unknown field". A
    missing spec reads as 0 and is refused the same way.

    Args:
        data: The manifest's raw bytes.

    Returns:
        The manifest, once every check has passed.

    Raises:
        ManifestError: When the spec is unsupported, the JSON nests too
            deeply, or a field or rule fails.
    """
    spec = _read_loose_spec(data)
    if spec is not None and spec != SPEC_V1:
        raise ManifestError(
            f"spec {spec} is not supported; this binary knows spec {SPEC_V1}"
        )
    value = decode_one_json_value(data, _MAX_MANIFEST_BYTES)
    # The readers and checks recurse once per nested argument, so a
    # value that decodes can still nest too deeply for them.
    try:
        manifest = _read_manifest_fields(value)
        _validate_manifest(manifest)
    except RecursionError:
        raise ManifestError("JSON nests too deeply") from None
    return manifest


def _parse_int(value: object) -> Optional[int]:
    """Returns value as an int when it is plain integer text within int64.

    It returns None instead of raising, so each caller words its own
    error or fallback.

    Args:
        value: A decoded JSON value, such as a RawNumber or a string.

    Returns:
        The integer, or None when value is not plain integer text within
        int64.
    """
    if isinstance(value, RawNumber) and _INT_TEXT.fullmatch(str(value)):
        number = int(value)
        if _INT64_MIN <= number <= _INT64_MAX:
            return number
    return None


def _describe_json_kind(value: object) -> str:
    """Names the JSON kind of value for a type error, such as ``number 5``.

    Two error messages use it, so each names a bad value by its JSON
    kind.

    Args:
        value: A decoded JSON value of any kind.

    Returns:
        The kind's name: boolean, number with its text, string, object,
        list, or null.
    """
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, RawNumber):
        return f"number {value}"
    if is_json_text(value):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "list"
    return "null"


def _join_path(parent: str, name: str) -> str:
    """Returns ``parent.name``, or name alone at the top level.

    Each error path passes through here, so a nested field and a list
    item are named the same way.

    Args:
        parent: The dotted path above name, or "" at the top level.
        name: The key or index to add to the path.

    Returns:
        The dotted path to name.
    """
    return f"{parent}.{name}" if parent else name


def _build_type_error(
    parent: str, name: str, type_word: str, value: object
) -> ManifestError:
    """Returns the error for a value of the wrong type.

    The path names every key and list index down to the value, as in
    ``field "commands.lookup.deadline_ms" must be integer, not string``.

    Args:
        parent: The dotted path above name, or "" at the top level.
        name: The key or index of the value.
        type_word: The type that the field must have, such as "integer".
        value: The value that was given, used to name its JSON kind.

    Returns:
        The error to raise. It names the field's path and the value's kind.
    """
    path = _join_path(parent, name)
    return ManifestError(
        f'field "{path}" must be {type_word}, not {_describe_json_kind(value)}'
    )


def _want_str(parent: str, name: str, given: Mapping[str, object]) -> str:
    """Reads one string field; JSON null leaves the empty string.

    A missing key reads the same as null, so an omitted field needs no
    entry in the manifest.

    Args:
        parent: The dotted path above name, used in error messages.
        name: The key to read from given.
        given: The object's lower-cased keys and their decoded values.

    Returns:
        The field's text, or "" when the key is missing or null.

    Raises:
        ManifestError: When the value is not text.
    """
    value = given.get(name)
    if value is None:
        return ""
    if is_json_text(value):
        return value
    raise _build_type_error(parent, name, "string", value)


def _want_bool(parent: str, name: str, given: Mapping[str, object]) -> bool:
    """Reads one boolean field; JSON null leaves false.

    A missing key reads the same as null, so an omitted field needs no
    entry in the manifest.

    Args:
        parent: The dotted path above name, used in error messages.
        name: The key to read from given.
        given: The object's lower-cased keys and their decoded values.

    Returns:
        The field's value, or False when the key is missing or null.

    Raises:
        ManifestError: When the value is not true or false.
    """
    value = given.get(name)
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    raise _build_type_error(parent, name, "boolean", value)


def _want_int(parent: str, name: str, given: Mapping[str, object]) -> int:
    """Reads one integer field, refusing a bool, a float text and a string.

    A missing key reads the same as null, so an omitted field needs no
    entry in the manifest.

    Args:
        parent: The dotted path above name, used in error messages.
        name: The key to read from given.
        given: The object's lower-cased keys and their decoded values.

    Returns:
        The field's whole number, or 0 when the key is missing or null.

    Raises:
        ManifestError: When the value is not a whole number within int64,
            such as a bool, a float or a string.
    """
    number = _parse_int(given.get(name))
    if number is not None:
        return number
    if name not in given or given[name] is None:
        return 0
    raise _build_type_error(parent, name, "integer", given.get(name))


def _read_optional_int(
    parent: str, name: str, given: Mapping[str, object]
) -> Optional[int]:
    """Reads one integer bound; a missing key or null leaves None.

    A missing bound stays None, unlike _want_int's 0, so validation can
    tell an undeclared bound from a zero one.

    Args:
        parent: The dotted path above name, for error messages.
        name: The key to read from given.
        given: The object's lower-cased keys and their decoded values.

    Returns:
        The bound as an int, or None when it is not declared.
    """
    if name not in given or given[name] is None:
        return None
    return _want_int(parent, name, given)


def _want_str_list(
    parent: str, name: str, given: Mapping[str, object]
) -> tuple[str, ...]:
    """Reads one string-list field; JSON null leaves it empty.

    A missing key reads the same as null, so an omitted field needs no
    entry in the manifest.

    Args:
        parent: The dotted path above name, used in error messages.
        name: The key to read from given.
        given: The object's lower-cased keys and their decoded values.

    Returns:
        The strings as a tuple, or an empty tuple when the key is missing
        or null.

    Raises:
        ManifestError: When the value is not a list, or an item in it is
            not text.
    """
    value = given.get(name)
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise _build_type_error(parent, name, "list of strings", value)
    for index, item in enumerate(value):
        if not is_json_text(item):
            raise _build_type_error(
                _join_path(parent, name), str(index), "string", item
            )
    return tuple(value)


def _lower_keys_or_refuse_unknown(
    value: Mapping[str, object], known: tuple[str, ...]
) -> dict[str, object]:
    """Returns the map's keys lower-cased, refusing one Go would not know.

    Each manifest object's keys pass through here, so a key matches its
    field in any letter case, as Go's JSON decoder does.

    Args:
        value: The decoded JSON object to read.
        known: The field names the object may use, in lower case.

    Returns:
        A new dict with each key lower-cased and its value unchanged.

    Raises:
        ManifestError: When a key is not one of known.
    """
    given: dict[str, object] = {}
    for key, member in value.items():
        lower = str(key).lower()
        if lower not in known:
            raise ManifestError(
                f"json: unknown field {quote_like_go(str(key))}"
            )
        given[lower] = member
    return given


def _reject_constant(name: str) -> object:
    """Refuses NaN, Infinity and -Infinity, which Go's decoder refuses.

    json.loads calls this for each constant, so it always raises.

    Args:
        name: The constant as the JSON text spells it.

    Returns:
        Nothing. The function always raises.

    Raises:
        ValueError: Always, for every constant.
    """
    raise ValueError(f"JSON has invalid constant {name}")


def _read_loose_spec(data: bytes) -> Optional[int]:
    """Returns the spec a loose read finds, or 0 when the object has none.

    The key matches in any letter case and the last match wins, as in the
    strict read. Returns None when the JSON will not decode or nests too
    deeply, the top level is not an object, or the spec is not a plain
    integer; the strict decode then reports the problem.

    Args:
        data: The raw manifest bytes, decoded as UTF-8 with bad bytes
            replaced.

    Returns:
        The spec as an int, 0 when the object has none, or None when the
        strict decode must report the problem.
    """
    try:
        value = json.loads(
            data.decode("utf-8", errors="replace"),
            parse_float=RawNumber,
            parse_int=RawNumber,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError):
        return None
    if not isinstance(value, Mapping):
        return None
    spec = None
    for key, member in value.items():
        if key.lower() == "spec":
            spec = member
    if spec is None:
        return 0
    return _parse_int(spec)


def _read_manifest_fields(value: object) -> Manifest:
    """Builds a Manifest from JSON, refusing unknown keys and bad types.

    An unknown key gets ``json: unknown field "<key>"``. A key matches its
    field without regard to case. A value of the wrong type gets
    ``field "<path>" must be <type>, not <JSON kind>``.

    Args:
        value: The decoded JSON value of the whole manifest.

    Returns:
        The manifest, with each command still unchecked. A command entry
        may be None until _validate_manifest refuses it.

    Raises:
        ManifestError: When the value is not a JSON object.
    """
    if not isinstance(value, Mapping):
        raise ManifestError(
            "the top level must be a JSON object, "
            f"not {_describe_json_kind(value)}"
        )
    given = _lower_keys_or_refuse_unknown(
        value,
        (
            "name",
            "spec",
            "max_handlers",
            "commands",
        ),
    )
    return Manifest(
        name=_want_str("", "name", given),
        spec=_want_int("", "spec", given),
        max_handlers=_want_int("", "max_handlers", given),
        commands=_read_commands(given),
    )


def _read_commands(given: Mapping[str, object]) -> dict[str, object]:
    """Reads the commands map, keeping a JSON null entry as None.

    A null command entry stays None, so _validate_manifest refuses it
    under the command's name.

    Args:
        given: The manifest's lower-cased keys and their decoded values.

    Returns:
        Each command name mapped to its Command, or to None for a null
        entry.

    Raises:
        ManifestError: When commands is not an object, or an entry is
            neither null nor an object.
    """
    value = given.get("commands")
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _build_type_error("", "commands", "object", value)
    commands: dict[str, object] = {}
    for name, entry in value.items():
        if entry is None:
            commands[str(name)] = None
        elif not isinstance(entry, Mapping):
            raise _build_type_error("commands", str(name), "object", entry)
        else:
            commands[str(name)] = _read_command(f"commands.{name}", entry)
    return commands


def _read_command(path: str, value: Mapping[str, object]) -> Command:
    """Reads the command at path, such as ``commands.lookup``.

    Its path prefixes every error inside the command, such as
    commands.lookup.deadline_ms.

    Args:
        path: The dotted path of the command, used in error messages.
        value: The command's decoded JSON object.

    Returns:
        The command with its fields read.
    """
    given = _lower_keys_or_refuse_unknown(
        value,
        (
            "mutating",
            "lock",
            "approval",
            "max_body_bytes",
            "max_response_bytes",
            "deadline_ms",
            "args",
            "errors",
        ),
    )
    return Command(
        mutating=_want_bool(path, "mutating", given),
        lock=_want_str(path, "lock", given),
        approval=_want_bool(path, "approval", given),
        max_body_bytes=_want_int(path, "max_body_bytes", given),
        max_response_bytes=_want_int(path, "max_response_bytes", given),
        deadline_ms=_want_int(path, "deadline_ms", given),
        args=_read_args(path, given),
        errors=_want_str_list(path, "errors", given),
    )


def _read_args(path: str, given: Mapping[str, object]) -> dict[str, Arg]:
    """Reads the args map of the command at path.

    A null entry becomes an Arg with no type, which
    _validate_declared_args refuses.

    Args:
        path: The dotted path of the command, used in error messages.
        given: The command's lower-cased keys and their decoded values.

    Returns:
        Each argument name mapped to its Arg, or to an Arg with no type
        for a null entry.

    Raises:
        ManifestError: When args is not an object, or an entry is neither
            null nor an object.
    """
    value = given.get("args")
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _build_type_error(path, "args", "object", value)
    args: dict[str, Arg] = {}
    for name, entry in value.items():
        if entry is None:
            args[str(name)] = Arg(type="")
        elif not isinstance(entry, Mapping):
            raise _build_type_error(f"{path}.args", str(name), "object", entry)
        else:
            args[str(name)] = _read_arg(f"{path}.args.{name}", entry)
    return args


def _read_arg(path: str, value: Mapping[str, object]) -> Arg:
    """Reads the Arg at path, keeping a JSON null bound as None.

    Top-level arguments, list items and object fields all pass through
    here, so each reads its bounds the same way.

    Args:
        path: The dotted path of the argument, used in error messages.
        value: The argument's decoded JSON object.

    Returns:
        The declared argument with its fields read.
    """
    given = _lower_keys_or_refuse_unknown(
        value,
        (
            "type",
            "optional",
            "nullable",
            "choices",
            "min_length",
            "max_length",
            "min",
            "max",
            "items",
            "max_items",
            "fields",
        ),
    )
    return Arg(
        type=_want_str(path, "type", given),
        optional=_want_bool(path, "optional", given),
        nullable=_want_bool(path, "nullable", given),
        choices=_read_choices(path, given),
        min_length=_want_int(path, "min_length", given),
        max_length=_want_int(path, "max_length", given),
        min=_read_optional_int(path, "min", given),
        max=_read_optional_int(path, "max", given),
        items=_read_items(path, given),
        max_items=_want_int(path, "max_items", given),
        fields=_read_arg_fields(path, given),
    )


def _read_choices(
    path: str, given: Mapping[str, object]
) -> tuple[str | int | bool, ...] | None:
    """Reads one choices list; a missing key or null leaves None.

    An empty list stays an empty tuple so validation refuses it instead
    of treating it as undeclared.

    Args:
        path: The dotted path of the argument, used in error messages.
        given: The argument's lower-cased keys and decoded values.

    Returns:
        The parsed choices tuple, or None when choices is absent or null.

    Raises:
        ManifestError: When choices is not a list or holds a value other
            than a string, int64 integer or boolean.
    """
    value = given.get("choices")
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        field_path = _join_path(path, "choices")
        raise ManifestError(
            f'field "{field_path}" must be list, '
            f"not {_describe_json_kind(value)}"
        )
    parsed: list[str | int | bool] = []
    for index, item in enumerate(value):
        if isinstance(item, bool):
            parsed.append(item)
        elif is_json_text(item):
            parsed.append(item)
        else:
            number = _parse_int(item)
            if number is None:
                item_path = _join_path(_join_path(path, "choices"), str(index))
                raise ManifestError(
                    f'field "{item_path}" must be string, integer or boolean, '
                    f"not {_describe_json_kind(item)}"
                )
            parsed.append(number)
    return tuple(parsed)


def _read_items(path: str, given: Mapping[str, object]) -> Optional[Arg]:
    """Reads the items of the list argument at path; JSON null is None.

    A list argument with no items entry gets None, which validation
    refuses.

    Args:
        path: The dotted path of the list argument, used in error messages.
        given: The list argument's lower-cased keys and decoded values.

    Returns:
        The Arg for each item, or None when items is missing or null.

    Raises:
        ManifestError: When items is not an object.
    """
    value = given.get("items")
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise _build_type_error(path, "items", "object", value)
    return _read_arg(f"{path}.items", value)


def _read_arg_fields(path: str, given: Mapping[str, object]) -> dict[str, Arg]:
    """Reads the fields map of the object argument at path.

    A null field entry becomes an Arg with no type, which validation
    refuses.

    Args:
        path: The dotted path of the object argument, used in error
            messages.
        given: The object argument's lower-cased keys and decoded values.

    Returns:
        Each field name mapped to its Arg, or to an Arg with no type for
        a null entry.

    Raises:
        ManifestError: When fields is not an object, or an entry is
            neither null nor an object.
    """
    value = given.get("fields")
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise _build_type_error(path, "fields", "object", value)
    fields: dict[str, Arg] = {}
    for name, entry in value.items():
        if entry is None:
            fields[str(name)] = Arg(type="")
        elif not isinstance(entry, Mapping):
            raise _build_type_error(
                f"{path}.fields", str(name), "object", entry
            )
        else:
            fields[str(name)] = _read_arg(f"{path}.fields.{name}", entry)
    return fields


def _validate_manifest(manifest: Manifest) -> None:
    """Raises ManifestError for the first missing field or bad command.

    Commands are checked in sorted order, so the first error is the same
    on every run.

    Args:
        manifest: The manifest that _read_manifest_fields built.

    Raises:
        ManifestError: For the first missing field or a command that
            breaks a rule.
    """
    if manifest.name == "":
        raise ManifestError("name is required")
    if manifest.max_handlers <= 0:
        raise ManifestError("max_handlers must be positive")
    if not manifest.commands:
        raise ManifestError("commands must not be empty")
    for name in sorted(manifest.commands):
        try:
            _validate_command(name, manifest.commands[name], manifest.spec)
        except ManifestError as exc:
            raise ManifestError(
                f"command {quote_like_go(name)}: {exc}"
            ) from None


def _validate_command(name: str, command: object, spec: int) -> None:
    """Raises ManifestError when one command breaks a rule.

    _validate_manifest calls it in sorted order and adds the command's
    name to each refusal.

    Args:
        name: The command's key in the manifest's commands map.
        command: The command to check, or None when its entry is null.
        spec: The manifest's spec, which decides the shared error codes.

    Raises:
        ManifestError: When the name, a limit, a flag, an error code or an
            argument breaks its rule.
    """
    if command is None:
        raise ManifestError("must be an object")
    assert isinstance(command, Command)
    if not _COMMAND_NAME.fullmatch(name):
        raise ManifestError(
            "name must be lowercase letters, digits and hyphens"
        )
    if command.max_body_bytes <= 0:
        raise ManifestError("max_body_bytes must be positive")
    if command.max_response_bytes <= 0:
        raise ManifestError("max_response_bytes must be positive")
    if command.deadline_ms <= 0:
        raise ManifestError("deadline_ms must be positive")
    if command.approval and not command.mutating:
        raise ManifestError("approval is allowed only on a mutating command")
    if command.lock not in ("", "read", "write"):
        raise ManifestError(
            f"lock must be read or write, not {quote_like_go(command.lock)}"
        )
    for code in command.errors:
        if not _CODE_NAME.fullmatch(code) or is_shared_code(code, spec):
            raise ManifestError(
                f"cannot declare error code {quote_like_go(code)}"
            )
    if "approval" in command.args:
        raise ManifestError(
            'argument name "approval" is reserved for the audit label'
        )
    for reserved in ("help", "h"):
        if reserved in command.args:
            raise ManifestError(
                f"argument name {quote_like_go(reserved)} is reserved, "
                "since neurokit 1.x's run command used it for --help"
            )
    _validate_declared_args(command.args)


def _validate_declared_args(fields: Mapping[str, Arg]) -> None:
    """Raises ManifestError for a bad argument name, type or bound.

    Object fields pass through here too, so a nested field meets the same
    name and bound rules as a top-level argument.

    Args:
        fields: The declared args, keyed by argument name.

    Raises:
        ManifestError: When an argument's name, type or bounds are bad.
    """
    for name in sorted(fields):
        if not _ARG_NAME.fullmatch(name):
            raise ManifestError(
                f"argument {quote_like_go(name)}: name must be lowercase "
                f"letters, digits and underscores"
            )
        try:
            _validate_arg_type_and_bounds(fields[name])
        except ManifestError as exc:
            raise ManifestError(f"argument {name}: {exc}") from None


def _validate_arg_type_and_bounds(arg: Arg) -> None:
    """Raises ManifestError when an argument's declaration breaks a rule.

    It runs once when the manifest loads, so _validate_arg_value can use
    each bound without checking it.

    Args:
        arg: The declared argument, with its type and bounds.

    Raises:
        ManifestError: When the type is unknown, its bounds are missing or
            inconsistent, its choices break a rule, or it is nullable but
            not optional.
    """
    if arg.nullable and not arg.optional:
        raise ManifestError("nullable is allowed only on an optional argument")
    if arg.choices is not None:
        _validate_arg_choices(arg)
        return
    match arg.type:
        case "string":
            if arg.max_length <= 0:
                raise ManifestError("string needs a positive max_length")
            if arg.min_length < 0 or arg.min_length > arg.max_length:
                raise ManifestError(
                    "string min_length must be from 0 to max_length"
                )
        case "integer":
            if arg.min is None or arg.max is None or arg.min > arg.max:
                raise ManifestError(
                    "integer needs min and max, with min no greater than max"
                )
        case "boolean":
            pass
        case "list":
            if arg.items is None or arg.max_items <= 0:
                raise ManifestError(
                    "list needs items and a positive max_items"
                )
            _validate_arg_type_and_bounds(arg.items)
        case "object":
            if not arg.fields:
                raise ManifestError("object needs fields")
            _validate_declared_args(arg.fields)
        case _:
            raise ManifestError(f"unsupported type {quote_like_go(arg.type)}")


def _validate_arg_choices(arg: Arg) -> None:
    """Raises ManifestError when declared choices break a manifest rule.

    Choices replace length and numeric bounds, so combining them with
    either is refused.

    Args:
        arg: The declared argument whose choices are checked.

    Raises:
        ManifestError: When the type cannot hold choices, choices is
            empty, an item has the wrong type, or bounds are also set.
    """
    if arg.type not in _CHOICE_TYPES:
        raise ManifestError(
            "choices is allowed only on string, integer or boolean"
        )
    if not arg.choices:
        raise ManifestError("choices must not be empty")
    expected = _CHOICE_TYPES[arg.type]
    if any(type(choice) is not expected for choice in arg.choices):
        raise ManifestError(f"choices must all be {arg.type}")
    is_string = arg.type == "string"
    has_length_bounds = arg.min_length != 0 or arg.max_length != 0
    if is_string and has_length_bounds:
        raise ManifestError("choices cannot be combined with length limits")
    is_integer = arg.type == "integer"
    has_number_bounds = arg.min is not None or arg.max is not None
    if is_integer and has_number_bounds:
        raise ManifestError("choices cannot be combined with min or max")


def validate_args_against_fields(
    fields: Mapping[str, Arg], values: Mapping[str, object]
) -> None:
    """Checks each given key in sorted order, then each missing argument.

    Each given key is refused as soon as it is unknown or out of bounds,
    so a bad ``alpha`` is reported before an unknown ``zeta``. Only then
    is a missing argument that is not optional refused, also in sorted
    order.

    Args:
        fields: The declared args, keyed by argument name.
        values: The given args, keyed by argument name.

    Raises:
        ManifestError: When a given argument is unknown or out of bounds,
            or a required argument is missing.
    """
    for name in sorted(values):
        arg = fields.get(name)
        if arg is None:
            raise ManifestError(f"unknown argument {quote_like_go(name)}")
        _validate_arg_value(name, arg, values[name])
    for name in sorted(fields):
        if name not in values and not fields[name].optional:
            raise ManifestError(f"{name} is required")


def _validate_arg_value(name: str, arg: Arg, value: object) -> None:
    """Raises ManifestError when one value breaks its argument's rules.

    An integer argument takes a RawNumber that holds a whole number. It
    refuses a bool and a float text, as Go refuses ``true``, ``1.0`` and
    ``1e2``.

    JSON null passes only on a nullable argument. An argument with
    choices takes only one of them, with its exact JSON type.

    Args:
        name: The argument's name, used in the error message.
        arg: The declared argument that the value must meet.
        value: The decoded JSON value that was given.

    Raises:
        ManifestError: When the value breaks the argument's type, bounds or
            choices.
    """
    is_null = value is None
    if is_null and arg.nullable:
        return
    if arg.choices is not None:
        if not _is_allowed_choice(arg, value):
            allowed = ", ".join(
                json.dumps(choice, ensure_ascii=False)
                for choice in arg.choices
            )
            raise ManifestError(f"{name} must be one of {allowed}")
        return
    match arg.type:
        case "string":
            if not _is_text_within(value, arg.min_length, arg.max_length):
                raise ManifestError(f"{name} must be {describe_text(arg)}")
        case "integer":
            number = _parse_int(value)
            if number is None or not arg.min <= number <= arg.max:
                raise ManifestError(
                    f"{name} must be a whole number from {arg.min} to {arg.max}"
                )
        case "boolean":
            if not isinstance(value, bool):
                raise ManifestError(f"{name} must be true or false")
        case "list":
            if (
                not isinstance(value, (list, tuple))
                or len(value) > arg.max_items
            ):
                raise ManifestError(
                    f"{name} must be a list of at most {arg.max_items} items"
                )
            for item in value:
                _validate_arg_value(name, arg.items, item)
        case "object":
            if not isinstance(value, Mapping):
                raise ManifestError(f"{name} must be an object")
            validate_args_against_fields(arg.fields, value)
        case _:
            raise ManifestError(
                f"{name} has unsupported type {quote_like_go(arg.type)}"
            )


def _is_allowed_choice(arg: Arg, value: object) -> bool:
    """Tells whether value matches one of arg's declared choices.

    Checks the exact JSON type before membership so Python's ``True == 1``
    never lets a boolean match an integer choice.

    Args:
        arg: The declared argument with non-empty ``choices``.
        value: The decoded JSON value to test.

    Returns:
        True when value has the argument's type and is in choices.
    """
    if arg.type == "string":
        return is_json_text(value) and value in arg.choices
    if arg.type == "integer":
        number = _parse_int(value)
        return number is not None and number in arg.choices
    if arg.type == "boolean":
        return isinstance(value, bool) and value in arg.choices
    return False


def _is_text_within(value: object, min_length: int, max_length: int) -> bool:
    """Tells whether value is text of min_length to max_length characters.

    Only JSON text passes, so a number never counts as a string, even
    when its digits would fit the length.

    Args:
        value: The decoded JSON value to test, of any kind.
        min_length: The fewest characters the text may have.
        max_length: The most characters the text may have.

    Returns:
        True when value is text within those lengths, else False.
    """
    return is_json_text(value) and min_length <= len(value) <= max_length


def describe_text(arg: Arg) -> str:
    """Returns a string argument's limits as a phrase for an error.

    The CLI help also uses it, so help and refusals name a string's
    limits the same way.

    Args:
        arg: The string argument whose limits are described.

    Returns:
        The limits in words, such as "text of at most 20 characters".
    """
    if arg.min_length > 0:
        return f"text of {arg.min_length} to {arg.max_length} characters"
    return f"text of at most {arg.max_length} characters"
