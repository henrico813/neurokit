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

    The file is read on each call, so a removal takes effect at the next
    message. An added person also needs a new start, which rewrites
    Hermes's allow list. A ConfigError from a file that does not load
    reaches the caller unchanged.

    Args:
        people_path: The people.toml file to read.
        platform: The chat platform, such as ``discord``.
        chat_id: The sender's ID on that platform.

    Returns:
        The matching person, or None when no person has that ID.
    """
    people = load_people(people_path)
    return people.by_platform_id.get(f"{platform}:{chat_id}")
