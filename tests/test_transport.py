"""Tests for the docker compose argv that operator commands run."""

import shlex

import pytest

from neurokit.cli.transport import (
    AppEntry,
    TransportError,
    build_admin_command,
    build_exec_command,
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


def test_admin_command_runs_named_admin_service() -> None:
    """The run starts the app's admin service with a terminal.

    The admin service holds the bot token and the writable people
    folder, and auth asks its questions at a terminal, so the run keeps
    one instead of docker's captured no-terminal mode.
    """
    app = AppEntry(
        compose_project="ai", service="gateway", admin_service="admin"
    )

    assert build_admin_command(app, ["auth", "place"]) == [
        "run",
        "--rm",
        "--no-deps",
        "-T",
        "admin",
        "neurokit",
        "auth",
        "place",
    ]
    assert build_admin_command(app, ["auth", "place"], tty=True) == [
        "run",
        "--rm",
        "--no-deps",
        "admin",
        "neurokit",
        "auth",
        "place",
    ]


def test_admin_command_falls_back_to_gateway() -> None:
    """An app with no admin service runs its gateway service instead.

    A v2.0.0 apps.toml row names no admin service and its compose file
    has none, so auth and invite keep their old run.
    """
    plain = AppEntry(compose_project="ai", service="gateway")

    assert build_admin_command(plain, ["invite"])[4] == "gateway"


def test_exec_command_runs_as_app_user() -> None:
    """The exec runs the running gateway as the app's user.

    Only that user reads the gateway's log, since the container's root
    holds no capabilities.
    """
    app = AppEntry(compose_project="ai", service="gateway", app_user=1000)

    assert build_exec_command(app, ["status", "--json"]) == [
        "exec",
        "-T",
        "-u",
        "1000",
        "gateway",
        "neurokit",
        "status",
        "--json",
    ]


def test_exec_command_refuses_missing_app_user() -> None:
    """An app with no app_user refuses rather than exec as root.

    Root would fail to read the log and every bot would read as down.
    """
    app = AppEntry(compose_project="ai", service="gateway")

    with pytest.raises(TransportError, match="no app_user"):
        build_exec_command(app, ["status", "--json"])
