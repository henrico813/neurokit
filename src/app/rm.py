"""``neurokit app rm``: forget a saved app."""

from pathlib import Path
from typing import TextIO

from neurokit.app.apps_file import (
    AppsFile,
    load_apps_file,
    pick_app,
    write_apps_file,
)


def remove_app(name: str, path: Path, stdout: TextIO) -> int:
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
