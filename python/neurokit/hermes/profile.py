"""The chat app table that app provider mode needs.

Supporting another chat app Hermes knows takes one CHAT_APPS entry and one
install.toml table.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ChatApp:
    """One chat app's Hermes settings, keyed in CHAT_APPS by platform name.

    ``admin_keys`` are the Hermes config.yaml key paths that list admin
    IDs. ``own_toolsets`` are the chat app's own Hermes toolsets. This
    version reads none of these fields yet; a later version will use them
    to write Hermes's profile.
    """

    name: str
    allow_list_env: str
    admin_keys: tuple[str, ...]
    own_toolsets: tuple[str, ...]
    max_file_bytes: int


# Keyed by Hermes's platform name. max_file_bytes (20 MiB for discord) is a
# chosen limit, not one read from Discord.
CHAT_APPS = {
    "discord": ChatApp(
        name="discord",
        allow_list_env="DISCORD_ALLOWED_USERS",
        admin_keys=(
            "platforms.discord.extra.allow_admin_from",
            "platforms.discord.extra.group_allow_admin_from",
        ),
        own_toolsets=("discord", "discord_admin"),
        max_file_bytes=20 * 1024 * 1024,
    ),
}
