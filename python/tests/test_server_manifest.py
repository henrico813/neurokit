"""Manifest cases this server shares with the Go broker it matches, from
``internal/manifest/manifest_test.go`` and ``args_test.go``: strict
loading and per-argument checking."""

import pytest

from neurokit.server.manifest_checks import (
    ManifestError,
    decode_and_validate_args,
    parse_and_validate,
    read_and_validate,
)

VALID_MANIFEST = """{
  "name": "demo",
  "spec": 1,
  "broker_url_env": "DEMO_BROKER_URL",
  "max_handlers": 2,
  "program": ["python", "-m", "neurokit_handler", "demo.handler"],
  "check": ["python", "-m", "neurokit_handler", "--check", "demo.handler"],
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
        "missing check",
        '"check": ["python", "-m", "neurokit_handler", "--check", "demo.handler"],',
        "",
        "check is required",
    ),
    (
        "python ready program",
        '"max_handlers": 2,',
        '"max_handlers": 2, "ready": ["/usr/local/bin/python3.12", "-c", "pass"],',
        "ready",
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
    (
        "command named check",
        '"lookup": {',
        '"check": {',
        '"check" is reserved',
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


class TestReadAndValidate:
    """A manifest that loads is served as written.

    Every mistake in it must stop serve at start with one line saying why.
    """

    def test_read_keeps_raw_bytes_and_flags(self, tmp_path):
        """The reference manifest comes back byte for byte, flags parsed.

        Tools are configured only from this file, so a load that silently
        changed or dropped a field would run a tool with settings its
        author never wrote.
        """

        path = tmp_path / "manifest.json"
        path.write_text(VALID_MANIFEST)
        manifest, raw = read_and_validate(path)
        assert raw == VALID_MANIFEST.encode()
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
    def test_unsafe_manifest_is_refused(self, tmp_path, replace, with_, want):
        """Each unsafe manifest gets one line saying what is wrong.

        A manifest that Python loads while Go refuses it would let an
        unsafe broker start, and the operator needs that single line to
        fix the file.
        """

        text = VALID_MANIFEST.replace(replace, with_, 1)
        path = tmp_path / "manifest.json"
        path.write_text(text)
        with pytest.raises(ManifestError) as caught:
            read_and_validate(path)
        reason = str(caught.value).replace(str(path), "")
        assert want in reason
        assert "\n" not in reason


class TestDecodeAndValidateArgs:
    """Handlers use their arguments unchecked.

    A bad body must be turned away before a handler runs.
    """

    LABEL = "a" * 200

    @pytest.fixture()
    def swap(self):
        """The swap command of the reference manifest."""

        return parse_and_validate(VALID_MANIFEST.encode()).commands["swap"]

    def test_decode_args_separates_approval_label(self, swap):
        """The approval label comes back apart, never inside the args.

        The handler reads its arguments straight from stdin, so a label
        mixed in there would act as tool data instead of audit text.
        """

        body = (
            '{"player":"\\u00d1o\\u00f1o\\u00d1o\\u00f1o","slot":3,"tags":["a"],'
            '"move":{"to":"bench"},"approval":"' + self.LABEL + '"}'
        )
        args, label = decode_and_validate_args(swap, body.encode())
        assert label == self.LABEL
        assert "approval" not in args
        assert args["player"] == "ÑoñoÑoño"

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
                '{"player":"abc","slot":3,"tags":[],"approval":"'
                + LABEL
                + 'a"}',
                "approval",
            ),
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
            "over-long-approval",
            "unknown-field-in-object",
        ],
    )
    def test_loose_arguments_are_refused(self, swap, body, want):
        """Each loose body is refused with the argument's name in it.

        A decoder that kept going would hand the handler a missing or
        wrong-typed argument, and the decoder keeps number text, so even
        `3.0` for an integer is refused as Go refuses it.
        """

        with pytest.raises(ValueError) as caught:
            decode_and_validate_args(swap, body.encode())
        assert want in str(caught.value)
