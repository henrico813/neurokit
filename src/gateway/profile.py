"""The chat app tables that app provider mode needs, and the plugin's name.

PLUGIN_NAME is the name the profile enables and plugin.yaml declares.
Supporting another chat app Hermes knows takes one CHAT_APPS entry, one
CHAT_APP_BLOCKS entry and one install.toml table.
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
    """

    name: str
    allow_list_env: str
    home_channel_env: str
    admin_keys: tuple[str, ...]
    own_toolsets: tuple[str, ...]
    max_file_bytes: int


# Keyed by Hermes's platform name. max_file_bytes (20 MiB for discord) is a
# chosen limit, not one read from Discord.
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
    ),
}


@dataclass(frozen=True)
class ChatAppBlock:
    """One chat app's config.yaml table, token variable, ID rule and extras.

    ``token_env`` is the variable Hermes reads the token from, such as
    DISCORD_BOT_TOKEN, not install.toml's token_env. ``id_pattern`` is
    the regular expression each ID on it must match, whether from
    people.toml or install.toml's channels_env.
    ``extra_keys`` maps config.yaml key paths to values for settings
    only this chat app's adapter reads.
    """

    token_env: str
    config: dict
    id_pattern: str
    extra_keys: dict[str, object] = field(default_factory=dict)


# Each CHAT_APPS entry needs one entry here too. Keyed by Hermes's
# platform name, which is also the config.yaml table's name.
CHAT_APP_BLOCKS = {
    "discord": ChatAppBlock(
        token_env="DISCORD_BOT_TOKEN",
        # Answers DMs, and elsewhere only messages that mention it.
        config={
            "require_mention": True,
            "thread_require_mention": True,
            "auto_thread": False,
        },
        # A Discord user ID is a number, such as 111.
        id_pattern="[0-9]+",
        # The bot reads no channel message that does not mention it.
        extra_keys={"platforms.discord.extra.history_backfill": False},
    ),
}
