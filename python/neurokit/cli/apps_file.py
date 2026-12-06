"""Reads and writes apps.toml, which says where each saved app runs.

Read ``run_app_command`` first. Operator commands call ``pick_app`` to
get the app that ``--app`` or the default names.
"""

import os
import shlex
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from neurokit.app.config import (
    ConfigError,
    is_valid_app_or_person_name,
    quote_toml_string,
)
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.transport import AppEntry, compose_argv

APPS_FILE = Path("~/.config/neurokit/apps.toml")
USAGE = """usage: neurokit app <add|list|show|rm|default> ...

Saves where each app runs, in
~/.config/neurokit/apps.toml. Edit the file or use
these commands; the commands rewrite the file and
drop its comments.

  add <name> (--ssh <host> | --local)
      --compose <project> --service <service>
      [--compose-file <path>]... [--env-file <path>]
                  save an app; --local saves each
                  path as an absolute path
  list            saved apps; * marks the default
  show <name>     one app's settings, and the main docker
                  call of status, logs, restart and auth
  rm <name>       forget an app (changes nothing on it)
  default <name>  act on this app when --app is unset

Without --compose-file, compose reads compose.yaml
from the folder each command runs in."""


class AppsFile(BaseModel):
    """The whole apps.toml: the default app's name and each saved app."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    default: str | None = Field(
        default=None, description="the app to act on when --app is unset"
    )
    apps: dict[str, AppEntry] = Field(
        default={}, description="each saved app, as an [apps.<name>] table"
    )


def run_app_command(
    args: Sequence[str],
    stdout: TextIO,
    stderr: TextIO,
    path: Path = APPS_FILE,
) -> int:
    """Runs ``neurokit app <command>`` and returns its exit code.

    Args:
        args: The words after ``app``, such as ``["rm", "notes"]``.
        stdout: Where lists, settings and help are printed.
        stderr: Where refusals and usage mistakes are printed.
        path: The apps.toml to read and write.

    Returns:
        0 on success, 1 for a refusal, or 2 for a usage mistake.
    """
    words = list(args)
    if words[:1] in (["-h"], ["--help"]):
        print(USAGE, file=stdout)
        return 0
    try:
        match words:
            case ["add", *rest]:
                return _add_app(rest, path, stdout, stderr)
            case ["list"]:
                _list_apps(load_apps_file(path), stdout)
                return 0
            case ["show", name]:
                _show_app(name, pick_app(name, path), stdout)
                return 0
            case ["rm", name]:
                return _remove_app(name, path, stdout)
            case ["default", name]:
                pick_app(name, path)
                saved = load_apps_file(path)
                write_apps_file(
                    path, saved.model_copy(update={"default": name})
                )
                print(f"neurokit app: {name} is the default", file=stdout)
                return 0
    except ConfigError as error:
        print(f"neurokit app: {error}", file=stderr)
        return 1
    print(USAGE, file=stderr)
    return 2


def load_apps_file(path: Path = APPS_FILE) -> AppsFile:
    """Reads apps.toml; a missing file holds no apps.

    Args:
        path: The apps.toml to read.

    Returns:
        The saved apps and the default.

    Raises:
        ConfigError: When the file cannot be read or parsed, or has an
            unknown key or a wrong type.
    """
    file = path.expanduser()
    try:
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return AppsFile()
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{file}: cannot read: {error}") from error
    try:
        return AppsFile.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise ConfigError(f"{file}: {where}: {first['msg']}") from error


def write_apps_file(path: Path, saved: AppsFile) -> None:
    """Replaces apps.toml whole through a temporary file beside it.

    A failed write leaves the old file as it was. The new file holds
    only saved's settings, so comments in the old file are lost. The
    folder is created when missing.

    Args:
        path: The apps.toml to write.
        saved: The apps and the default to write.

    Raises:
        ConfigError: When the file cannot be written.
    """
    lines = []
    if saved.default is not None:
        lines += [f"default = {quote_toml_string(saved.default)}", ""]
    for name, app in saved.apps.items():
        key = (
            name
            if is_valid_app_or_person_name(name)
            else (quote_toml_string(name))
        )
        lines.append(f"[apps.{key}]")
        for field, value in app.model_dump(exclude_none=True).items():
            if isinstance(value, list):
                items = ", ".join(quote_toml_string(item) for item in value)
                lines.append(f"{field} = [{items}]")
            else:
                lines.append(f"{field} = {quote_toml_string(value)}")
        lines.append("")
    # resolve keeps a symlinked apps.toml a link, as the rename then
    # replaces its target.
    file = path.expanduser().resolve()
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=file.parent, suffix=".toml")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write("\n".join(lines))
            os.replace(temporary, file)
        finally:
            # After the rename the temporary name is gone, so this
            # removes only what a failed write left.
            Path(temporary).unlink(missing_ok=True)
    except OSError as error:
        raise ConfigError(f"{file}: cannot write: {error.strerror}") from error


def pick_app(name: str | None, path: Path = APPS_FILE) -> AppEntry:
    """Returns the saved app called name, or the default app when None.

    Args:
        name: The ``--app`` value, or None.
        path: The apps.toml to read.

    Returns:
        The app's settings.

    Raises:
        ConfigError: When no app has that name, or name is None and no
            default is set.
    """
    saved = load_apps_file(path)
    chosen = name if name is not None else saved.default
    if chosen is None:
        raise ConfigError("no default app; run neurokit app add")
    if chosen not in saved.apps:
        raise ConfigError(f"no saved app {chosen}; see neurokit app list")
    return saved.apps[chosen]


def _add_app(
    args: Sequence[str], path: Path, stdout: TextIO, stderr: TextIO
) -> int:
    """Saves a new app; the first saved app becomes the default.

    Args:
        args: The words after ``add``.
        path: The apps.toml to read and write.
        stdout: Where the saved line is printed.
        stderr: Where usage mistakes are printed.

    Returns:
        0 when saved, or 2 for a usage mistake.

    Raises:
        ConfigError: When the name is taken or not a valid app name.
    """
    parser = FlagParser("neurokit app add")
    parser.add_argument("name")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--ssh")
    where.add_argument("--local", action="store_true")
    parser.add_argument("--compose", required=True)
    parser.add_argument("--service", required=True)
    parser.add_argument("--compose-file", action="append", default=[])
    parser.add_argument("--env-file")
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"neurokit app add: {error}", file=stderr)
        print(USAGE, file=stderr)
        return 2
    if not is_valid_app_or_person_name(flags.name):
        raise ConfigError(
            f"app name {flags.name} must start with a lowercase letter "
            "and use only a-z, 0-9 and -"
        )
    saved = load_apps_file(path)
    if flags.name in saved.apps:
        raise ConfigError(f"{flags.name} is already saved; rm it first")
    compose_files, env_file = flags.compose_file, flags.env_file
    if flags.local:
        # Docker reads a relative path from the folder each later
        # command runs in, which may hold another app's compose.yaml.
        compose_files = [_make_path_absolute(item) for item in compose_files]
        if env_file is not None:
            env_file = _make_path_absolute(env_file)
    app = AppEntry(
        ssh=flags.ssh,
        compose_project=flags.compose,
        service=flags.service,
        compose_files=compose_files,
        env_file=env_file,
    )
    write_apps_file(
        path,
        AppsFile(
            default=saved.default or flags.name,
            apps={**saved.apps, flags.name: app},
        ),
    )
    print(f"neurokit app: saved {flags.name}", file=stdout)
    return 0


def _make_path_absolute(path: str) -> str:
    """Returns path as an absolute path on this machine.

    For example ``compose.yaml`` typed in /srv/tv gives
    ``/srv/tv/compose.yaml``, and ``~`` becomes the home folder.

    Args:
        path: A path as the operator typed it.

    Returns:
        The absolute path.
    """
    return str(Path(path).expanduser().resolve())


def _list_apps(saved: AppsFile, stdout: TextIO) -> None:
    """Prints one line per saved app, with ``*`` before the default.

    Args:
        saved: The saved apps.
        stdout: Where the lines are printed.
    """
    for name, app in saved.apps.items():
        mark = "*" if name == saved.default else " "
        where = f"ssh {app.ssh}" if app.ssh else "local"
        print(f"{mark} {name}  {where}  {app.compose_project}", file=stdout)


def _show_app(name: str, app: AppEntry, stdout: TextIO) -> None:
    """Prints an app's settings and the main docker call of four commands.

    Args:
        name: The app's saved name.
        app: The app's settings.
        stdout: Where the lines are printed.
    """
    print(f"[apps.{name}]", file=stdout)
    for field, value in app.model_dump(exclude_none=True).items():
        print(f"{field} = {value}", file=stdout)
    calls = {
        "status": ["ps", "--format", "json"],
        "logs": ["logs", "--no-log-prefix", "--tail", "50", app.service],
        "restart": ["restart", app.service],
        "auth": ["run", "--rm", "--no-deps", app.service, "neurokit"],
    }
    for command, words in calls.items():
        argv = shlex.join(compose_argv(app, words))
        print(f"{command}: {argv}", file=stdout)


def _remove_app(name: str, path: Path, stdout: TextIO) -> int:
    """Forgets a saved app; removing the default clears the default.

    Args:
        name: The app to forget.
        path: The apps.toml to read and write.
        stdout: Where the removed line is printed.

    Returns:
        0 when removed. pick_app's ConfigError passes through when no
        app has that name.
    """
    pick_app(name, path)
    saved = load_apps_file(path)
    apps = {key: app for key, app in saved.apps.items() if key != name}
    default = None if saved.default == name else saved.default
    write_apps_file(path, AppsFile(default=default, apps=apps))
    print(f"neurokit app: forgot {name}", file=stdout)
    return 0
