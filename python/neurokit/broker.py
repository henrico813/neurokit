"""Broker and its decorators, which say what goes into manifest.json.

``neurokit tools`` also reads the state scope, titles and state size
limits from them.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

_StateScope = Literal["chat", "user", "install"]


@dataclass(frozen=True)
class Command:
    """One command's function and its manifest and tools file settings."""

    function: Callable
    settings: dict


class Broker:
    """One tool, such as notes, and its commands.

    Each tool file defines exactly one Broker, and its decorators add the
    commands.
    """

    def __init__(
        self,
        name: str,
        *,
        broker_url_env: str,
        max_handlers: int,
        state: _StateScope | None = None,
    ):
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
        describe. ``title`` and ``max_state_bytes`` go only into the tools
        file. ``errors`` lists the extra codes this command's ``Fail`` may
        use.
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
                "title": title,
                "max_state_bytes": max_state_bytes,
            }
            name = function.__name__.replace("_", "-")
            self.commands[name] = Command(function, settings)
            return function

        return register

    def check[F: Callable](self, function: F) -> F:
        """Makes the function the start-up check, such as reading a secret.

        serve runs it once before it listens. If it raises, serve stops with
        the exception's last line as its reason.
        """
        self.check_function = function
        return function
