"""Manifest cases: strict loading and per-argument checking.

The cases come from the Go broker's ``internal/manifest/manifest_test.go``
and ``args_test.go``.
"""

import pytest

from neurokit.server.manifest_checks import (
    parse_and_validate,
    validate_args_against_fields,
)
from neurokit.server.wire import decode_one_json_value

VALID_MANIFEST = """{
  "name": "demo",
  "spec": 1,
  "max_handlers": 2,
  "commands": {
    "lookup": {
      "max_body_bytes": 1024,
      "max_response_bytes": 4096,
      "deadline_ms": 1000,
      "args": {"query": {"type": "string", "max_length": 100}}
    },
    "swap": {
      "mutating": true,
      "lock": "write",
      "approval": true,
      "max_body_bytes": 2048,
      "max_response_bytes": 8192,
      "deadline_ms": 2000,
      "args": {
        "player": {"type": "string", "min_length": 1, "max_length": 10},
        "slot": {"type": "integer", "min": 1, "max": 9},
        "tags": {"type": "list", "items": {"type": "string", "max_length": 5}, "max_items": 2},
        "move": {"type": "object", "optional": true, "fields": {"to": {"type": "string", "max_length": 5}}}
      },
      "errors": ["lineup-locked"]
    }
  }
}"""

REFUSALS = [
    ("missing body limit", '"max_body_bytes": 1024,', "", "max_body_bytes"),
    (
        "missing response limit",
        '"max_response_bytes": 4096,',
        "",
        "max_response_bytes",
    ),
    ("missing deadline", '"deadline_ms": 1000,', "", "deadline_ms"),
    ("missing max_handlers", '"max_handlers": 2,', "", "max_handlers"),
    (
        "a broker's program line",
        '"max_handlers": 2,',
        '"max_handlers": 2, "program": ["python3", "-m", "neurokit"],',
        "program",
    ),
    (
        "newer spec with a new field",
        '"spec": 1,',
        '"spec": 2, "per_command_program": true,',
        "spec 2",
    ),
    (
        "declared code shadows shared",
        '"errors": ["lineup-locked"]',
        '"errors": ["broker-unavailable"]',
        "broker-unavailable",
    ),
    (
        "argument named approval",
        '"player": {',
        '"approval": {',
        '"approval" is reserved',
    ),
    ("argument named help", '"player": {', '"help": {', '"help" is reserved'),
    (
        "approval on a read",
        '"lookup": {',
        '"lookup": {"approval": true,',
        "only on a mutating",
    ),
    ("misspelled field", '"mutating": true,', '"mutatng": true,', "mutatng"),
    ("unknown lock value", '"lock": "write",', '"lock": "Write",', "lock"),
    (
        "integer without max",
        '"min": 1, "max": 9}',
        '"min": 1}',
        "integer needs min and max",
    ),
    (
        "negative min_length",
        '"min_length": 1,',
        '"min_length": -1,',
        "min_length must be from 0 to max_length",
    ),
    (
        "min_length above max_length",
        '"min_length": 1,',
        '"min_length": 11,',
        "min_length must be from 0 to max_length",
    ),
    (
        "unknown argument type",
        '"type": "string", "max_length": 100',
        '"type": "str", "max_length": 100',
        '"str"',
    ),
    (
        "type error inside a command",
        '"items": {"type": "string"',
        '"items": {"type": 5',
        'field "commands.swap.args.tags.items.type" '
        "must be string, not number 5",
    ),
    (
        "deeply nested value",
        '"name": "demo",',
        '"name": "demo", "x": ' + "[" * 100000 + "]" * 100000 + ",",
        "nests too deeply",
    ),
    (
        "deeply nested items",
        '"items": {"type": "string", "max_length": 5}',
        '"items": '
        + '{"type": "list", "items": ' * 600
        + '{"type": "string"}'
        + "}" * 600,
        "nests too deeply",
    ),
]


class TestParseAndValidate:
    """A manifest that loads is served as written.

    Every mistake in it must be refused with one line saying why.
    """

    def test_manifest_keeps_command_flags(self):
        """The reference manifest loads with each command's flags set.

        A command's limits come only from its manifest, so a load that
        dropped a flag would run a change as if it were a read.
        """
        manifest = parse_and_validate(VALID_MANIFEST.encode())

        assert manifest.commands["swap"].mutating
        assert manifest.commands["swap"].approval

    def test_spec_key_matches_in_any_case(self):
        """A manifest that spells the key ``Spec`` loads as spec 1.

        The strict read matches keys in any case, so v0.1.0 loaded such
        a manifest; refusing it now would stop a working tool at start.
        """
        text = VALID_MANIFEST.replace('"spec": 1', '"Spec": 1', 1)
        manifest = parse_and_validate(text.encode())
        assert manifest.spec == 1

    @pytest.mark.parametrize(
        ("replace", "with_", "want"),
        [(c[1], c[2], c[3]) for c in REFUSALS],
        ids=[c[0] for c in REFUSALS],
    )
    def test_unsafe_manifest_is_refused(self, replace, with_, want):
        """Each unsafe manifest gets one line saying what is wrong.

        A manifest that loads without a limit would let a command run
        unchecked, and the tool's author needs that single line to fix
        the tool file.
        """
        text = VALID_MANIFEST.replace(replace, with_, 1)

        with pytest.raises(ValueError) as caught:
            parse_and_validate(text.encode())

        reason = str(caught.value)
        assert want in reason
        assert "\n" not in reason


class TestValidateArgsAgainstFields:
    """Handlers use their arguments unchecked.

    Bad arguments must be turned away before a handler runs.
    """

    @pytest.fixture()
    def swap(self):
        """The swap command of the reference manifest."""
        return parse_and_validate(VALID_MANIFEST.encode()).commands["swap"]

    @pytest.mark.parametrize(
        ("body", "want"),
        [
            ('{"player":"abc","slot":3,"tags":[],"plaer":"x"}', "plaer"),
            ('{"player":"abc","tags":[]}', "slot"),
            ('{"player":"abc","slot":1.5,"tags":[]}', "slot"),
            ('{"player":"abc","slot":3.0,"tags":[]}', "slot"),
            ('{"player":"","slot":3,"tags":[]}', "player"),
            ('{"player":"abcdefghijk","slot":3,"tags":[]}', "player"),
            ('{"player":"abc","slot":3,"tags":["a","b","c"]}', "tags"),
            ('{"player":"abc","slot":3,"tags":["abcdef"]}', "tags"),
            ('{"player":"abc","slot":10,"tags":[]}', "slot"),
            (
                '{"player":"abc","slot":3,"tags":[],"move":{"to":"bench","from":"x"}}',
                "from",
            ),
        ],
        ids=[
            "unknown-argument",
            "missing-argument",
            "fraction-for-integer",
            "decimal-text-for-integer",
            "under-min-length",
            "over-max-length",
            "over-max-items",
            "item-over-max-length",
            "integer-over-max",
            "unknown-field-in-object",
        ],
    )
    def test_loose_arguments_are_refused(self, swap, body, want):
        """Each loose body is refused with the argument's name in it.

        A check that kept going would hand the handler a missing or
        wrong-typed argument. The decoder keeps number text, so even
        `3.0` for an integer is refused.
        """
        decoded = decode_one_json_value(body.encode(), swap.max_body_bytes)

        with pytest.raises(ValueError) as caught:
            validate_args_against_fields(swap.args, decoded)

        assert want in str(caught.value)

    @pytest.fixture()
    def filter_command(self):
        """A command with Literal choices and optional args, one nullable."""
        manifest = """{
          "name": "demo",
          "spec": 1,
          "max_handlers": 1,
          "commands": {
            "filter": {
              "max_body_bytes": 1024,
              "max_response_bytes": 1024,
              "deadline_ms": 1000,
              "args": {
                "mode": {"type": "string", "choices": ["fast", "full"]},
                "tier": {"type": "integer", "choices": [1, 2]},
                "confirm": {"type": "boolean", "choices": [true]},
                "level": {
                  "type": "string",
                  "choices": ["1", "2"],
                  "optional": true
                },
                "note": {
                  "type": "string",
                  "max_length": 20,
                  "optional": true,
                  "nullable": true
                },
                "limit": {
                  "type": "integer",
                  "min": 1,
                  "max": 10,
                  "optional": true
                }
              }
            }
          }
        }"""
        return parse_and_validate(manifest.encode()).commands["filter"]

    def test_choices_and_nullable_accept_valid_values(self, filter_command):
        """Declared choices and JSON null on a nullable arg pass validation.

        Small models send explicit null for optional fields and pick from
        Literal choices, so valid values must reach the command.
        """
        body = '{"mode":"fast","tier":1,"confirm":true,"note":null}'
        decoded = decode_one_json_value(
            body.encode(), filter_command.max_body_bytes
        )

        validate_args_against_fields(filter_command.args, decoded)

    @pytest.mark.parametrize(
        ("body", "want"),
        [
            pytest.param(
                '{"mode":"slow","tier":1,"confirm":true}',
                'mode must be one of "fast", "full"',
                id="unlisted-string-choice",
            ),
            pytest.param(
                '{"mode":"fast","tier":true,"confirm":true}',
                "tier must be one of 1, 2",
                id="bool-for-int-choice",
            ),
            pytest.param(
                '{"mode":"fast","tier":1,"confirm":1}',
                "confirm must be one of true",
                id="int-for-bool-choice",
            ),
            pytest.param(
                '{"mode":"fast","tier":1,"confirm":true,"level":1}',
                'level must be one of "1", "2"',
                id="number-for-string-choice",
            ),
            pytest.param(
                '{"mode":"fast","tier":1,"confirm":true,"limit":null}',
                "limit must be a whole number from 1 to 10",
                id="null-for-non-nullable-optional",
            ),
        ],
    )
    def test_invalid_choices_and_nulls_refused(
        self, filter_command, body, want
    ):
        """Unlisted choices, type confusion and non-nullable null are refused.

        Python treats True as equal to 1, number text can match a string
        choice, and non-None defaults must not accept null, so the
        argument check must reject each before a run.
        """
        decoded = decode_one_json_value(
            body.encode(), filter_command.max_body_bytes
        )

        with pytest.raises(ValueError) as caught:
            validate_args_against_fields(filter_command.args, decoded)

        assert str(caught.value) == want
