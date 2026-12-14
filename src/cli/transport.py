"""Runs docker compose for one saved app, on this machine or over ssh.

Read ``compose_argv`` first. Every operator command's docker call goes
through it, so ``neurokit app show`` prints the same words.
"""

import shlex
import subprocess
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

# ssh gives up on an unreachable host after this long and exits 255.
_SSH_CONNECT_TIMEOUT_S = 10


class AppEntry(BaseModel):
    """How to reach one app, as one ``[apps.<name>]`` table of apps.toml.

    The field descriptions also fill docs/reference/cli.md.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    ssh: str | None = Field(
        None,
        description="ssh host that runs the app; left out for this machine",
    )
    compose_project: str = Field(
        description="Docker Compose project name, passed as -p"
    )
    service: str = Field(description="the app's gateway service")
    compose_files: list[str] = Field(
        [], description="compose files on that host, each passed as -f"
    )
    env_file: str | None = Field(
        None, description="env file on that host, passed as --env-file"
    )
    admin_service: str | None = Field(
        None,
        description="the admin service, where auth and invite run."
        " When it is not set, they run in the gateway service",
    )
    app_user: int | None = Field(
        None,
        description="the user ID (uid) the gateway's app runs as, such as"
        " 10000 for the Hermes image's hermes user. The status, logs and"
        " restart commands run inside the gateway as this user",
    )


class TransportError(Exception):
    """A compose call that could not start or exited non-zero."""


def compose_argv(
    app: AppEntry, words: Sequence[str], tty: bool = False
) -> list[str]:
    """Returns the argv that runs ``docker compose <words>`` for app.

    Over ssh these ``docker compose`` arguments become one quoted string,
    since the remote shell splits them again.

    Args:
        app: The saved app.
        words: The arguments after ``docker compose``, such as
            ``["restart", "gateway"]``.
        tty: Whether ssh gives the remote command a terminal, which
            ``neurokit auth`` needs for its questions.

    Returns:
        The argv, such as ``["ssh", "-o", "ConnectTimeout=10", "myserver",
        "docker compose -p ai restart gateway"]``.
    """
    compose = ["docker", "compose", "-p", app.compose_project]
    for path in app.compose_files:
        compose += ["-f", path]
    if app.env_file is not None:
        compose += ["--env-file", app.env_file]
    compose += words
    if app.ssh is None:
        return compose
    ssh = ["ssh", "-t"] if tty else ["ssh"]
    timeout = f"ConnectTimeout={_SSH_CONNECT_TIMEOUT_S}"
    return [*ssh, "-o", timeout, app.ssh, shlex.join(compose)]


def build_admin_command(
    app: AppEntry, words: Sequence[str], tty: bool = False
) -> list[str]:
    """Returns ``docker compose`` arguments to run neurokit in a new container.

    A service is one container entry in ``compose.yaml``. ``compose run``
    starts a second copy of the app's admin service, or of its gateway
    service when the app names no admin service. It deletes the copy
    when the command ends. The copy keeps the service's environment,
    secrets and volumes. It also runs the image's entrypoint, the program
    that runs first in a container, such as one that loads the bot token
    from a file.

    ``neurokit`` and its words replace the service's ``command:``, so
    nothing in ``command:`` runs in the copy. A token read there, or a
    switch to another user, does not reach the copy, which runs as the
    service's or image's user. ``compose exec`` would run in the
    existing container instead, without the entrypoint, so it would
    miss a token the entrypoint loads.

    Args:
        app: The saved app.
        words: The words after ``neurokit``, such as ``["status"]``.
        tty: Whether the command needs a terminal, as auth's questions do.
            Pass the same value to ``ComposeTransport.run``, which gives
            ssh a terminal. Over ssh, a mismatch leaves the command
            without one.

    Returns:
        The ``docker compose`` arguments, such as ``["run", "--rm",
        "--no-deps", "-T", "admin", "neurokit", "status"]``.
    """
    no_tty = [] if tty else ["-T"]
    service = app.admin_service or app.service
    return ["run", "--rm", "--no-deps", *no_tty, service, "neurokit", *words]


def build_exec_command(app: AppEntry, words: Sequence[str]) -> list[str]:
    """Returns ``docker compose`` arguments to run neurokit in the gateway.

    ``compose exec`` runs a command in the service's container that is
    already running, so it starts no new container. The command runs as
    the app's user, who owns the gateway's log. A gateway that drops
    every capability leaves its root unable to read that log. An app
    with no app_user raises TransportError.

    Args:
        app: The saved app.
        words: The words after ``neurokit``, such as ``["status"]``.

    Returns:
        The ``docker compose`` arguments, such as ``["exec", "-T", "-u",
        "10000", "gateway", "neurokit", "status"]``.
    """
    user = require_app_user(app)
    return ["exec", "-T", "-u", str(user), app.service, "neurokit", *words]


def require_app_user(app: AppEntry) -> int:
    """Returns the user ID that ``compose exec`` runs neurokit as.

    Args:
        app: The saved app.

    Returns:
        The app's ``app_user``, such as 10000.

    Raises:
        TransportError: When the app sets no app_user, as a row saved
            by an earlier neurokit does.
    """
    if app.app_user is None:
        raise TransportError(
            "this app sets no app_user; add app_user to apps.toml"
        )
    return app.app_user


class ComposeTransport:
    """Runs compose calls for one app.

    Tests pass a fake with the same two methods instead.
    """

    def __init__(self, app: AppEntry) -> None:
        """Keeps the app whose compose project each call acts on.

        Args:
            app: The saved app.
        """
        self._app = app

    def run(self, words: Sequence[str], tty: bool = False) -> int:
        """Runs a compose call on this terminal and returns its exit code.

        Args:
            words: The arguments after ``docker compose``.
            tty: Whether the remote command gets a terminal.

        Returns:
            The exit code of docker, or of ssh, which is 255 when it
            cannot connect.

        Raises:
            TransportError: When docker or ssh cannot start.
        """
        argv = compose_argv(self._app, words, tty)
        try:
            return subprocess.run(argv, check=False).returncode
        except OSError as error:
            raise TransportError(
                f"cannot run {argv[0]}: {error.strerror}"
            ) from error

    def read_output_lines(self, words: Sequence[str]) -> list[str]:
        """Runs a compose call and returns its output lines.

        Args:
            words: The arguments after ``docker compose``.

        Returns:
            The lines the call printed on stdout.

        Raises:
            TransportError: When docker or ssh cannot start or exits
                non-zero; the message holds its last stderr line.
        """
        argv = compose_argv(self._app, words)
        try:
            done = subprocess.run(
                argv, capture_output=True, text=True, check=False
            )
        except OSError as error:
            raise TransportError(
                f"cannot run {argv[0]}: {error.strerror}"
            ) from error
        if done.returncode != 0:
            last = (done.stderr.strip().splitlines() or ["no output"])[-1]
            raise TransportError(f"{argv[0]} exited {done.returncode}: {last}")
        return done.stdout.splitlines()
