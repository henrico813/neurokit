"""``neurokit app show``: one saved app's settings and docker calls."""

import shlex
from typing import TextIO

from neurokit.cli.transport import AppEntry, compose_argv


def show_app(name: str, app: AppEntry, stdout: TextIO) -> None:
    """Prints an app's settings and the main docker call of four commands.

    Args:
        name: The app's saved name.
        app: The app's settings.
        stdout: Where the lines are printed.
    """
    print(f"[apps.{name}]", file=stdout)
    for field, value in app.model_dump(exclude_none=True).items():
        print(f"{field} = {value}", file=stdout)
    admin = app.admin_service or app.service
    calls = {
        "status": ["ps", "--format", "json"],
        "logs": ["logs", "--no-log-prefix", "--tail", "50", app.service],
        "restart": ["restart", app.service],
        "auth": ["run", "--rm", "--no-deps", admin, "neurokit"],
    }
    for command, words in calls.items():
        argv = shlex.join(compose_argv(app, words))
        print(f"{command}: {argv}", file=stdout)
