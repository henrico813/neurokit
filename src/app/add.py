"""``neurokit app add``: save where an app runs."""

from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from neurokit.app.apps_file import AppsFile, load_apps_file, write_apps_file
from neurokit.app.config import ConfigError, is_valid_app_or_person_name
from neurokit.cli.commands import APP_USAGE
from neurokit.cli.flags import FlagError, FlagParser
from neurokit.cli.transport import AppEntry


def add_app(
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
    parser.add_argument("--admin-service")
    parser.add_argument("--app-user", type=int)
    try:
        flags = parser.parse_args(args)
    except FlagError as error:
        print(f"neurokit app add: {error}", file=stderr)
        print(APP_USAGE, file=stderr)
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
        admin_service=flags.admin_service,
        app_user=flags.app_user,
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
