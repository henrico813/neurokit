"""Tests for how ``neurokit`` picks the app an operator command acts on."""

import re

import pytest

from neurokit.cli import commands, main

_APPS = """default = "first"

[apps.first]
compose_project = "ai"
service = "first-gateway"

[apps.notes]
ssh = "myserver"
compose_project = "ai"
service = "notes-gateway"
"""


def test_app_option_picks_app_not_forwarded(tmp_path, monkeypatch):
    """``--app notes`` acts on notes, and the words passed on lack it.

    Acting on the default app would change the wrong bot, and the
    image's ``neurokit auth`` refuses an ``--app`` it does not know.
    """
    apps = tmp_path / ".config/neurokit/apps.toml"
    apps.parent.mkdir(parents=True)
    apps.write_text(_APPS)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NEUROKIT_IN_IMAGE", raising=False)
    calls = []

    def record_call(command, words, app, *rest) -> int:
        """Stands in for the host command; records what it was given."""
        calls.append((command, words, app.service))
        return 0

    monkeypatch.setattr(main, "run_host_command", record_call)

    code = main.main(["auth", "grant", "ana", "--app", "notes"])

    assert code == 0
    assert calls == [("auth", ["grant", "ana"], "notes-gateway")]


def test_status_help_prints_without_saved_app(
    tmp_path, monkeypatch, capsys
) -> None:
    """``status --help`` prints the usage when no app is saved yet.

    A new operator reads a command's help before ``neurokit app add``,
    so a refusal for a missing app would hide how to start.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NEUROKIT_IN_IMAGE", raising=False)

    code = main.main(["status", "--help"])

    assert code == 0
    assert capsys.readouterr().out == commands.USAGES["status"] + "\n"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-command"),
        pytest.param(["frobnicate"], id="unknown-command"),
    ],
)
def test_main_prints_help_for_unknown_command(args, capsys) -> None:
    """A missing or unknown command prints the help on stderr and exits 2.

    The operator learns which commands exist, and a script reading exit
    code 2 can tell a mistyped call from a failing command.
    """
    code = main.main(args)

    assert code == 2
    assert capsys.readouterr().err == commands.render_help() + "\n"


def test_main_prints_installed_version(capsys) -> None:
    """``neurokit --version`` prints a version number, never "unknown".

    The command finds the version by the distribution's name. With a
    wrong name it prints "unknown", and an operator who reports a
    problem cannot say which release they run.
    """
    code = main.main(["--version"])

    assert code == 0
    assert re.fullmatch(r"neurokit \d+\.\d+\.\d+\n", capsys.readouterr().out)
