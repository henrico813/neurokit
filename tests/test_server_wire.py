"""Wire cases that the Go broker it matches also tests.

The cases come from ``internal/wire/decode_test.go`` and
``write_test.go``: strict decoding and the write pairing rules.
"""

import pytest

from neurokit.server.wire import (
    WriteState,
    decode_reply,
    mark_unclear_change_as_unknown,
)

BODY = '{"error":{"code":"unexpected","message":"x"}}'


class TestDecodeReply:
    """Every handler answer the broker reads goes through strict decoding."""

    def test_reply_at_size_limit_is_accepted(self):
        """An answer of exactly max_bytes is read, not refused.

        An off-by-one here would fail every call whose answer exactly
        fits the command's max_response_bytes.
        """
        answer = decode_reply(BODY.encode(), len(BODY))

        assert answer.error is not None
        assert answer.error.code == "unexpected"

    def test_null_error_is_read_as_absent(self):
        """An answer with "error": null is a success, as Go reads it.

        Many serializers write null for an empty field by default, so
        refusing it would give a working handler 500 on every call.
        """
        answer = decode_reply(b'{"result":"x","error":null}', 100)

        assert answer.error is None
        assert answer.result == b'"x"'

    @pytest.mark.parametrize(
        ("data", "max_bytes"),
        [
            (BODY + " ", len(BODY)),
            ("  \n", 100),
            ("null", 100),
            (BODY + " {}", 100),
            (
                '{"error":{"code":"unexpected","message":"x"},"wirte":"sent"}',
                100,
            ),
            (
                '{"error":{"code":"unexpected","message":"x"},"write":"Sent"}',
                100,
            ),
            (
                '{"error":{"code":"unexpected","request_id":7}}',
                100,
            ),
        ],
        ids=[
            "over-limit",
            "empty",
            "null",
            "trailing-data",
            "unknown-field",
            "bad-write-value",
            "request-id-number",
        ],
    )
    def test_oversized_or_loose_reply_is_refused(self, data, max_bytes):
        """An answer over max_bytes, a misspelled field or a loose value fails.

        Strict decoding is what stops a misspelled field from being
        dropped without a word, so a tool that renamed one gets an
        error instead of a silently wrong call. The size cap keeps each
        answer within the command's max_response_bytes.
        """
        with pytest.raises(ValueError):
            decode_reply(data.encode(), max_bytes)


class TestMarkUnclearChangeAsUnknown:
    """Callers retry not-sent and trust verified.

    So unclear code and write pairs move to change-unknown first.
    """

    @pytest.mark.parametrize(
        ("code", "write", "want_code", "want_write"),
        [
            ("", None, "change-unknown", WriteState.UNKNOWN),
            ("provider-rejected", None, "change-unknown", WriteState.UNKNOWN),
            ("", WriteState.SENT, "change-unknown", WriteState.UNKNOWN),
            (
                "change-unknown",
                WriteState.SENT,
                "change-unknown",
                WriteState.UNKNOWN,
            ),
            (
                "verification-failed",
                WriteState.NOT_SENT,
                "change-unknown",
                WriteState.UNKNOWN,
            ),
            (
                "provider-rejected",
                WriteState.VERIFIED,
                "change-unknown",
                WriteState.UNKNOWN,
            ),
            (
                "verification-failed",
                WriteState.SENT,
                "verification-failed",
                WriteState.SENT,
            ),
            ("", WriteState.VERIFIED, "", WriteState.VERIFIED),
        ],
        ids=[
            "success-without-write",
            "error-without-write",
            "success-only-sent",
            "change-unknown-claiming-sent",
            "verification-failed-claiming-not-sent",
            "error-claiming-verified",
            "verification-failed-after-send",
            "no-op-verified-success",
        ],
    )
    def test_mark_unclear_change_fixes_write_pairs(
        self, code, write, want_code, want_write
    ):
        """Each impossible code and write pair becomes change-unknown.

        A caller that reads a wrong not-sent could repeat a change that
        already happened, so an impossible pair must say unknown. The
        last two rows are honest pairs, which must pass through
        unchanged.
        """
        got_code, got_write = mark_unclear_change_as_unknown(code, write)
        assert got_code == want_code
        assert got_write == want_write
