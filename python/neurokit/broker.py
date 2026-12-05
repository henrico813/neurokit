"""Broker and its decorators, which say what goes into manifest.json.

``neurokit tools`` also reads the state scope, titles and state size
limits from them.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

StateScope = Literal["chat", "user", "install"]


@dataclass(frozen=True)
class Command:
    """One command's function and its manifest and tools file settings.

    Broker.command makes one for each decorated function.
    build_command_entry reads its function and settings.
    """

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
        state: StateScope | None = None,
    ):
        """Creates a broker with no commands and no start-up check.

        The decorators below add the commands and the check.

        Args:
            name: The tool's name, which goes into the manifest.
            broker_url_env: The environment variable that holds the broker
                URL.
            max_handlers: The most handlers that may run at the same time.
            state: The state scope, chat, user or install. None when the
                tool sets none.
        """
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
        returns_files: bool = False,
    ) -> Callable[[F], F]:
        """Makes the function a command named after it, with ``_`` as ``-``.

        The arguments become manifest settings, which the README's Terms
        describe. ``title`` and ``max_state_bytes`` go only into the tools
        file. ``errors`` lists the extra codes this command's ``Fail`` may
        use. A command with ``returns_files`` returns ``Files``, and only
        ``neurokit mcp`` started with ``--output-dir`` serves it.

        Args:
            deadline_ms: Milliseconds a call may run before it is stopped.
            max_body_bytes: The largest request body, in bytes.
            max_response_bytes: The largest response, in bytes.
            title: The name a person sees for the command, such as in an
                approval question. None when the command has none.
            mutating: True when the command changes data.
            lock: The lock kind. write takes every handler slot, so the
                command runs alone. Other values take one slot.
            approval: True when a person must say yes before the command
                runs.
            errors: The extra codes that the command's Fail may use, copied
                into the manifest.
            max_state_bytes: The size limit for the command's state, in
                bytes. The tools file records it.
            returns_files: True when the command returns Files. The tools
                file records it as ``"result": "files"``.

        Returns:
            The decorator, which registers a function and returns it
            unchanged.
        """

        def register(function: F) -> F:
            """Adds the function as a command and returns it unchanged.

            The command's name is the function name with ``_`` changed to
            ``-``.

            Args:
                function: The command function to register.

            Returns:
                The same function, so it stays callable.
            """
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
                "returns_files": returns_files,
            }
            name = function.__name__.replace("_", "-")
            self.commands[name] = Command(function, settings)
            return function

        return register

    def check[F: Callable](self, function: F) -> F:
        """Makes the function the start-up check, such as reading a secret.

        serve runs it once before it listens. If it raises, serve stops with
        the exception's last line as its reason.

        Args:
            function: The function that serve runs as the start-up check.

        Returns:
            The same function, so it stays callable.
        """
        self.check_function = function
        return function
