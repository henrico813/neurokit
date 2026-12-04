"""Finds the person behind one chat message.

``find_person`` reads people.toml on every call, so a removed person loses
the app's tools from the next message. Adding a person needs a new start.
"""

from pathlib import Path

from neurokit.app.config import Person, load_people


def find_person(
    people_path: Path, platform: str, chat_id: str
) -> Person | None:
    """Returns the person with the ID ``<platform>:<chat_id>``, or None.

    Raises ConfigError when people.toml does not load.
    """
    people = load_people(people_path)
    return people.by_platform_id.get(f"{platform}:{chat_id}")
