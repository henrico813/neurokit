"""Reads the three files that set one app.

Read ``load_app_config``, ``load_install_config`` and ``load_people``
first. Each raises ConfigError with one line that starts with the file's
path, such as ``<path>: gateway.chat_apps.discord.channel: unknown field``.
"""

import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

# App and person names, such as notes-app, used with fullmatch.
_NAME = re.compile(r"[a-z][a-z0-9-]*")
# A token variable's name, never the token itself, used with fullmatch.
_TOKEN_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FORMAT = 1
DEFAULT_PEOPLE = "~/.config/neurokit/people.toml"


class ConfigError(ValueError):
    """A config file that does not load; the message starts with its path."""


def is_valid_app_or_person_name(name: str) -> bool:
    """Tells whether name can name an app or a person in a config file."""

    return _NAME.fullmatch(name) is not None


def is_valid_env_variable_name(name: str) -> bool:
    """Tells whether name can name the variable that holds a token."""

    return _TOKEN_ENV.fullmatch(name) is not None


class _StrictModel(BaseModel):
    """Refuses an unknown key and a wrong TOML type; the model is frozen."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _check_name(name: str) -> str:
    """Returns name, or raises when it is not a valid app or person name."""

    if not is_valid_app_or_person_name(name):
        raise ValueError(
            f"{name} must start with a lowercase letter and use only "
            "a-z, 0-9 and -"
        )
    return name


def _check_token_env(token_env: str) -> str:
    """Returns token_env, or raises when it is not a variable name."""

    if not is_valid_env_variable_name(token_env):
        # A bad value can itself be a pasted token, so it is not echoed.
        raise ValueError(
            "must be a variable name, such as NOTES_BOT_TOKEN, never "
            "the token itself"
        )
    return token_env


def _as_path(raw: object) -> object:
    """Turns a TOML string into a Path; any other type fails like a str."""

    if isinstance(raw, str):
        return Path(raw)
    if isinstance(raw, Path):
        return raw
    raise ValueError("Input should be a valid string")


def _require_list(raw: object) -> object:
    """Passes a TOML array on to be checked and built into a frozenset.

    Any other type fails like a list. The elements are checked as strings
    before the set is built, so an unhashable element fails with a message.
    """

    if isinstance(raw, (list, tuple, frozenset, set)):
        return raw
    raise ValueError("Input should be a valid list")


def _as_tuple(raw: object) -> object:
    """Turns a TOML array into a tuple; any other type fails like a list."""

    if isinstance(raw, list):
        return tuple(raw)
    if isinstance(raw, tuple):
        return raw
    raise ValueError("Input should be a valid list")


# TOML gives strings and arrays. _TomlPath and _TomlSet convert them to the
# public types, which strict mode would not, and the name types only check.
_TomlPath = Annotated[Path, BeforeValidator(_as_path)]
_TomlSet = Annotated[
    frozenset[str], BeforeValidator(_require_list), Field(strict=False)
]
_TomlName = Annotated[str, AfterValidator(_check_name)]
_TomlEnvName = Annotated[str, AfterValidator(_check_token_env)]


class ToolRef(_StrictModel):
    """One tool the app uses, run in process or behind an MCP server.

    ``tools_file`` is the tool's tools file, which every entry needs.
    ``path`` is an in-process tool's module file. Both are relative to the
    app folder, such as ``../sample_tools/notes.py``. A tool behind an MCP
    server has no ``path``; its two fields name the variables holding the
    server's URL and token.
    """

    path: _TomlPath | None = None
    server_url_env: _TomlEnvName | None = None
    server_token_env: _TomlEnvName | None = None
    tools_file: _TomlPath

    @model_validator(mode="after")
    def refuse_mixed_tool_kinds(self) -> "ToolRef":
        """Refuses an entry that mixes kinds, or sets half a server pair."""

        server_envs = (self.server_url_env, self.server_token_env)
        in_process = self.path is not None and server_envs == (None, None)
        on_server = self.path is None and None not in server_envs
        if not (in_process or on_server):
            raise ValueError(
                "set path, or both server_url_env and server_token_env"
            )
        return self


class AppConfig(_StrictModel):
    """What the app author sets in app.toml.

    ``instructions`` goes to the model on every turn. ``skills`` is the
    folder of SKILL.md files, relative to the app folder.
    """

    format: Literal[1]
    name: _TomlName
    instructions: str
    tools: Annotated[tuple[ToolRef, ...], BeforeValidator(_as_tuple)]
    approve: _TomlSet = frozenset()
    skills: _TomlPath = Path("skills")


class ChatAppInstall(_StrictModel):
    """One [gateway.chat_apps.<name>] table of install.toml."""

    # The name of the variable that holds the bot token, never the token.
    token_env: _TomlEnvName
    # Channel IDs where the bot answers.
    channels: _TomlSet = frozenset()


class GatewayInstall(_StrictModel):
    """The [gateway] table of install.toml."""

    model_key_env: _TomlEnvName | None = None
    # Chat app name, such as "discord", to its token variable and channels.
    chat_apps: Mapping[str, ChatAppInstall] = {}


class InstallConfig(_StrictModel):
    """What the admin sets in install.toml.

    ``people`` and ``data_dir`` are absolute after load_install_config:
    a relative path in the file is taken from install.toml's folder.
    """

    format: Literal[1]
    people: _TomlPath = Path(DEFAULT_PEOPLE)
    data_dir: _TomlPath
    model: str | None = None
    model_url_env: _TomlEnvName | None = None
    gateway: GatewayInstall = Field(default_factory=GatewayInstall)


class Person(_StrictModel):
    """One name from people.toml, with its role and chat app IDs."""

    name: _TomlName
    role: Literal["admin", "user"]
    ids: Annotated[tuple[str, ...], BeforeValidator(_as_tuple)]


class People(_StrictModel):
    """The people file: each ``<platform>:<id>`` maps to one person.

    A class, not a dict of persons, so a function that takes People says
    it wants the file load_people checked, not any mapping of IDs.
    """

    by_platform_id: Mapping[str, Person]


class _PeopleToml(_StrictModel):
    """people.toml as TOML gives it, before the IDs are mapped."""

    format: Literal[1]
    people: list[Person]


def load_app_config(path: Path) -> AppConfig:
    """Reads app.toml, refusing an unknown field, a bad name or tool entry.

    A tool entry sets path, or both server_url_env and server_token_env.
    """

    return _read_toml(path, AppConfig)


def load_install_config(path: Path) -> InstallConfig:
    """Reads install.toml, refusing an unknown field or a bad token_env.

    ``token_env`` must be a variable name, such as ``NOTES_BOT_TOKEN``, so
    a pasted token is refused without being printed. A relative people or
    data_dir path is taken from install.toml's folder, and ``~`` is
    expanded.
    """

    config = _read_toml(path, InstallConfig)
    return config.model_copy(
        update={
            "people": _resolve_path(path, config.people),
            "data_dir": _resolve_path(path, config.data_dir),
        }
    )


def load_people(path: Path) -> People:
    """Reads the host's people.toml, refusing a name or ID listed twice.

    It also refuses an ID not in ``<platform>:<id>`` form; the ``Person``
    model refuses a bad name, such as ``2nd-friend``, as the file loads.
    """

    by_platform_id: dict[str, Person] = {}
    names: set[str] = set()
    for index, entry in enumerate(_read_toml(path, _PeopleToml).people):
        where = f"people.{index}"
        if entry.name in names:
            raise ConfigError(
                f"{path}: {where}.name: {entry.name} is listed twice"
            )
        names.add(entry.name)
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
            by_platform_id[platform_id] = entry
    return People(by_platform_id=by_platform_id)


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
            # pydantic prefixes a validator's message with its own words.
            else first["msg"].removeprefix("Value error, ")
        )
        raise ConfigError(f"{path}: {where}: {problem}") from error


def _resolve_path(install_path: Path, raw: Path) -> Path:
    """Expands ``~`` and takes a relative path from install.toml's folder."""

    try:
        path = raw.expanduser()
    except RuntimeError as error:
        raise ConfigError(
            f"{install_path}: {raw}: cannot find the home folder"
        ) from error
    if path.is_absolute():
        return path
    return install_path.absolute().parent / path
