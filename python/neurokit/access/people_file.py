"""The registered people file, which ties one bot to its places and people.

``load_people_file`` reads it and ``write_people_file`` replaces it
whole. This module imports nothing from ``neurokit.app``.
"""

import json
import os
import tempfile
import tomllib
from datetime import UTC, datetime
from enum import IntEnum
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator


class PeopleFileFormat(IntEnum):
    """The number on a people file's ``format`` line.

    A file with no ``format`` line is ``TYPED_IDS``.
    """

    # The older file, a list of people and their chat app IDs with no bot
    # or places, so it may hold another bot's people.
    TYPED_IDS = 1
    # This module's file, with one bot, its places, and each person who
    # posted a code from their own account.
    REGISTERED = 2


class PeopleFileError(ValueError):
    """A people file that does not load; the message starts with its path."""


class TypedIdsFileError(PeopleFileError):
    """A people file in the ``TYPED_IDS`` format, which names no bot."""


class _PeopleModel(BaseModel):
    """Refuses an unknown key and a wrong TOML type; the model is frozen."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class BotEntry(_PeopleModel):
    """The one chat app bot to which this people file belongs."""

    chat_app: str
    id: str
    name: str


class PlaceEntry(_PeopleModel):
    """A registered place with the parent seen at registration."""

    id: str
    name: str
    parent_id: str | None = None
    parent_name: str | None = None
    registered: datetime


class PersonEntry(_PeopleModel):
    """A person allowed on the bot, and where their proof was posted.

    ``place`` may name a place that a later ``auth place`` removed.
    """

    name: str
    role: Literal["admin", "user"]
    id: str
    shown_name: str
    registered: datetime
    place: str


class PeopleFile(_PeopleModel):
    """A ``REGISTERED`` people file; a name or ID listed twice is refused.

    The first ``auth place`` writes a file with no people yet.
    """

    format: Literal[PeopleFileFormat.REGISTERED]
    bot: BotEntry
    places: list[PlaceEntry] = []
    people: list[PersonEntry] = []

    @model_validator(mode="after")
    def _refuse_repeated_people(self) -> Self:
        """Refuses a person name or account ID listed twice.

        Returns:
            The checked file.

        Raises:
            ValueError: When a name or an ID is listed twice.
        """
        for field in ("name", "id"):
            values = [getattr(person, field) for person in self.people]
            if len(values) != len(set(values)):
                raise ValueError(f"a person {field} is listed twice")
        return self


def load_people_file(path: Path) -> PeopleFile:
    """Loads and checks a ``REGISTERED`` people file.

    Args:
        path: The people.toml file to read.

    Returns:
        The checked file.

    Raises:
        TypedIdsFileError: When the file is in the ``TYPED_IDS`` format.
        PeopleFileError: When the file cannot be read, is not TOML, has
            another format or fails a check, such as an unknown field.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise PeopleFileError(f"{path}: cannot load: {error}") from error
    found = data.get("format", PeopleFileFormat.TYPED_IDS.value)
    # type() rather than ==, since True == 1 in Python.
    if type(found) is int and found == PeopleFileFormat.TYPED_IDS:
        raise TypedIdsFileError(f"{path}: format is 1")
    if type(found) is not int or found != PeopleFileFormat.REGISTERED:
        raise PeopleFileError(
            f"{path}: format is {found!r}; this neurokit reads format 2"
        )
    try:
        return PeopleFile.model_validate(data)
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "people"
        raise PeopleFileError(f"{path}: {where}: {first['msg']}") from error


def write_people_file(path: Path, people_file: PeopleFile) -> None:
    """Replaces the people file whole through a temporary file beside it.

    A failed write leaves the old file as it was. The rename stays in one
    folder, so a container that mounts the folder sees the new file. A
    symlinked path stays a link, since the write replaces its target.
    A person listed twice raises ValueError and writes nothing.

    Args:
        path: The people.toml file to replace or create.
        people_file: The data to write.
    """
    # model_copy skips the model's checks, so they run again here.
    PeopleFile.model_validate(dict(people_file))
    path = path.resolve()
    entries = [("[bot]", people_file.bot)]
    entries += [("[[places]]", place) for place in people_file.places]
    entries += [("[[people]]", person) for person in people_file.people]
    lines = [f"format = {PeopleFileFormat.REGISTERED.value}"]
    for table, entry in entries:
        lines += ["", table, *_render_fields(entry)]
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".toml")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            # mkstemp makes the file readable by its owner only, and the
            # gateway may run as another user.
            os.fchmod(file.fileno(), 0o644)
            file.write("\n".join(lines) + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        # After the rename the temporary name is gone, so this removes
        # only what a failed write left.
        Path(temporary).unlink(missing_ok=True)


def _render_fields(entry: _PeopleModel) -> list[str]:
    """Returns one ``key = value`` line per field, leaving out None.

    TOML has no null, so a place with no parent has no parent lines.

    Args:
        entry: A bot, place or person entry.

    Returns:
        The lines, in field order.
    """
    lines = []
    for key, value in entry.model_dump(exclude_none=True).items():
        if isinstance(value, datetime):
            text = value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            # JSON escapes a quote, a backslash and control characters as
            # TOML reads them. TOML also refuses a raw DEL.
            text = json.dumps(value, ensure_ascii=False)
            text = text.replace("\x7f", "\\u007f")
        lines.append(f"{key} = {text}")
    return lines
