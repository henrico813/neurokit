"""Reads the three files that set one app.

Read ``load_app_config``, ``load_install_config`` and ``load_people``
first. Each raises ConfigError with one line that names the file, such
as ``install.toml: hermes.chat_apps.discord.channel: unknown field``.
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# App and person names, such as notes-app, used with fullmatch.
_NAME = re.compile(r"[a-z][a-z0-9-]*")
_FORMAT = 1
_DEFAULT_PEOPLE = "~/.config/neurokit/people.toml"


class ConfigError(ValueError):
    """A config file that does not load; the message starts with its path."""


@dataclass(frozen=True)
class ToolRef:
    """One tool the app uses, run in process or behind an MCP server.

    ``path`` is an in-process tool's module file and ``tools_file`` its
    tools file, each relative to the app folder, such as
    ``../sample_tools/notes.py``. A tool behind an MCP server has no
    path; its two fields name the variables holding the server's URL and
    token.
    """

    path: Path | None
    server_url_env: str | None
    server_token_env: str | None
    tools_file: Path


@dataclass(frozen=True)
class AppConfig:
    """What the app author sets in app.toml.

    ``instructions`` goes to the model on every turn. ``skills`` is the
    folder of SKILL.md files, relative to the app folder.
    """

    name: str
    instructions: str
    tools: tuple[ToolRef, ...]
    approve: frozenset[str] = frozenset()
    skills: Path = Path("skills")


@dataclass(frozen=True)
class ChatAppInstall:
    """One [hermes.chat_apps.<name>] table of install.toml."""

    # The name of the variable that holds the bot token, never the token.
    token_env: str
    # Channel IDs where the bot answers.
    channels: frozenset[str] = frozenset()


@dataclass(frozen=True)
class InstallConfig:
    """What the admin sets in install.toml.

    ``people`` and ``data_dir`` are absolute: a relative path in the file
    is taken from install.toml's folder.
    """

    people: Path
    data_dir: Path
    model: str | None = None
    model_url_env: str | None = None
    model_key_env: str | None = None
    # Chat app name, such as "discord", to its token variable and channels.
    chat_apps: Mapping[str, ChatAppInstall] = field(default_factory=dict)


@dataclass(frozen=True)
class Person:
    """One name from people.toml, with its role."""

    name: str
    role: Literal["admin", "user"]


@dataclass(frozen=True)
class People:
    """The people file: each ``<platform>:<id>`` maps to one person.

    A class, not a dict of persons, so a function that takes People says
    it wants the file load_people checked, not any mapping of IDs.
    """

    by_platform_id: Mapping[str, Person]


def load_app_config(path: Path) -> AppConfig:
    """Reads app.toml, refusing an unknown field, a bad name or tool entry.

    A tool entry sets path, or both server_url_env and server_token_env.
    """

    model = _read_toml(path, _AppModel)
    _refuse_bad_name(path, "name", model.name)
    tools = []
    for index, tool in enumerate(model.tools):
        server_envs = (tool.server_url_env, tool.server_token_env)
        in_process = tool.path is not None and server_envs == (None, None)
        on_server = tool.path is None and None not in server_envs
        if not (in_process or on_server):
            raise ConfigError(
                f"{path}: tools.{index}: set path, or both server_url_env "
                "and server_token_env"
            )
        tools.append(
            ToolRef(
                path=None if tool.path is None else Path(tool.path),
                server_url_env=tool.server_url_env,
                server_token_env=tool.server_token_env,
                tools_file=Path(tool.tools_file),
            )
        )
    return AppConfig(
        name=model.name,
        instructions=model.instructions,
        tools=tuple(tools),
        approve=frozenset(model.approve),
        skills=Path(model.skills),
    )


def load_install_config(path: Path) -> InstallConfig:
    """Reads install.toml, refusing an unknown field or a bad token_env.

    ``token_env`` must be a variable name, such as ``NOTES_BOT_TOKEN``, so
    a pasted token is refused without being printed. A relative people or
    data_dir path is taken from install.toml's folder, and ``~`` is
    expanded.
    """

    model = _read_toml(path, _InstallModel)
    return InstallConfig(
        people=_resolve_path(path, model.people),
        data_dir=_resolve_path(path, model.data_dir),
        model=model.model,
        model_url_env=model.model_url_env,
        model_key_env=model.hermes.model_key_env,
        chat_apps={
            name: ChatAppInstall(
                token_env=chat_app.token_env,
                channels=frozenset(chat_app.channels),
            )
            for name, chat_app in model.hermes.chat_apps.items()
        },
    )


def load_people(path: Path) -> People:
    """Reads the host's people.toml, refusing a name or ID listed twice.

    It also refuses an ID not in ``<platform>:<id>`` form and a bad name,
    such as ``2nd-friend``.
    """

    model = _read_toml(path, _PeopleModel)
    by_platform_id: dict[str, Person] = {}
    names: set[str] = set()
    for index, entry in enumerate(model.people):
        where = f"people.{index}"
        _refuse_bad_name(path, f"{where}.name", entry.name)
        if entry.name in names:
            raise ConfigError(
                f"{path}: {where}.name: {entry.name} is listed twice"
            )
        names.add(entry.name)
        person = Person(name=entry.name, role=entry.role)
        for platform_id in entry.ids:
            platform, _, chat_id = platform_id.partition(":")
            if not platform or not chat_id:
                raise ConfigError(
                    f"{path}: {where}.ids: {platform_id!r} is not in "
                    "<platform>:<id> form"
                )
            if platform_id in by_platform_id:
                raise ConfigError(
                    f"{path}: {where}.ids: {platform_id} is listed twice"
                )
            by_platform_id[platform_id] = person
    return People(by_platform_id=by_platform_id)


class _StrictModel(BaseModel):
    """Refuses an unknown key and a value of the wrong TOML type."""

    model_config = ConfigDict(extra="forbid", strict=True)


class _ToolModel(_StrictModel):
    """One [[tools]] entry of app.toml."""

    path: str | None = None
    server_url_env: str | None = None
    server_token_env: str | None = None
    tools_file: str


class _AppModel(_StrictModel):
    """app.toml as TOML gives it."""

    format: Literal[1]
    name: str
    instructions: str
    tools: list[_ToolModel]
    approve: list[str] = []
    skills: str = "skills"


class _ChatAppModel(_StrictModel):
    """One [hermes.chat_apps.<name>] table."""

    token_env: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    channels: list[str] = []


class _HermesModel(_StrictModel):
    """The [hermes] table of install.toml."""

    model_key_env: str | None = None
    chat_apps: dict[str, _ChatAppModel] = {}


class _InstallModel(_StrictModel):
    """install.toml as TOML gives it."""

    format: Literal[1]
    people: str = _DEFAULT_PEOPLE
    data_dir: str
    model: str | None = None
    model_url_env: str | None = None
    hermes: _HermesModel = Field(default_factory=_HermesModel)


class _PersonModel(_StrictModel):
    """One [[people]] entry of people.toml."""

    name: str
    role: Literal["admin", "user"]
    ids: list[str]


class _PeopleModel(_StrictModel):
    """people.toml as TOML gives it."""

    format: Literal[1]
    people: list[_PersonModel]


def _read_toml[M: _StrictModel](path: Path, model: type[M]) -> M:
    """Parses one TOML file with its strict model, or raises ConfigError."""

    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except OSError as error:
        raise ConfigError(f"{path}: cannot read: {error.strerror}") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: not UTF-8 text: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: not valid TOML: {error}") from error
    # Checked before the model, so a newer file names its format rather
    # than a field this version does not know.
    found = data.get("format", _FORMAT)
    # type() rather than ==, since True == 1 and 1.0 == 1 in Python.
    if type(found) is not int or found != _FORMAT:
        raise ConfigError(
            f"{path}: format is {found!r}; this neurokit reads only "
            f"format = {_FORMAT}"
        )
    try:
        return model.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        problem = (
            "unknown field"
            if first["type"] == "extra_forbidden"
            else first["msg"]
        )
        raise ConfigError(f"{path}: {where}: {problem}") from error


def _refuse_bad_name(path: Path, where: str, name: str) -> None:
    """Raises ConfigError when name does not match _NAME."""

    if not _NAME.fullmatch(name):
        raise ConfigError(
            f"{path}: {where}: {name} must start with a lowercase letter "
            "and use only a-z, 0-9 and -"
        )


def _resolve_path(install_path: Path, raw: str) -> Path:
    """Expands ``~`` and takes a relative path from install.toml's folder."""

    try:
        path = Path(raw).expanduser()
    except RuntimeError as error:
        raise ConfigError(
            f"{install_path}: {raw}: cannot find the home folder"
        ) from error
    if path.is_absolute():
        return path
    return install_path.absolute().parent / path
