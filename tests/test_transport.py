"""Tests for the docker compose argv that operator commands run."""

import shlex

from neurokit.cli.transport import AppEntry, compose_argv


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
