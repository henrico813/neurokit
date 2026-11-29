"""The chat app table and the Hermes commit that app provider mode needs.

Supporting another chat app Hermes knows takes one CHAT_APPS entry, one
install.toml table and the chat app's Hermes extra in pyproject.toml.
"""

import importlib.metadata
import json
import sys
from dataclasses import dataclass

# The Hermes commit the hermes extra installs. neurokit was tested only at
# this commit, so neurokit app-provider check refuses any other.
HERMES_COMMIT = "fd3f6aada1ca2ab5d7dfd919400d183104cd4b31"
# The pinned Hermes installs its own dependencies only on this Python or
# later, so on an older one it installs but cannot import them.
HERMES_PYTHON = (3, 14)


@dataclass(frozen=True)
class ChatApp:
    """One chat app's Hermes settings, keyed in CHAT_APPS by platform name.

    ``admin_keys`` are the Hermes config.yaml key paths that list admin
    IDs. ``own_toolsets`` are the chat app's own Hermes toolsets, which the
    profile turns off so the model sees only the app's tools.
    """

    name: str
    allow_list_env: str
    admin_keys: tuple[str, ...]
    own_toolsets: tuple[str, ...]
    max_file_bytes: int


# Keyed by Hermes's platform name. Discord's file limit is a placeholder
# that no test has checked.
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


def find_pin_problem() -> str | None:
    """Returns a refusal when the installed Hermes is not HERMES_COMMIT.

    It reads the commit from the direct_url.json that pip writes for a
    git install, and returns None when that commit is the pinned one.
    """

    try:
        hermes = importlib.metadata.distribution("hermes-agent")
    except importlib.metadata.PackageNotFoundError:
        return (
            "Hermes is not installed; install neurokit-broker[hermes], "
            f"which pins commit {HERMES_COMMIT}"
        )
    commit = _read_git_commit(hermes)
    if commit == HERMES_COMMIT:
        return None
    return (
        f"the installed Hermes is commit {commit or 'unknown'}, not the "
        f"pinned {HERMES_COMMIT}; install neurokit-broker[hermes]"
    )


def find_python_problem() -> str | None:
    """Returns a refusal when this Python is older than HERMES_PYTHON."""

    running = sys.version_info[:2]
    if running >= HERMES_PYTHON:
        return None
    need = ".".join(str(part) for part in HERMES_PYTHON)
    return (
        f"neurokit runs on Python {running[0]}.{running[1]}, but the pinned "
        f"Hermes needs Python {need}; install neurokit-broker[hermes] on "
        f"Python {need}"
    )


def _read_git_commit(dist: importlib.metadata.Distribution) -> str | None:
    """Returns the git commit pip recorded for dist, or None for no record."""

    text = dist.read_text("direct_url.json")
    if text is None:
        return None
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        return None
    vcs_info = record.get("vcs_info") if isinstance(record, dict) else None
    return vcs_info.get("commit_id") if isinstance(vcs_info, dict) else None
