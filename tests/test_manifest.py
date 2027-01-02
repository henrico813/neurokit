"""Tests for building a manifest from a tool's type hints."""

from enum import Enum
from typing import Annotated, Literal, NotRequired, TypedDict

import pytest
from pydantic import Field

from neurokit import Tool
from neurokit.manifest import build_manifest


class Color(Enum):
    """An Enum class, which the manifest refuses as a hint."""

    RED = "red"
    BLUE = "blue"


class Slot(TypedDict):
    """One slot in a plan, as an object argument with an optional field."""

    day: Annotated[str, Field(max_length=10)]
    note: NotRequired[Annotated[str, Field(max_length=40)]]


def build_args(function):
    """Returns the manifest args that function's type hints become."""
    tool = Tool("t", max_handlers=1)
    tool.command(deadline_ms=1, max_body_bytes=1, max_response_bytes=1)(
        function
    )
    name = function.__name__.replace("_", "-")
    return build_manifest(tool)["commands"][name]["args"]


class TestManifest:
    """How type hints become the limits neurokit enforces."""

    def test_type_hints_become_argument_limits(self):
        """Each Field limit lands where the argument check reads it.

        neurokit enforces only what the manifest says, so a limit put
        under the wrong key, or a default not marked optional, would let
        bad input through or refuse good input.
        """

        def plan(
            name: Annotated[
                str, Field(min_length=1, max_length=20, description="Plan")
            ],
            count: Annotated[int, Field(ge=1, le=50)],
            mode: Literal["fast", "full"],
            only: Literal[1] = 1,
            slots: Annotated[list[Slot], Field(max_length=7)] = (),
            dry_run: bool = False,
            label: Annotated[str, Field(max_length=30)] | None = None,
        ):
            """Takes one argument of each kind the manifest holds."""

        args = build_args(plan)

        assert args == {
            "name": {"type": "string", "max_length": 20, "min_length": 1},
            "count": {"type": "integer", "min": 1, "max": 50},
            "mode": {"type": "string", "choices": ["fast", "full"]},
            "only": {"type": "integer", "choices": [1], "optional": True},
            "slots": {
                "type": "list",
                "items": {
                    "type": "object",
                    "fields": {
                        "day": {"type": "string", "max_length": 10},
                        "note": {
                            "type": "string",
                            "max_length": 40,
                            "optional": True,
                        },
                    },
                },
                "max_items": 7,
                "optional": True,
            },
            "dry_run": {"type": "boolean", "optional": True},
            "label": {
                "type": "string",
                "max_length": 30,
                "optional": True,
                "nullable": True,
            },
        }

    @pytest.mark.parametrize(
        ("hint", "error"),
        [
            pytest.param(
                Annotated[str, Field(pattern="^a", max_length=5)],
                "the manifest cannot hold ['pattern']",
                id="limit-without-manifest-key",
            ),
            pytest.param(
                str,
                "needs a Field limit for ['maxLength']",
                id="string-without-limit",
            ),
            pytest.param(
                dict[str, str],
                "the manifest cannot hold ['additionalProperties']",
                id="dict-without-fields",
            ),
            pytest.param(
                Annotated[str | None, Field(default="x", max_length=5)],
                "the manifest cannot hold ['default']",
                id="union-with-field-default",
            ),
            pytest.param(
                Literal["a", 1],
                "the manifest has no type for {'enum': ['a', 1]}",
                id="mixed-literal",
            ),
            pytest.param(
                Annotated[Literal["a", "b"], Field(max_length=5)],
                "the manifest cannot hold ['maxLength']",
                id="literal-with-field-limit",
            ),
            pytest.param(
                Annotated[Slot, Field(default={"day": "2027-01-01"})],
                "the manifest cannot hold ['default']",
                id="ref-with-field-default",
            ),
            pytest.param(
                Color,
                "the manifest cannot hold ['enum']",
                id="enum-class",
            ),
            pytest.param(
                Annotated[list[Color], Field(max_length=2)],
                "the manifest cannot hold ['enum']",
                id="enum-class-in-list",
            ),
            pytest.param(
                Literal[Color.RED, Color.BLUE],
                "the manifest cannot hold ['enum']",
                id="enum-member-literal",
            ),
        ],
    )
    def test_refuses_hints_manifest_cannot_express(self, hint, error):
        """A hint the manifest cannot express is refused, naming the parameter.

        Writing the manifest anyway would drop a limit the author set, or
        leave out one the argument check requires.
        """

        def plan(name):
            """A one-argument function whose hint the test replaces."""
            ...

        plan.__annotations__ = {"name": hint}

        with pytest.raises(ValueError) as raised:
            build_args(plan)

        assert str(raised.value) == f"plan(name): {error}"

    @pytest.mark.parametrize(
        ("hint", "defaults"),
        [
            pytest.param(
                Annotated[str, Field(max_length=5)] | None,
                None,
                id="optional-without-default",
            ),
            pytest.param(
                Annotated[str, Field(max_length=5)] | None,
                ("Ann",),
                id="optional-with-other-default",
            ),
            pytest.param(
                Annotated[str, Field(max_length=5)]
                | Annotated[int, Field(ge=0, le=9)],
                (None,),
                id="two-types-without-none",
            ),
        ],
    )
    def test_refuses_unions_except_none_default(self, hint, defaults):
        """Only ``X | None = None`` is accepted as a union.

        A manifest argument has one type, and the check refuses null, so
        a required ``X | None``, or one with another default, could never
        reach the function's None case.
        """

        def plan(name):
            """A one-argument function whose hint and default are set."""
            ...

        plan.__annotations__ = {"name": hint}
        plan.__defaults__ = defaults

        with pytest.raises(ValueError) as raised:
            build_args(plan)

        assert str(raised.value) == (
            "plan(name): a union must be X | None = None"
        )

    def test_refuses_none_default_without_union(self):
        """A None default on a hint without ``| None`` fails at load.

        Writing that default into the tools file would offer the model
        null, which the argument check then refuses.
        """

        def run_plan(name: Annotated[int, Field(ge=1, le=5)] = None):
            """A one-argument function with a None default and no union."""
            ...

        with pytest.raises(ValueError) as raised:
            build_args(run_plan)

        assert str(raised.value) == (
            "run_plan(name): default None needs X | None = None"
        )
