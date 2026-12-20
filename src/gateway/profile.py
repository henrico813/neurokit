"""The chat app tables that app provider mode needs, and the plugin's name.

PLUGIN_NAME is the name the profile enables and plugin.yaml declares.
Supporting another chat app Hermes knows takes one CHAT_APPS entry, one
CHAT_APP_BLOCKS entry and one install.toml table. ``neurokit auth`` and
``neurokit invite`` also need an adapter for it in ``neurokit.access``
and a case in make_chat_app_adapter.
``neurokit init`` needs a flag for each setting the table adds, as
Matrix's ``--homeserver`` and ``--bot-id`` in ``neurokit.init``. The
usage texts in ``neurokit.cli.commands`` name each chat app.
"""

from dataclasses import dataclass, field
from pathlib import Path

# The plugin's name, which plugin.yaml's name line repeats as data.
PLUGIN_NAME = "neurokit_gateway"
# Hermes writes its log here, under install.toml's data_dir, rather than
# to the container's output.
GATEWAY_LOG = Path("hermes", "logs", "gateway.log")


@dataclass(frozen=True)
class ChatApp:
    """One chat app's Hermes settings, keyed in CHAT_APPS by platform name.

    ``admin_keys`` are the Hermes config.yaml key paths that list admin
    IDs. ``own_toolsets`` are the chat app's own Hermes toolsets, which the
    profile turns off so the model sees only the app's tools.
    ``home_channel_env`` names the variable that sets Hermes's home
    channel; without one, Hermes asks for it at each new chat.
    ``connected_pattern`` is a regular expression for the gateway.log line
    Hermes writes once the bot is signed in. Its group, when it has one,
    is the bot's name; without one, ``neurokit status`` shows the bot ID.
    """

    name: str
    allow_list_env: str
    home_channel_env: str
    admin_keys: tuple[str, ...]
    own_toolsets: tuple[str, ...]
    max_file_bytes: int
    connected_pattern: str


# Keyed by Hermes's platform name. max_file_bytes is a chosen limit, 20 MiB
# for discord and 50 MiB for matrix, the default upload limit of Synapse.
CHAT_APPS = {
    "discord": ChatApp(
        name="discord",
        allow_list_env="DISCORD_ALLOWED_USERS",
        home_channel_env="DISCORD_HOME_CHANNEL",
        admin_keys=(
            "platforms.discord.extra.allow_admin_from",
            "platforms.discord.extra.group_allow_admin_from",
        ),
        own_toolsets=("discord", "discord_admin"),
        max_file_bytes=20 * 1024 * 1024,
        connected_pattern="Connected as (.+)",
    ),
    "matrix": ChatApp(
        name="matrix",
        allow_list_env="MATRIX_ALLOWED_USERS",
        home_channel_env="MATRIX_HOME_ROOM",
        admin_keys=(
            "platforms.matrix.extra.allow_admin_from",
            "platforms.matrix.extra.group_allow_admin_from",
        ),
        # Hermes has no Matrix toolset.
        own_toolsets=(),
        max_file_bytes=50 * 1024 * 1024,
        # The Matrix adapter logs no account name. Hermes logs this line
        # on the first connect, or on a retry after a failed one.
        connected_pattern="✓ matrix (?:re)?connected",
    ),
}


@dataclass(frozen=True)
class ChatAppBlock:
    """One chat app's config.yaml table, token variable, ID rule and extras.

    ``token_env`` is the variable Hermes reads the token from, such as
    DISCORD_BOT_TOKEN, not install.toml's token_env. ``id_pattern`` is
    the regular expression each ID on it must match, whether from
    people.toml or install.toml's channels_env.
    ``places_key`` is the table's key for the channels or rooms where the
    bot answers. ``extra_keys`` maps config.yaml key paths to values for
    settings only this chat app's adapter reads.
    ``settings_env`` maps a key of install.toml's chat app table, such as
    homeserver, to the variable .env sets from it. ``fixed_env`` holds
    variables .env always sets for this chat app.
    """

    token_env: str
    config: dict
    id_pattern: str
    places_key: str
    extra_keys: dict[str, object] = field(default_factory=dict)
    settings_env: dict[str, str] = field(default_factory=dict)
    fixed_env: dict[str, str] = field(default_factory=dict)


# Each CHAT_APPS entry needs one entry here too. Keyed by Hermes's
# platform name, which is also the config.yaml table's name.
CHAT_APP_BLOCKS = {
    "discord": ChatAppBlock(
        token_env="DISCORD_BOT_TOKEN",
        # Answers DMs, and elsewhere only messages that mention it, unless
        # install.toml's answer_without_mention_env variable is true.
        config={
            "require_mention": True,
            "thread_require_mention": True,
            "auto_thread": False,
        },
        # A Discord user ID is a number, such as 111.
        id_pattern="[0-9]+",
        places_key="allowed_channels",
        # Keeps other people's earlier channel messages out of each
        # person's session.
        extra_keys={"platforms.discord.extra.history_backfill": False},
    ),
    "matrix": ChatAppBlock(
        token_env="MATRIX_ACCESS_TOKEN",
        # Answers DMs, and elsewhere only messages that mention it. A true
        # answer_without_mention_env variable lifts this outside threads.
        config={"require_mention": True, "auto_thread": False},
        # A person, such as `@sam:example.org`, or a room, such as
        # `!abc:example.org`. No "*", comma or space, which widen a list.
        id_pattern=r"[@!][^\s,*]+",
        places_key="allowed_rooms",
        # Hermes reads this one only from the platform's extra table.
        extra_keys={"platforms.matrix.extra.thread_require_mention": True},
        # Hermes's gateway reads the homeserver and account only from .env.
        settings_env={
            "homeserver": "MATRIX_HOMESERVER",
            "bot_id": "MATRIX_USER_ID",
        },
        # The gateway refuses to connect without encryption.
        fixed_env={"MATRIX_E2EE_MODE": "required"},
    ),
}
