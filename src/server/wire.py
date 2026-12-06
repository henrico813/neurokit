"""What a handler writes on the answer pipe, and how it is read.

Holds the reply, the shared codes and the write outcome. Start with
these three calls: ``decode_one_json_value`` reads a call's arguments,
``decode_reply`` reads a handler's answer on the answer pipe, and
``mark_unclear_change_as_unknown`` settles an unclear write pair before
it goes out. The rest are private scanners. The module imports nothing
from neurokit, so the server modules can import it without a cycle.
"""

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

# Each shared code and the HTTP status a 1.x broker sent with it. None
# means no broker sent it.
_SHARED_CODE_STATUSES: Mapping[str, int | None] = {
    "invalid-request": 400,
    "forbidden": 403,
    "not-found": 404,
    "method-not-allowed": 405,
    "request-too-large": 413,
    "unexpected": 500,
    "provider-unavailable": 502,
    "provider-rejected": 502,
    "change-unknown": 502,
    "verification-failed": 502,
    "spec-mismatch": 400,
    "not-ready": 503,
    "deadline-exceeded": 504,
    "broker-unavailable": None,
}


class WriteState(StrEnum):
    """How far a mutating command's change got.

    decode_reply refuses any write text that is not one of these values.
    """

    UNKNOWN = "unknown"
    NOT_SENT = "not-sent"
    SENT = "sent"
    VERIFIED = "verified"


@dataclass(frozen=True)
class ErrorDetail:
    """The code and plain-words message of a failed call.

    A reply holds one only when the call failed.
    """

    code: str
    message: str
    request_id: str | None = None


@dataclass(frozen=True)
class Reply:
    """The body of every reply and every handler answer.

    ``result`` is the raw JSON text, kept as sent, because the Go binary
    passes a handler's result on without reading its numbers. It is None
    only when the key is absent; ``"result": null`` counts as present.
    """

    result: bytes | None = None
    error: ErrorDetail | None = None
    write: WriteState | None = None


class RawNumber(str):
    """A JSON number's text, kept so it is written back unchanged.

    The decoder returns every number as this type, so the digits the
    caller sent reach the output unchanged.
    """


def is_json_text(value: object) -> bool:
    """Tells whether value is a JSON string, and not a number in disguise.

    RawNumber is a str subclass, so isinstance alone would accept a number.

    Args:
        value: Any decoded JSON value, or another object.

    Returns:
        True for a str that is not a RawNumber, otherwise False.
    """
    return isinstance(value, str) and not isinstance(value, RawNumber)


class JsonError(ValueError):
    """Why a JSON value was refused.

    Each decoding function in this module raises it, so a caller catches
    this one type for any refused JSON.
    """


def is_shared_code(code: str, spec: int) -> bool:
    """Tells whether code is a shared code, which no tool may declare.

    Only spec 1 has a table of shared codes, so other specs are refused.

    Args:
        code: The error code to check.
        spec: The spec version that the manifest declares.

    Returns:
        True when code is one of the shared codes, otherwise False.

    Raises:
        ValueError: When spec is not 1.
    """
    if spec == 1:
        return code in _SHARED_CODE_STATUSES
    raise ValueError(f"spec {spec} is not supported")


def _parse_write_state(text: str) -> WriteState:
    """Returns the write state, or raises ValueError for "Sent" or "done".

    The states are lowercase, so a capitalized spelling is refused.

    Args:
        text: The write text from a reply.

    Returns:
        The matching WriteState.

    Raises:
        ValueError: When text is not unknown, not-sent, sent or verified.
    """
    try:
        return WriteState(text)
    except ValueError:
        raise ValueError(
            f"write {quote_like_go(text)} is not unknown, not-sent, sent or verified"
        ) from None


def mark_unclear_change_as_unknown(
    code: str | None, write: WriteState | None
) -> tuple[str | None, WriteState | None]:
    """Returns change-unknown and unknown when the pair is unclear.

    Unclear means a write that is missing or already unknown, a code of
    change-unknown, a success that was only sent, verification-failed
    without sent, or an error with verified. Otherwise returns the pair
    unchanged. Callers retry not-sent and trust verified, so neither may
    be a guess.

    Args:
        code: The reply's error code, or None when there is no error.
        write: The reply's write state, or None when it reports none.

    Returns:
        The code and write pair, changed to change-unknown and unknown
        when unclear, or returned unchanged.
    """
    code_text = code or ""
    write_unreported = write not in (
        WriteState.NOT_SENT,
        WriteState.SENT,
        WriteState.VERIFIED,
    )
    code_says_unknown = code_text == "change-unknown"
    success_only_sent = code_text == "" and write == WriteState.SENT
    verification_failed_unsent = (
        code_text == "verification-failed" and write != WriteState.SENT
    )
    error_with_verified = code_text != "" and write == WriteState.VERIFIED
    if (
        write_unreported
        or code_says_unknown
        or success_only_sent
        or verification_failed_unsent
        or error_with_verified
    ):
        return "change-unknown", WriteState.UNKNOWN
    return code, write


def decode_one_json_value(data: bytes, max_bytes: int) -> object:
    """Returns the one JSON value in data, or raises JsonError.

    Refuses more than max_bytes, ``null``, and data after the value,
    with the Go messages ``JSON is larger than <n> bytes``, ``JSON is
    null`` and ``data follows the JSON value``. Numbers come back as
    RawNumber. A duplicate key keeps its last value, and invalid UTF-8
    becomes U+FFFD, as in Go. ``NaN``, ``Infinity`` and ``-Infinity``
    are refused, as Go refuses them, though Python's json accepts them.

    Args:
        data: The request body, as bytes.
        max_bytes: The most bytes that the body may hold.

    Returns:
        The decoded JSON value.

    Raises:
        JsonError: When data is larger than max_bytes. The other refusals
            above come from the decoding helper and reach the caller as
            JsonError too.
    """
    if len(data) > max_bytes:
        raise JsonError(f"JSON is larger than {max_bytes} bytes")
    return _decode_trimmed(data.decode("utf-8", errors="replace"))


def decode_reply(data: bytes, max_bytes: int) -> Reply:
    """Returns the Reply in data, refusing unknown keys as Go does.

    Keys match without regard to case, as Go's decoder matches struct
    fields. A ``write`` that _parse_write_state refuses is an error.
    A ``files`` key is an unknown key here, so a spec 1 answer with
    ``files`` is refused, as Go refuses it. ``result`` keeps the text
    the handler sent, escapes included, as Go's json.RawMessage does.

    Args:
        data: The answer bytes that the handler wrote to the answer pipe.
        max_bytes: The most bytes that the answer may hold.

    Returns:
        The Reply that the answer holds.

    Raises:
        JsonError: When data is larger than max_bytes, is not an object,
            or has an unknown or wrongly typed field.
    """
    if len(data) > max_bytes:
        raise JsonError(f"JSON is larger than {max_bytes} bytes")
    text = data.decode("utf-8", errors="replace")
    value = _decode_trimmed(text)
    if not isinstance(value, dict):
        raise JsonError("JSON must be an object")
    result: bytes | None = None
    error: ErrorDetail | None = None
    write: WriteState | None = None
    for key, member in value.items():
        match key.lower():
            case "result":
                result = _find_result_text(text)
            case "error":
                error = None if member is None else _read_error_detail(member)
            case "write":
                if member is not None:
                    if not is_json_text(member):
                        raise JsonError('field "write" must be string')
                    write = _parse_write_state(member)
            case _:
                raise JsonError(f"json: unknown field {quote_like_go(key)}")
    return Reply(result=result, error=error, write=write)


def _read_error_detail(member: object) -> ErrorDetail:
    """Builds an ErrorDetail from decoded JSON, refusing unknown keys.

    Keys match without regard to case, and code, message and request_id
    have to hold text when present.

    Args:
        member: The decoded value of the reply's error key.

    Returns:
        The ErrorDetail that the value holds.

    Raises:
        JsonError: When member is not an object, has an unknown key, or
            has a code, message or request_id that is not text.
    """
    if not isinstance(member, dict):
        raise JsonError('field "error" must be object')
    fields: dict[str, object] = {}
    for key, field in member.items():
        if key.lower() not in ("code", "message", "request_id"):
            raise JsonError(f"json: unknown field {quote_like_go(key)}")
        fields[key.lower()] = field
    for name in ("code", "message", "request_id"):
        if name in fields and fields[name] is not None:
            if not is_json_text(fields[name]):
                raise JsonError(f'field "error.{name}" must be string')
    return ErrorDetail(
        code=str(fields.get("code") or ""),
        message=str(fields.get("message") or ""),
        request_id=str(fields.get("request_id") or ""),
    )


def _find_result_text(text: str) -> bytes:
    """Returns the value text of the object's last "result" key, as sent.

    text must hold one JSON object that has already decoded. Keys match
    without regard to case, and the last match wins, as in Go.

    Args:
        text: The JSON object text, which _decode_trimmed has checked.

    Returns:
        The raw bytes of the last result value, or empty bytes when the
        object has no result key.
    """
    found = ""
    index = text.index("{") + 1
    while True:
        index = _skip_space(text, index)
        if text[index] == "}":
            return found.encode("utf-8")
        key_token, index = _scan_string(text, index)
        start = _skip_space(text, _skip_space(text, index) + 1)
        index = _scan_value_end(text, start)
        if json.loads(key_token).lower() == "result":
            found = text[start:index]
        index = _skip_space(text, index)
        if text[index] == ",":
            index += 1


def _skip_space(text: str, index: int) -> int:
    """Returns the first index at or after index that is not JSON space.

    The scanners use this to walk JSON text without decoding it.

    Args:
        text: The JSON text to walk.
        index: The position to start from.

    Returns:
        The first index at or after index that is not JSON space.
    """
    while text[index] in " \t\r\n":
        index += 1
    return index


def _scan_value_end(text: str, start: int) -> int:
    """Returns the index just past the JSON value that starts at start.

    _find_result_text uses this to keep a value's text as the handler sent it.

    Args:
        text: The JSON text that holds the value.
        start: The position where the value starts.

    Returns:
        The index just past the value.
    """
    depth = 0
    index = start
    while True:
        char = text[index]
        if char == '"':
            index = _scan_string(text, index)[1]
        elif char in "{[":
            depth += 1
            index += 1
        elif char in "}]" and depth > 0:
            depth -= 1
            index += 1
        elif depth == 0 and char in ",}] \t\r\n":
            return index
        else:
            index += 1
        if depth == 0 and char in '"}]':
            return index


def _scan_string(text: str, start: int) -> tuple[str, int]:
    """Returns the string token at start (on its opening quote) and its end.

    The scanners use this to step over a string and keep its escapes as
    sent.

    Args:
        text: The JSON text that holds the string.
        start: The index of the opening quote.

    Returns:
        The string token, quotes included, and the index just past it.

    Raises:
        JsonError: When the string has no closing quote.
    """
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
        elif char == '"':
            return text[start : index + 1], index + 1
        else:
            index += 1
    raise JsonError("unterminated string")


def quote_like_go(text: str) -> str:
    r"""Quotes text as Go's strconv.Quote does.

    Used in messages Go builds with %q. Example: the path ``/x"``
    followed by a tab and ``é`` gives
    ``"/x\"\té"``. Go escapes control and unprintable characters, such
    as ``\x7f`` or ``\u2028``, and keeps printable non-ASCII as it is.

    Args:
        text: The text to quote.

    Returns:
        The text in double quotes, with Go's escapes applied.
    """
    parts: list[str] = ['"']
    for char in text:
        code = ord(char)
        if char in _GO_QUOTE_ESCAPES:
            parts.append(_GO_QUOTE_ESCAPES[char])
        elif code < 0x20 or code == 0x7F:
            parts.append(f"\\x{code:02x}")
        elif _is_go_printable(char):
            parts.append(char)
        elif code <= 0xFFFF:
            parts.append(f"\\u{code:04x}")
        else:
            parts.append(f"\\U{code:08x}")
    parts.append('"')
    return "".join(parts)


_GO_QUOTE_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\v": "\\v",
}


def _is_go_printable(char: str) -> bool:
    """Tells whether Go's unicode.IsPrint holds for char.

    quote_like_go uses this to decide which characters to escape.

    Args:
        char: One character.

    Returns:
        True when the character is printable, space included.
    """
    if char == " ":
        return True
    return unicodedata.category(char)[0] in ("L", "M", "N", "P", "S")


# The characters Go's bytes.TrimSpace removes, which Python's str.strip
# would also remove 0x1C-0x1F from.
_GO_SPACE_CHARS = (
    "\t\n\v\f\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005"
    "\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def _decode_trimmed(text: str) -> object:
    """Decodes the one JSON value in text, refusing trailing data.

    Go space around the value is trimmed first, so padding is allowed.

    Args:
        text: The JSON text, which may have Go space around the value.

    Returns:
        The decoded value.

    Raises:
        JsonError: For null, invalid JSON, nesting that is too deep, or
            data after the value.
    """
    trimmed = text.strip(_GO_SPACE_CHARS)
    if trimmed == "null":
        raise JsonError("JSON is null")
    decoder = json.JSONDecoder(
        parse_float=RawNumber,
        parse_int=RawNumber,
        parse_constant=_reject_constant,
    )
    try:
        value, end = decoder.raw_decode(trimmed)
    except json.JSONDecodeError as exc:
        raise JsonError(str(exc)) from None
    except RecursionError:
        raise JsonError("JSON nests too deeply") from None
    if trimmed[end:].strip(_GO_SPACE_CHARS):
        raise JsonError("data follows the JSON value")
    return value


def _reject_constant(name: str) -> object:
    """Refuses NaN, Infinity and -Infinity, which Go's decoder refuses.

    The JSON decoder calls this for each of those constants.

    Args:
        name: The constant that the decoder found, such as ``NaN``.

    Returns:
        Never returns, since it always raises.

    Raises:
        JsonError: Always.
    """
    raise JsonError(
        f"invalid character {name[0]!r} looking for beginning of value"
    )
