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
    PositiveInt,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from neurokit.access.people_file import (
    PeopleFileError,
    PeopleFileFormat,
    load_people_file,
)

# App and person names, such as notes-app, used with fullmatch.
_NAME = re.compile(r"[a-z][a-z0-9-]*")
# An environment variable's name, never its value, used with fullmatch.
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FORMAT = 1
DEFAULT_PEOPLE = "~/.config/neurokit/people.toml"


class ConfigError(ValueError):
    """A config file that does not load; the message starts with its path.

    The loaders in this module raise it, and start_app prints its message
    on one line.
    """


def is_valid_app_or_person_name(name: str) -> bool:
    """Tells whether name can name an app or a person in a config file.

    _check_name, init and ``neurokit app add`` call it, so the rule is
    defined once.

    Args:
        name: The text to check.

    Returns:
        True when name starts with a lowercase letter and uses only
        lowercase letters, digits and hyphens.
    """
    return _NAME.fullmatch(name) is not None


def is_valid_env_variable_name(name: str) -> bool:
    """Tells whether name can name an environment variable.

    _check_env_name and init both call it, so one rule covers the
    config files and the init flags.

    Args:
        name: The text to check.

    Returns:
        True when name starts with a letter or underscore and uses only
        letters, digits and underscores.
    """
    return _ENV_NAME.fullmatch(name) is not None


def quote_toml_string(value: str) -> str:
    """Returns value as a TOML basic string.

    TOML refuses a raw quote, backslash, control character or DEL, so
    those are escaped; every other character, an emoji included, stays.

    Args:
        value: The text to quote.

    Returns:
        The text in double quotes, with the characters TOML refuses
        escaped.
    """
    quoted = ['"']
    for char in value:
        code = ord(char)
        if char in {'"', "\\"}:
            quoted.append(f"\\{char}")
        elif code < 0x20 or code == 0x7F:
            quoted.append(f"\\u{code:04x}")
        else:
            quoted.append(char)
    quoted.append('"')
    return "".join(quoted)


class _StrictModel(BaseModel):
    """Refuses an unknown key and a wrong TOML type; the model is frozen.

    The models in this module inherit it, so an unknown key or a wrong
    TOML type fails the same way in each file.
    """

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _check_name(name: str) -> str:
    """Returns name, or raises when it is not a valid app or person name.

    Pydantic runs it after each name is read, so an AppConfig or Person
    never holds an invalid name.

    Args:
        name: The app or person name to check.

    Returns:
        The same name.

    Raises:
        ValueError: When name does not match the name rules.
    """
    if not is_valid_app_or_person_name(name):
        raise ValueError(
            f"{name} must start with a lowercase letter and use only "
            "a-z, 0-9 and -"
        )
    return name


def _check_env_name(env_name: str) -> str:
    """Returns env_name, or raises when it is not a variable name.

    Pydantic runs it on each variable-name field, so a pasted secret is
    refused without being echoed.

    Args:
        env_name: The variable name to check.

    Returns:
        The same name.

    Raises:
        ValueError: When env_name is not a valid variable name. The
            message never repeats the value.
    """
    if not is_valid_env_variable_name(env_name):
        # A bad value can itself be a pasted secret, so it is not echoed.
        raise ValueError(
            "must be a variable name, such as NOTES_BOT_TOKEN, never its value"
        )
    return env_name


def _as_path(raw: object) -> object:
    """Turns a TOML string into a Path; any other type fails like a str.

    Pydantic runs it before the Path check, since strict mode refuses a
    TOML string for a Path.

    Args:
        raw: The value parsed from TOML.

    Returns:
        A Path made from the string, or the Path unchanged.

    Raises:
        ValueError: When raw is neither a string nor a Path.
    """
    if isinstance(raw, str):
        return Path(raw)
    if isinstance(raw, Path):
        return raw
    raise ValueError("Input should be a valid string")


def _require_list(raw: object) -> object:
    """Refuses any value but an array, so the message says list.

    Pydantic then checks each element as a string and builds the frozenset.

    Args:
        raw: The value parsed from TOML.

    Returns:
        raw, unchanged, when it is a list, tuple, set or frozenset.

    Raises:
        ValueError: When raw is none of those types.
    """
    if isinstance(raw, (list, tuple, frozenset, set)):
        return raw
    raise ValueError("Input should be a valid list")


def _as_tuple(raw: object) -> object:
    """Turns a TOML array into a tuple; any other type fails like a list.

    Pydantic runs it before the strict tuple check, since strict mode
    refuses a TOML array for a tuple.

    Args:
        raw: The value parsed from TOML.

    Returns:
        A tuple of the array's items, or raw unchanged when it is a tuple.

    Raises:
        ValueError: When raw is neither a list nor a tuple.
    """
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
_TomlEnvName = Annotated[str, AfterValidator(_check_env_name)]


class ToolRef(_StrictModel):
    """One tool the app uses, run in process or behind an MCP server.

    ``tools_file`` is the tool's tools file, which every entry needs.
    ``path`` is an in-process tool's module file. Both are relative to the
    app folder, such as ``../sample_tools/notes.py``. A tool behind an MCP
    server has no ``path``; its two fields name the variables holding the
    server's URL and token. ``kind`` says how the tool answers:
    ``"neurokit"``, the default, for a tool built on NeuroKit, or
    ``"mcp"``, for an imported server that answers in plain MCP. Kind
    ``"mcp"`` needs the two server fields.
    """

    kind: Literal["neurokit", "mcp"] = "neurokit"
    path: _TomlPath | None = None
    server_url_env: _TomlEnvName | None = None
    server_token_env: _TomlEnvName | None = None
    tools_file: _TomlPath

    @model_validator(mode="after")
    def refuse_mixed_tool_kinds(self) -> "ToolRef":
        """Refuses an entry that is not one of in-process or on a server.

        Pydantic runs it after all fields are set, so both server fields
        and kind are visible.

        Returns:
            The entry itself, when it is valid.

        Raises:
            ValueError: When the entry sets neither a path nor both server
                fields, sets a path with a server field, or sets kind
                "mcp" with a path.
        """
        server_envs = (self.server_url_env, self.server_token_env)
        in_process = self.path is not None and server_envs == (None, None)
        on_server = self.path is None and None not in server_envs
        if not (in_process or on_server):
            raise ValueError(
                "set path, or both server_url_env and server_token_env"
            )
        if self.kind == "mcp" and self.path is not None:
            raise ValueError('kind = "mcp" needs server fields, not path')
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
    """One [gateway.chat_apps.<name>] table of install.toml.

    The chat_apps table of GatewayInstall maps each app name to one of
    these.
    """

    # The name of the variable that holds the bot token, never the token.
    token_env: _TomlEnvName
    # Channel IDs where the bot answers.
    channels: _TomlSet = frozenset()
    # The name of a variable holding more channel IDs, such as "333,444".
    channels_env: _TomlEnvName | None = None
    # Matrix's homeserver URL, such as "https://matrix.example.org".
    homeserver: str | None = None
    # The bot account's Matrix ID, such as `@notes:example.org`.
    bot_id: str | None = None


class GatewayInstall(_StrictModel):
    """The [gateway] table of install.toml.

    InstallConfig.gateway defaults to an empty one, so install.toml may
    leave out [gateway].
    """

    model_key_env: _TomlEnvName | None = None
    # The variable that, when true, lets the bot answer messages that do
    # not mention it. read_answer_without_mention reads it.
    answer_without_mention_env: _TomlEnvName | None = None
    # Chat app name, such as "discord", to its token variable and channels.
    chat_apps: Mapping[str, ChatAppInstall] = {}
    # A chat idle this long starts a new history on its next message, as
    # does its first message after each 4 AM. The cap is one year, since
    # Hermes fails on every message once its date sum passes year 9999.
    session_idle_minutes: Annotated[PositiveInt, Field(le=525_600)] = 1440
    # False keeps each chat's history with no idle or daily reset.
    reset_sessions: bool = True

    @model_validator(mode="after")
    def refuse_idle_minutes_without_resets(self) -> "GatewayInstall":
        """Refuses ``session_idle_minutes`` when ``reset_sessions`` is false.

        With both set, the admin could not tell whether chats reset.

        Returns:
            The table itself, when it is valid.

        Raises:
            ValueError: When session_idle_minutes is set and reset_sessions
                is false.
        """
        idle_minutes_set = "session_idle_minutes" in self.model_fields_set
        if idle_minutes_set and not self.reset_sessions:
            raise ValueError(
                "set session_idle_minutes or reset_sessions = false, not both"
            )
        return self


class InstallConfig(_StrictModel):
    """What the admin sets in install.toml.

    ``people``, ``data_dir`` and each ``tool_output_dirs`` path are
    absolute after load_install_config: a relative path in the file is
    taken from install.toml's folder.
    """

    format: Literal[1]
    people: _TomlPath = Path(DEFAULT_PEOPLE)
    data_dir: _TomlPath
    model: str | None = None
    # The variable that holds the model's name, in place of model.
    # Stays below model, since refuse_two_model_sources reads model.
    model_env: _TomlEnvName | None = None
    model_url_env: _TomlEnvName | None = None
    gateway: GatewayInstall = Field(default_factory=GatewayInstall)
    # A tool's name, its tools file's "tool", to where its MCP server's
    # output folder is mounted in the gateway's container.
    tool_output_dirs: Mapping[str, _TomlPath] = {}
    # Tools whose returned files the gateway deletes an hour after they
    # come back. It deletes no other tool's files.
    delete_files_from: _TomlSet = frozenset()
    # A tool's name, its tools file's "tool", to the most seconds one
    # call to its MCP server may take. Other tools get the plugin's 120.
    tool_call_seconds: Mapping[str, PositiveInt] = {}

    @field_validator("model_env")
    @classmethod
    def refuse_two_model_sources(
        cls, variable: str, info: ValidationInfo
    ) -> str:
        """Refuses ``model_env`` when ``model`` is set too.

        With both set, the admin could not tell which name start uses.

        Args:
            variable: The variable name from ``model_env``.
            info: The fields already checked, ``model`` among them.

        Returns:
            The variable name, when ``model`` is not set.

        Raises:
            ValueError: When ``model`` is set too.
        """
        if info.data.get("model") is not None:
            raise ValueError("set model or model_env, not both")
        return variable

    @field_validator("delete_files_from")
    @classmethod
    def refuse_deleting_tool_without_folder(
        cls, tools: frozenset[str], info: ValidationInfo
    ) -> frozenset[str]:
        """Refuses a name with no entry in ``tool_output_dirs``.

        A misspelt name would otherwise leave the real tool's files in its
        folder while the admin believes the gateway deletes them.

        Args:
            tools: The tool names from ``delete_files_from``.
            info: The fields already checked, ``tool_output_dirs`` among
                them unless it failed its own check.

        Returns:
            The names, when each one has an output folder.

        Raises:
            ValueError: When a name has no output folder.
        """
        folders = info.data.get("tool_output_dirs", {})
        missing = sorted(tools - folders.keys())
        if missing:
            raise ValueError(
                f"{', '.join(missing)} has no output folder in"
                " tool_output_dirs"
            )
        return tools


class Person(_StrictModel):
    """One name from people.toml, with its role and chat app IDs.

    find_person in app/people.py returns one, and the hooks read its name.
    """

    name: _TomlName
    role: Literal["admin", "user"]
    ids: Annotated[tuple[str, ...], BeforeValidator(_as_tuple)]


class People(_StrictModel):
    """The people file: each ``<platform>:<id>`` maps to one person.

    A class, not a dict of persons, so a function that takes People says
    it wants the file load_people checked, not any mapping of IDs.
    """

    by_platform_id: Mapping[str, Person]
    # A ``REGISTERED`` file's place IDs, which replace install.toml's
    # channels. None for a ``TYPED_IDS`` file.
    places: tuple[str, ...] | None = None


class _PeopleToml(_StrictModel):
    """people.toml as TOML gives it, before the IDs are mapped.

    load_people reads it, then maps each ID to its person.
    """

    format: Literal[1]
    people: list[Person]


def load_app_config(path: Path) -> AppConfig:
    """Reads app.toml, refusing an unknown field, a bad name or tool entry.

    A tool entry sets path, or both server_url_env and server_token_env.

    Args:
        path: The app.toml file to read.

    Returns:
        The app's settings from app.toml.
    """
    return _read_toml(path, AppConfig)


def load_install_config(path: Path) -> InstallConfig:
    """Reads install.toml, refusing an unknown field or a bad variable name.

    ``token_env``, ``channels_env``, ``model_env``, ``model_url_env``,
    ``model_key_env`` and ``answer_without_mention_env`` must be variable
    names, such as ``NOTES_BOT_TOKEN``, so a pasted secret is refused
    without being printed. ``model`` and ``model_env`` may not both be
    set. A relative people, data_dir or output folder path is taken from
    install.toml's folder, and ``~`` is expanded.

    Args:
        path: The install.toml file to read.

    Returns:
        The parsed install.toml, with its paths made absolute.
    """
    config = _read_toml(path, InstallConfig)
    output_dirs = {
        name: _resolve_path(path, folder)
        for name, folder in config.tool_output_dirs.items()
    }
    return config.model_copy(
        update={
            "people": _resolve_path(path, config.people),
            "data_dir": _resolve_path(path, config.data_dir),
            "tool_output_dirs": output_dirs,
        }
    )


def load_image_install(environ: Mapping[str, str]) -> InstallConfig:
    """Reads the install.toml of the app an image runs.

    NEUROKIT_APP names the app folder. NEUROKIT_INSTALL names the
    install file; when it is unset, the app's default one under
    ``~/.config/neurokit-apps/<app name>/`` is read.

    Args:
        environ: The variables, such as os.environ.

    Returns:
        The parsed install.toml, with its paths made absolute.

    Raises:
        ConfigError: When NEUROKIT_APP is unset or a file does not load.
    """
    app_dir = environ.get("NEUROKIT_APP")
    if not app_dir:
        raise ConfigError(
            "NEUROKIT_APP is unset; this command runs in an app's image, "
            "which sets it"
        )
    app = load_app_config(Path(app_dir) / "app.toml")
    install = environ.get("NEUROKIT_INSTALL") or Path(
        "~/.config/neurokit-apps", app.name, "install.toml"
    )
    return load_install_config(Path(install).expanduser())


def resolve_default_install(name: str) -> Path:
    """Returns the install.toml that init and start use by default.

    Each app has its own folder under ~/.config/neurokit-apps.

    Args:
        name: The app name.

    Returns:
        The path with ``~`` expanded.
    """
    return Path("~/.config/neurokit-apps", name, "install.toml").expanduser()


def read_model(
    install: InstallConfig, environ: Mapping[str, str]
) -> str | None:
    """Returns the model's name from ``model`` or from ``model_env``.

    The variable that ``model_env`` names holds the name, with spaces
    around it ignored.

    Args:
        install: The parsed install.toml.
        environ: The variables, such as os.environ.

    Returns:
        The name, or None when neither field is set, or when the variable
        is unset, empty or only spaces.
    """
    if install.model_env is None:
        return install.model
    return environ.get(install.model_env, "").strip() or None


def read_answer_without_mention(
    gateway: GatewayInstall, environ: Mapping[str, str]
) -> bool:
    """Tells whether the bot answers messages that do not mention it.

    The variable that ``answer_without_mention_env`` names holds true or
    false, in any letter case, with spaces around it ignored. A missing
    field, or an unset or empty variable, keeps the mention rule. The
    error names the variable but not its value, which a mistyped name
    could point at a secret.

    Args:
        gateway: The [gateway] table of install.toml.
        environ: The variables, such as os.environ.

    Returns:
        True when the variable holds true, otherwise False.

    Raises:
        ConfigError: When the variable holds anything but true or false.
    """
    variable = gateway.answer_without_mention_env
    if variable is None:
        return False
    word = environ.get(variable, "").strip().lower()
    if word in ("", "false"):
        return False
    if word == "true":
        return True
    raise ConfigError(f"{variable} must be true or false")


def load_people(path: Path) -> People:
    """Reads the host's people.toml, refusing a name or ID listed twice.

    It also refuses an ID not in ``<platform>:<id>`` form; the ``Person``
    model refuses a bad name, such as ``2nd-friend``, as the file loads.
    A ``REGISTERED`` file, which ``neurokit auth`` writes, also gives the
    registered places.

    Args:
        path: The people.toml file to read.

    Returns:
        The people, mapped by each ``<platform>:<id>``.

    Raises:
        ConfigError: When a name or an ID is listed twice, an ID is not in
            ``<platform>:<id>`` form, or a ``REGISTERED`` file does not load.
    """
    if read_people_format(path) not in (None, PeopleFileFormat.TYPED_IDS):
        return _load_registered_people(path)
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


def read_people_format(path: Path) -> object:
    """Returns a people file's format value, without checking the file.

    Args:
        path: The people.toml file to read.

    Returns:
        The ``format`` value, 1 when the file has none, or None when the
        file cannot be read as TOML.
    """
    try:
        with path.open("rb") as file:
            return tomllib.load(file).get(
                "format", PeopleFileFormat.TYPED_IDS.value
            )
    # TOMLDecodeError and UnicodeDecodeError are both ValueErrors.
    except (OSError, ValueError):
        return None


def _load_registered_people(path: Path) -> People:
    """Reads a ``REGISTERED`` file, keying each person by ``<chat app>:<id>``.

    These are a ``TYPED_IDS`` file's keys too, so hooks and find_person read
    both formats alike.

    Args:
        path: The people.toml file to read.

    Returns:
        The people and the registered place IDs.

    Raises:
        ConfigError: When the file does not load as ``REGISTERED``, lists
            no places, or holds a name a ``TYPED_IDS`` file could not have.
    """
    try:
        people_file = load_people_file(path)
    except PeopleFileError as error:
        raise ConfigError(str(error)) from error
    # With no places, the profile would set no channel limit at all.
    if not people_file.places:
        raise ConfigError(
            f"{path}: places: none registered; run neurokit auth place"
        )
    chat_app = people_file.bot.chat_app
    people: list[Person] = []
    for index, entry in enumerate(people_file.people):
        try:
            person = Person(
                name=entry.name,
                role=entry.role,
                ids=(f"{chat_app}:{entry.id}",),
            )
        except ValidationError as error:
            problem = error.errors()[0]["msg"].removeprefix("Value error, ")
            raise ConfigError(f"{path}: people.{index}: {problem}") from error
        people.append(person)
    return People(
        by_platform_id={person.ids[0]: person for person in people},
        places=tuple(place.id for place in people_file.places),
    )


def _read_toml[M: _StrictModel](path: Path, model: type[M]) -> M:
    """Parses one TOML file with its strict model, or raises ConfigError.

    The three loaders call it, so each file gets the same format check and
    error text.

    Args:
        path: The TOML file to read.
        model: The strict model class that validates the parsed data.

    Returns:
        An instance of model built from the file.

    Raises:
        ConfigError: When the file cannot be read, is not UTF-8 text or
            valid TOML, has an unsupported format, or fails validation.
    """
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
    """Expands ``~`` and takes a relative path from install.toml's folder.

    load_install_config calls it for each path in install.toml, so each
    is absolute before a caller sees it.

    Args:
        install_path: The install.toml file that relative paths come from.
        raw: The path as install.toml gives it.

    Returns:
        The expanded path, as an absolute path.

    Raises:
        ConfigError: When the home folder cannot be found for ``~``.
    """
    try:
        path = raw.expanduser()
    except RuntimeError as error:
        raise ConfigError(
            f"{install_path}: {raw}: cannot find the home folder"
        ) from error
    if path.is_absolute():
        return path
    return install_path.absolute().parent / path
