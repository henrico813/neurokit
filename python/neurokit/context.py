"""What a command learns about the request that started it.

Read ``Call`` first.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

# Only "chat" is set so far; "schedule" and "operator" are reserved.
WayIn = Literal["chat", "schedule", "operator"]


@dataclass(frozen=True)
class Call:
    """Who asked, through which ``way_in``, and the command's tool state.

    ``way_in`` is chat, schedule or operator. ``output_dir`` is the
    folder ``neurokit mcp`` made for this call of a ``returns_files``
    command, and None for any other command.

    A command gets it through a parameter typed ``Call``, which the app's
    FastMCP server or ``neurokit mcp`` fills in and the model never sees.
    ``neurokit serve`` does not fill it in.

    Example::

        @broker.command(title="Add a note", ..., max_state_bytes=4096)
        def add_note(text: Annotated[str, ...], call: Call) -> Done:
            call.state.set([*(call.state.get() or []), text])
            ...
    """

    person: str
    app: str
    conversation: str
    way_in: WayIn
    state: "ToolState"
    output_dir: Path | None = None


class ToolState(Protocol):
    """The tool's saved state for this call's scope, as one JSON value.

    The app's state store creates the object that a command receives as
    ``call.state``.
    """

    def get(self) -> object | None:
        """Returns the value, or None when nothing is stored yet.

        It is also None when the command sets no max_state_bytes. A change
        to the value takes effect only through set.

        Returns:
            The saved JSON value, or None when nothing is stored.
        """

    def set(self, value: object) -> None:
        """Keeps a JSON value, saved when the command returns or raises Fail.

        Raises Fail when the command sets no max_state_bytes or the JSON is
        over it.

        Args:
            value: The JSON value to save, in place of the stored one.
        """
