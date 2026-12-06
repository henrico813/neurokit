"""``neurokit app list``: the saved apps."""

from typing import TextIO

from neurokit.app.apps_file import AppsFile


def list_apps(saved: AppsFile, stdout: TextIO) -> None:
    """Prints one line per saved app, with ``*`` before the default.

    Args:
        saved: The saved apps.
        stdout: Where the lines are printed.
    """
    for name, app in saved.apps.items():
        mark = "*" if name == saved.default else " "
        where = f"ssh {app.ssh}" if app.ssh else "local"
        print(f"{mark} {name}  {where}  {app.compose_project}", file=stdout)
