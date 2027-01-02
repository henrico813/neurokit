"""Writes the Hermes profile that ``neurokit gateway start`` runs.

The profile is the gateway's HERMES_HOME: config.yaml, .env with the
secrets, and the NeuroKit plugin.
"""

import json
import os
import re
import shutil
from importlib.resources import files
from pathlib import Path

from neurokit.app.config import (
    AppConfig,
    ChatAppInstall,
    ConfigError,
    GatewayInstall,
    InstallConfig,
    People,
    read_answer_without_mention,
    read_model,
)
from neurokit.gateway.profile import CHAT_APP_BLOCKS, CHAT_APPS, PLUGIN_NAME

_PLUGIN_FILES = ("__init__.py", "plugin.yaml")
# Hermes writes these boolean keys when a user chooses "always" on a
# built-in prompt, so write_profile preserves them across restarts.
_SAVED_APPROVAL_KEYS = ("destructive_slash_confirm", "mcp_reload_confirm")
# One saved key as Hermes leaves it in the JSON file, quoted or bare, with
# spaces or a line break before the value.
_SAVED_APPROVAL = re.compile(
    rf'(?<![\w-])"?({"|".join(_SAVED_APPROVAL_KEYS)})"?\s*:\s*(true|false)\b'
)


def write_profile(
    profile_dir: Path,
    *,
    app_dir: Path,
    install_path: Path,
    app: AppConfig,
    install: InstallConfig,
    people: People,
) -> None:
    """Replaces the profile's config.yaml, .env, plugin and skills folder.

    Secrets come from os.environ, by the names install.toml gives; .env is
    mode 0600 before any is written. Any saved Hermes prompt answers in an
    existing config.yaml are preserved across restarts. The skills folder
    is emptied, so the model reads only the app's skills.

    Args:
        profile_dir: The Hermes profile folder to replace.
        app_dir: The app folder. Its absolute path goes into settings.json.
        install_path: The install.toml file. Its absolute path goes into
            settings.json.
        app: The parsed app.toml.
        install: The parsed install.toml.
        people: The parsed people file.

    Raises:
        ConfigError: When profile_dir has files but no settings.json, so
            neurokit did not write it.
    """
    plugin_dir = profile_dir / "plugins" / PLUGIN_NAME
    # Never overwrite a folder another program owns, such as a Hermes home.
    if (
        profile_dir.is_dir()
        and any(profile_dir.iterdir())
        and not (plugin_dir / "settings.json").is_file()
    ):
        raise ConfigError(
            f"{profile_dir} is not a profile neurokit wrote; "
            "pick another data_dir"
        )
    _check_people_ids(install, people)
    # Build everything first, so a refusal leaves the folder as it was.
    config = _build_config(app, install, people)
    config["approvals"].update(
        _read_saved_approvals(profile_dir / "config.yaml")
    )
    env_lines = _build_env(install, people)
    plugin_dir.mkdir(parents=True, exist_ok=True)
    # The mark goes first, so a failed write leaves a folder start owns.
    settings = {
        "app_dir": str(app_dir.absolute()),
        "install": str(install_path.absolute()),
    }
    (plugin_dir / "settings.json").write_text(
        json.dumps(settings, indent=2) + "\n"
    )
    # JSON is YAML too, so neurokit needs no YAML library.
    (profile_dir / "config.yaml").write_text(
        json.dumps(config, indent=2) + "\n"
    )
    _write_env(profile_dir / ".env", env_lines)
    source = files("neurokit.gateway.plugin_files")
    for name in _PLUGIN_FILES:
        (plugin_dir / name).write_bytes(source.joinpath(name).read_bytes())
    skills_dir = profile_dir / "skills"
    if skills_dir.exists():
        shutil.rmtree(skills_dir)
    skills_dir.mkdir()
    # Without it, the gateway copies Hermes's own skills into skills/.
    (profile_dir / ".no-bundled-skills").touch()


def _build_config(
    app: AppConfig, install: InstallConfig, people: People
) -> dict:
    """Returns config.yaml's settings, with one block per chat app.

    write_profile builds it before it writes any file, so a refusal leaves
    the folder unchanged.

    Args:
        app: The parsed app.toml.
        install: The parsed install.toml.
        people: The parsed people file, which gives the admin and user IDs.

    Returns:
        The settings as a dict, ready to write as JSON.
    """
    # Hermes may add kanban to a chat app's toolsets by itself.
    disabled = ["memory", "session_search", "kanban"]
    config: dict = {
        "model": _build_model(install),
        "plugins": {"enabled": [PLUGIN_NAME]},
        # Offer the app's tools by name, not behind Hermes's tool search.
        "tools": {"tool_search": {"enabled": "off"}},
        "platform_toolsets": {},
        "agent": {"disabled_toolsets": disabled},
        "memory": {"memory_enabled": False, "user_profile_enabled": False},
        # Hermes would offer to build a user profile on the first message.
        "onboarding": {"profile_build": "off"},
        # A local model server may answer one request at a time, so a title
        # request delays the reply. Skill review edits skills the plugin blocks.
        "auxiliary": {
            "title_generation": {"enabled": False},
            "background_review": {"enabled": False},
        },
        "display": {"busy_input_mode": "queue"},
        "approvals": {
            "mode": "manual",
            # /new asks for no confirmation unless the person saved
            # another answer, which write_profile keeps.
            "destructive_slash_confirm": False,
        },
        # Hermes sends files only from the tools' output folders, resolved
        # as in the plugin's MEDIA lines. The plugin removes any file link
        # the model writes itself.
        "gateway": {
            "strict": True,
            "trust_recent_files": False,
            "media_delivery_allow_dirs": sorted(
                str(folder.resolve())
                for folder in install.tool_output_dirs.values()
            ),
        },
        "group_sessions_per_user": True,
        "thread_sessions_per_user": True,
        # A stranger's DM gets no answer, not a pairing code.
        "unauthorized_dm_behavior": "ignore",
        "session_reset": _build_session_reset(install.gateway),
    }
    answer_without_mention = read_answer_without_mention(
        install.gateway, os.environ
    )
    for name, chat_app in sorted(install.gateway.chat_apps.items()):
        config["platform_toolsets"][name] = ["skills", f"neurokit-{app.name}"]
        disabled.extend(CHAT_APPS[name].own_toolsets)
        admins = _list_bare_ids(people, name, admins_only=True)
        for key in CHAT_APPS[name].admin_keys:
            _set_key(config, key, admins)
        block = dict(CHAT_APP_BLOCKS[name].config)
        if answer_without_mention:
            block["require_mention"] = False
        channels = _list_channels(name, chat_app, people)
        if channels:
            block[CHAT_APP_BLOCKS[name].places_key] = channels
        config[name] = block
        for key, value in CHAT_APP_BLOCKS[name].extra_keys.items():
            _set_key(config, key, value)
    return config


def _build_session_reset(gateway: GatewayInstall) -> dict:
    """Returns the session_reset block, which says when a chat's history ends.

    Hermes resets no chat without this block. Its reset notice tells chat
    users to edit config.yaml, so notify is off. Hermes reads at_hour in
    the gateway's local time.

    Args:
        gateway: The [gateway] table of install.toml.

    Returns:
        Mode "none" when resets are off. Otherwise mode "both", which
        resets a chat on its first message after the idle minutes or after
        each 4 AM, whichever comes first.
    """
    if not gateway.reset_sessions:
        return {"mode": "none"}
    return {
        "mode": "both",
        "idle_minutes": gateway.session_idle_minutes,
        "at_hour": 4,
        "notify": False,
    }


def _list_channels(
    name: str, chat_app: ChatAppInstall, people: People
) -> list[str]:
    """Returns the sorted channel IDs where the bot answers.

    A ``REGISTERED`` people file's places replace channels and
    channels_env. _check_app has refused an unset channels_env before
    start gets here. No message repeats the variable's value, which a
    mistyped name could point at a secret.

    Args:
        name: The chat app's name, such as ``discord``.
        chat_app: The chat app's install.toml table.
        people: The parsed people file.

    Returns:
        Every channel ID, sorted, or an empty list for none.

    Raises:
        ConfigError: When an item of the variable is not a valid ID on
            that chat app, such as "*" or an empty item.
    """
    if people.places is not None:
        return sorted(people.places)
    channels = set(chat_app.channels)
    if chat_app.channels_env is not None:
        items = os.environ[chat_app.channels_env].split(",")
        for number, item in enumerate(items, start=1):
            channel = item.strip()
            if not re.fullmatch(CHAT_APP_BLOCKS[name].id_pattern, channel):
                raise ConfigError(
                    f"{chat_app.channels_env}: item {number} is not a "
                    f"valid {name} channel ID"
                )
            channels.add(channel)
    return sorted(channels)


def _build_model(install: InstallConfig) -> dict:
    """Returns the model table: a custom endpoint, or a built-in provider.

    Hermes expands ``${NAME}`` in config.yaml from .env, so the URL and
    the key stay out of config.yaml. The model's name goes in as text,
    read from ``model`` or from the variable ``model_env`` names.

    Args:
        install: The parsed install.toml.

    Returns:
        The model table. Its provider is "custom" when install.toml names
        a model URL variable, and "auto" otherwise.
    """
    name = read_model(install, os.environ)
    if install.model_url_env is None:
        return {"default": name, "provider": "auto"}
    model = {
        "default": name,
        "provider": "custom",
        "base_url": f"${{{install.model_url_env}}}",
    }
    if install.gateway.model_key_env is not None:
        model["api_key"] = f"${{{install.gateway.model_key_env}}}"
    return model


def _build_env(install: InstallConfig, people: People) -> list[str]:
    """Returns .env's lines: tokens, allow lists, settings, model URL and key.

    A chat app with channels also gets its first channel ID, in text
    order, as Hermes's home channel, whether it comes from channels,
    channels_env or a ``REGISTERED`` file's places. write_profile calls it
    before any file is written, so a refused secret or channel stops the write.

    Args:
        install: The parsed install.toml.
        people: The parsed people file.

    Returns:
        The lines, each as NAME=value with no newline.

    Raises:
        ConfigError: When the home channel ID or a chat app setting holds a
            line break.
    """
    lines = []
    for name, chat_app in sorted(install.gateway.chat_apps.items()):
        token = _read_secret(chat_app.token_env)
        lines.append(f"{CHAT_APP_BLOCKS[name].token_env}={token}")
        allowed = _list_bare_ids(people, name, admins_only=False)
        lines.append(f"{CHAT_APPS[name].allow_list_env}={','.join(allowed)}")
        channels = _list_channels(name, chat_app, people)
        if channels:
            home = channels[0]
            if "\n" in home or "\r" in home:
                raise ConfigError(f"{name}: a channel holds a line break")
            lines.append(f"{CHAT_APPS[name].home_channel_env}={home}")
        block = CHAT_APP_BLOCKS[name]
        # _check_app has refused a table that leaves out a setting.
        for key, variable in block.settings_env.items():
            value = getattr(chat_app, key)
            if "\n" in value or "\r" in value:
                raise ConfigError(f"{name}: {key} holds a line break")
            lines.append(f"{variable}={value}")
        for variable, value in block.fixed_env.items():
            lines.append(f"{variable}={value}")
    for variable in (install.model_url_env, install.gateway.model_key_env):
        if variable is not None:
            lines.append(f"{variable}={_read_secret(variable)}")
    return lines


def _read_secret(name: str) -> str:
    """Returns os.environ[name], refusing a value with a line break.

    The .env writer puts one variable on each line, so a line break in a
    value would add a line of its own.

    Args:
        name: The environment variable to read.

    Returns:
        The variable's value.

    Raises:
        ConfigError: When the value holds a line break.
    """
    value = os.environ[name]
    # A line break would start a line of its own, such as one that
    # opens the bot to everyone.
    if "\n" in value or "\r" in value:
        raise ConfigError(f"{name}: the value holds a line break")
    return value


def _check_people_ids(install: InstallConfig, people: People) -> None:
    """Raises ConfigError for an ID its chat app cannot have, such as "*".

    Hermes reads "*" in an allow list as everyone, and a comma in an ID
    adds an ID nobody listed.

    Args:
        install: The parsed install.toml.
        people: The parsed people file.

    Raises:
        ConfigError: When an ID of a configured chat app is not valid for
            that app.
    """
    for platform_id, person in sorted(people.by_platform_id.items()):
        platform, _, bare_id = platform_id.partition(":")
        if platform not in install.gateway.chat_apps:
            continue
        if not re.fullmatch(CHAT_APP_BLOCKS[platform].id_pattern, bare_id):
            raise ConfigError(
                f"{install.people}: {person.name}: {platform_id} is "
                f"not a valid {platform} user ID"
            )


def _write_env(path: Path, lines: list[str]) -> None:
    """Writes .env so that only its owner can read it.

    The file is created with mode 0600 before any secret is written to it.

    Args:
        path: The .env file to write.
        lines: The lines to write, without their newlines.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    # O_CREAT leaves an old file's mode as it was.
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as file:
        file.write("".join(f"{line}\n" for line in lines))


def _list_bare_ids(
    people: People, platform: str, *, admins_only: bool
) -> list[str]:
    """Returns the sorted IDs on platform, such as "111" for discord:111.

    _build_config uses it for the admin list and _build_env for the allow
    list.

    Args:
        people: The parsed people file.
        platform: The chat app's name, such as "discord".
        admins_only: True to list only admins, False to list everyone.

    Returns:
        The sorted IDs, without their platform prefix.
    """
    return sorted(
        platform_id.partition(":")[2]
        for platform_id, person in people.by_platform_id.items()
        if platform_id.partition(":")[0] == platform
        and (person.role == "admin" or not admins_only)
    )


def _set_key(config: dict, dotted: str, value: object) -> None:
    """Sets ``config["a"]["b"]["c"]`` for "a.b.c", making each table.

    The keys come from the chat app definitions in gateway/profile.py, not
    from the config files.

    Args:
        config: The settings dict to change in place.
        dotted: The dotted key, such as "a.b.c".
        value: The value to store under the last part of the key.
    """
    *parents, last = dotted.split(".")
    table = config
    for part in parents:
        table = table.setdefault(part, {})
    table[last] = value


def _read_saved_approvals(config_path: Path) -> dict[str, bool]:
    """Returns the saved answers to Hermes's prompts from an existing config.

    Hermes saves an "always" answer by editing neurokit's JSON file in
    place. It keeps the braces, adds the key without quotes and may wrap
    long strings, so the file is often neither JSON nor block YAML. So
    only the two keys are read, from the whole text, and a later match
    wins. Returns an empty dict when the file is missing or unreadable.

    Args:
        config_path: The profile's existing config.yaml path.

    Returns:
        A mapping of preserved keys from ``_SAVED_APPROVAL_KEYS`` to their
        saved boolean values.
    """
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError:
        return {}
    return {
        match[1]: match[2] == "true"
        for match in _SAVED_APPROVAL.finditer(text)
    }
