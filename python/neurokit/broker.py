"""Broker and its decorators, which say what goes into manifest.json.

``Broker`` and its decorators also give ``neurokit tools`` the tool's
state scope and each command's title and state cap, which the manifest
leaves out.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

StateScope = Literal["chat", "user", "install"]


@dataclass(frozen=True)
class Command:
    """One command's function, manifest settings and tools file settings."""

    function: Callable
    settings: dict
    # Kept out of settings, since the manifest drops only settings left at
    # None, False or [].
    title: str | None = None
    max_state_bytes: int = 0


class Broker:
    """One broker's commands, collected by its decorators.

    Example::

        broker = Broker("scout", broker_url_env="SCOUT_URL", max_handlers=2)

    Args:
        name: The tool's name in the manifest.
        broker_url_env: The variable that holds the broker's URL on the
            caller's side.
        max_handlers: The most requests the broker runs at once.
        state: The scope of the tool state, such as "chat". None when the
            tool keeps none.
    """

    def __init__(
        self,
        name: str,
        *,
        broker_url_env: str,
        max_handlers: int,
        state: StateScope | None = None,
    ):
        """Starts with no commands; ``command`` adds them."""
        self.name = name
        self.broker_url_env = broker_url_env
        self.max_handlers = max_handlers
        self.state = state
        self.commands: dict[str, Command] = {}
        self.check_function: Callable | None = None

    def command[F: Callable](
        self,
        *,
        deadline_ms: int,
        max_body_bytes: int,
        max_response_bytes: int,
        title: str | None = None,
        mutating: bool = False,
        lock: str | None = None,
        approval: bool = False,
        errors: Sequence[str] = (),
        max_state_bytes: int = 0,
    ) -> Callable[[F], F]:
        """Makes the function a command named after it, with ``_`` as ``-``.

        The arguments become manifest settings, which the README's Terms
        describe, except ``title`` and ``max_state_bytes``, the cap on tool
        state in bytes, which go only into the tools file.
        """

        def register(function: F) -> F:
            """Adds the function as a command and returns it unchanged."""
            settings = {
                "deadline_ms": deadline_ms,
                "max_body_bytes": max_body_bytes,
                "max_response_bytes": max_response_bytes,
                "mutating": mutating,
                "lock": lock,
                "approval": approval,
                "errors": list(errors),
            }
            name = function.__name__.replace("_", "-")
            self.commands[name] = Command(
                function,
                settings,
                title=title,
                max_state_bytes=max_state_bytes,
            )
            return function

        return register

    def check[F: Callable](self, function: F) -> F:
        """Makes the function the start-up check, such as reading a secret.

        serve runs it once before it listens. If it raises, serve stops with
        the exception's last line as its reason.
        """
        self.check_function = function
        return function
