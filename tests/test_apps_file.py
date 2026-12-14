"""Tests for ``neurokit app``, which saves where each app runs."""

import io
from pathlib import Path

import pytest

from neurokit.app.apps_file import pick_app
from neurokit.app.config import ConfigError
from neurokit.cli.main import run_app_command


def _run(path: Path, *words: str) -> str:
    """Runs ``neurokit app`` on path and returns stdout; it must pass."""
    stdout = io.StringIO()
    assert run_app_command(words, stdout, io.StringIO(), path) == 0
    return stdout.getvalue()


def test_app_add_keeps_settings_and_default(tmp_path: Path) -> None:
    """Saved settings read back unchanged, and the first app is default.

    Operator commands without --app act on the default, so a lost
    default or setting, such as a compose path with a space, a quote or
    a backslash, which TOML refuses unescaped, sends every command to
    the wrong place or makes apps.toml unreadable.
    """
    path = tmp_path / "apps.toml"
    _run(
        path,
        "add",
        "notes",
        "--ssh",
        "myserver",
        "--compose",
        "ai",
        "--service",
        "gateway",
        "--compose-file",
        '/srv/my "app"/c\\d.yaml',
    )
    _run(path, "add", "tv", "--local", "--compose", "tv", "--service", "g")

    listed = _run(path, "list")

    assert pick_app(None, path).ssh == "myserver"
    assert pick_app(None, path).compose_files == ['/srv/my "app"/c\\d.yaml']
    assert listed.splitlines()[0].startswith("* notes")


def test_app_add_saves_admin_fields(tmp_path: Path) -> None:
    """The admin service name and the app user round-trip unchanged.

    The admin service runs auth and invite, and ``compose exec`` reads
    the log as the app user. If either value is lost or saved as a
    quoted string, which pydantic refuses as an int, every command
    reaches the wrong container or user.
    """
    path = tmp_path / "apps.toml"

    _run(
        path,
        "add",
        "notes",
        "--ssh",
        "myserver",
        "--compose",
        "ai",
        "--service",
        "gateway",
        "--admin-service",
        "admin",
        "--app-user",
        "1000",
    )

    saved = pick_app(None, path)
    assert saved.admin_service == "admin"
    assert saved.app_user == 1000
    assert "app_user = 1000" in path.read_text(encoding="utf-8")


def test_app_add_local_saves_absolute_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local app's relative compose and env paths are saved absolute.

    Docker reads a relative path from the folder each command runs in.
    Saved as typed, ``compose.yaml`` would pick another app's compose
    file whenever the operator runs neurokit in that app's folder.
    """
    path = tmp_path / "apps.toml"
    monkeypatch.chdir(tmp_path)

    _run(
        path,
        "add",
        "tv",
        "--local",
        "--compose",
        "tv",
        "--service",
        "g",
        "--compose-file",
        "compose.yaml",
        "--env-file",
        ".env",
    )

    saved = pick_app("tv", path)
    assert saved.compose_files == [str(tmp_path.resolve() / "compose.yaml")]
    assert saved.env_file == str(tmp_path.resolve() / ".env")


def test_app_add_refuses_saved_name(tmp_path: Path) -> None:
    """Adding a name that is already saved fails and keeps the saved app.

    Without the refusal a second add would silently replace the app's
    settings, and every operator command would then act on the new
    compose project.
    """
    path = tmp_path / "apps.toml"
    _run(path, "add", "notes", "--local", "--compose", "n", "--service", "g")

    stderr = io.StringIO()
    words = ("add", "notes", "--local", "--compose", "x", "--service", "g")
    assert run_app_command(words, io.StringIO(), stderr, path) == 1
    assert "already saved" in stderr.getvalue()

    assert pick_app("notes", path).compose_project == "n"


def test_app_rm_clears_default_keeps_others(tmp_path: Path) -> None:
    """Removing the default app clears the default and keeps other apps.

    A default naming a removed app would make every operator command
    fail with a confusing missing-app refusal, and losing the other
    apps would lose the operator's saved settings.
    """
    path = tmp_path / "apps.toml"
    _run(path, "add", "notes", "--local", "--compose", "n", "--service", "g")
    _run(path, "add", "tv", "--local", "--compose", "tv", "--service", "g")

    _run(path, "rm", "notes")

    assert pick_app("tv", path).compose_project == "tv"
    with pytest.raises(ConfigError, match="no default app"):
        pick_app(None, path)
