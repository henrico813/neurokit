"""Tests for the docker compose argv that operator commands run."""

import shlex

from neurokit.cli.transport import (
    AppEntry,
    build_admin_command,
    compose_argv,
)


def test_compose_argv_quotes_ssh_spaced_path() -> None:
    """A compose file path with a space reaches the remote shell whole.

    ssh hands the remote shell one string, which it splits again. An
    unquoted path such as ``/srv/my app/compose.yaml`` would split in
    two, and every operator command on that app would fail.
    """
    app = AppEntry(
        ssh="myserver",
        compose_project="ai",
        service="gateway",
        compose_files=["/srv/my app/compose.yaml"],
    )

    argv = compose_argv(app, ["restart", "gateway"], tty=False)

    assert argv[:4] == ["ssh", "-o", "ConnectTimeout=10", "myserver"]
    assert shlex.split(argv[4]) == [
        "docker",
        "compose",
        "-p",
        "ai",
        "-f",
        "/srv/my app/compose.yaml",
        "restart",
        "gateway",
    ]


def test_admin_command_drops_terminal_unless_asked() -> None:
    """The run gives the command no terminal unless the caller asks.

    Auth asks its questions at a terminal and refuses without one.
    Every other command runs with ``-T``, docker's mode with no terminal.
    """
    app = AppEntry(
        compose_project="ai", service="gateway", admin_service="admin"
    )

    assert "-T" in build_admin_command(app, ["invite"])
    assert "-T" not in build_admin_command(app, ["auth", "place"], tty=True)


def test_admin_command_falls_back_to_gateway() -> None:
    """An app with no admin service runs its gateway service instead.

    A row saved by an earlier neurokit names no admin service and its
    compose file has none, so auth and invite keep their old run.
    """
    plain = AppEntry(compose_project="ai", service="gateway")

    assert "gateway" in build_admin_command(plain, ["invite"])
