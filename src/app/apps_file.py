"""Reads and writes apps.toml, which says where each saved app runs.

The ``neurokit app`` sub-commands beside this module share it. Operator
commands call ``pick_app`` to get the app that ``--app`` or the default
names.
"""

import os
import tempfile
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from neurokit.app.config import (
    ConfigError,
    is_valid_app_or_person_name,
    quote_toml_string,
)
from neurokit.cli.transport import AppEntry

APPS_FILE = Path("~/.config/neurokit/apps.toml")


class AppsFile(BaseModel):
    """The whole apps.toml: the default app's name and each saved app."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    default: str | None = Field(
        default=None, description="the app to act on when --app is unset"
    )
    apps: dict[str, AppEntry] = Field(
        default={}, description="each saved app, as an [apps.<name>] table"
    )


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
            elif isinstance(value, int):
                lines.append(f"{field} = {value}")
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
