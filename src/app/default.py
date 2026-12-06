"""``neurokit app default``: pick the app that commands act on."""

from pathlib import Path
from typing import TextIO

from neurokit.app.apps_file import load_apps_file, pick_app, write_apps_file


def set_default_app(name: str, path: Path, stdout: TextIO) -> int:
    """Makes a saved app the one commands act on when ``--app`` is unset.

    Args:
        name: The app to make the default.
        path: The apps.toml to read and write.
        stdout: Where the changed line is printed.

    Returns:
        0 when set. pick_app's ConfigError passes through when no app
        has that name.
    """
    pick_app(name, path)
    saved = load_apps_file(path)
    write_apps_file(path, saved.model_copy(update={"default": name}))
    print(f"neurokit app: {name} is the default", file=stdout)
    return 0
