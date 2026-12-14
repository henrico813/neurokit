"""Registers a bot's places and people by a code the person posts.

Read ``set_places``, ``register_person``, ``set_role`` and
``remove_person`` first. Each returns the written PeopleFile, or a
Refusal after writing nothing.
``ask`` shows a question and returns the operator's answer, and ``tell``
prints one line, so tests can script both.
"""

import re
import secrets
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from neurokit.access.adapter import Adapter, Bot, ChatAppNoAnswer, Place
from neurokit.access.people_file import (
    BotEntry,
    PeopleFile,
    PeopleFileError,
    PeopleFileFormat,
    PersonEntry,
    PlaceEntry,
    TypedIdsFileError,
    load_people_file,
    write_people_file,
)
from neurokit.access.rules import Refusal, is_shown_name_typed, judge_claims

# Crockford's base 32 leaves out I, L, O and U, so a code reads aloud
# without mix-ups. Eight of its characters hold 40 random bits.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CLAIM_SECONDS = 600
_SECONDS_BETWEEN_READS = 5
# Person names, such as sam, as neurokit.app.config allows them. Copied,
# since this package imports nothing from neurokit.app.
_NAME = re.compile(r"[a-z][a-z0-9-]*")
_MISTYPED = Refusal(
    "name-typed",
    "the typed name is not the shown name; type it exactly next time",
)


def set_places(
    path: Path,
    adapter: Adapter,
    ask: Callable[[str], str],
    tell: Callable[[str], None],
) -> PeopleFile | Refusal:
    """Replaces the registered places with those the operator picks.

    The first run makes the file and ties it to the adapter's bot. A
    later run keeps the people, so a bot moved to another channel keeps
    its people. The bot joins each picked place it is only invited to
    before the file is written.

    Args:
        path: The people.toml file.
        adapter: The bot's chat app.
        ask: Shows a question and returns the operator's answer.
        tell: Prints one line to the operator.

    Returns:
        The written file, or the refusal that stopped the command.
    """
    loaded = _load_existing(path)
    if isinstance(loaded, Refusal):
        return loaded
    try:
        bot = adapter.get_bot()
        places = adapter.list_places()
    except ChatAppNoAnswer as error:
        return _refuse_no_answer(error)
    if loaded is not None and (refusal := _check_bot(path, loaded.bot, bot)):
        return refusal
    if not places:
        return Refusal("place-registered", f"{bot.name} sees no places")
    tell(f"Places for {bot.name}:")
    for number, place in enumerate(places, start=1):
        tell(f"{number}) {_describe_place(place)}")
    question = "Type the numbers of the places to answer in, such as 1 2:"
    while True:
        words = ask(question).replace(",", " ").split()
        numbers = [int(word) for word in words if word.isdecimal()]
        if (
            words
            and len(numbers) == len(words)
            and all(1 <= number <= len(places) for number in numbers)
        ):
            break
        question = f"Type numbers from 1 to {len(places)}, such as 1 2:"
    picked = [places[number - 1] for number in sorted(set(numbers))]
    try:
        for place in picked:
            adapter.join_place(place.id)
    except ChatAppNoAnswer as error:
        return _refuse_no_answer(error)
    people_file = PeopleFile(
        format=PeopleFileFormat.REGISTERED,
        bot=BotEntry(chat_app=bot.chat_app, id=bot.id, name=bot.name),
        places=[
            PlaceEntry(**asdict(place), registered=_read_clock())
            for place in picked
        ],
        people=loaded.people if loaded is not None else [],
    )
    return _write_unless_changed(path, loaded, people_file)


def register_person(
    path: Path,
    adapter: Adapter,
    name: str | None,
    ask: Callable[[str], str],
    tell: Callable[[str], None],
    sleep: Callable[[float], None],
    timer: Callable[[], float],
) -> PeopleFile | Refusal:
    """Proves and confirms one account, then records it as a user.

    The person posts the bot's mention and a new code in a registered
    place within ten minutes. Each read starts at the marks taken before
    the code was shown, so an older message is never read. A place
    neurokit cannot read, such as an encrypted room, is left out. The
    operator then types the account's shown name.

    Args:
        path: The people.toml file.
        adapter: The bot's chat app.
        name: The person's name, or None to make it from the shown name.
        ask: Shows a question and returns the operator's answer.
        tell: Prints one line to the operator.
        sleep: Waits the given seconds between reads.
        timer: Returns seconds from a fixed start, as time.monotonic does.

    Returns:
        The written file, or the refusal that stopped the command.
    """
    loaded = _load_existing(path)
    if isinstance(loaded, Refusal):
        return loaded
    if loaded is None or not loaded.places:
        return Refusal("place-registered", "run neurokit auth place first")
    places = [
        Place(**entry.model_dump(exclude={"registered"}))
        for entry in loaded.places
    ]
    try:
        bot = adapter.get_bot()
        if refusal := _check_bot(path, loaded.bot, bot):
            return refusal
        if name and (refusal := _check_person_free(loaded, name, None)):
            return refusal
        readable, marks = [], []
        for place in places:
            mark = adapter.mark_newest_message(place.id)
            if mark is not None:
                readable.append(place)
                marks.append(mark)
        if not marks:
            return Refusal(
                "place-readable",
                "neurokit cannot read the messages of any registered place, "
                "such as an encrypted room; run neurokit auth place and add "
                "one without encryption",
            )
        code = make_code()
        where = " or ".join(_describe_place(place) for place in readable)
        tell(f"Have the person post this in {where} within 10 minutes:")
        tell(f"@{bot.name} {code}")
        tell("Waiting for the person to post the code...")
        deadline = timer() + _CLAIM_SECONDS
        while True:
            # Checked before the read, so a claim posted late never counts.
            if timer() >= deadline:
                return Refusal(
                    "claim-in-time",
                    f"no message with the code came in {where} within 10 "
                    "minutes; the "
                    f"person must post only @{bot.name} and the code "
                    f"there, and {bot.name} must be able to read "
                    "messages there; then run neurokit auth grant again",
                )
            read = [
                message
                for mark in marks
                for message in adapter.read_claims(mark)
            ]
            if claim := judge_claims(read, code, bot, readable):
                break
            sleep(_SECONDS_BETWEEN_READS)
    except ChatAppNoAnswer as error:
        return _refuse_no_answer(error)
    if isinstance(claim, Refusal):
        return claim
    account = claim.account
    name = name or re.sub(r"[^a-z0-9]", "-", account.shown_name.lower())
    if refusal := _check_person_free(loaded, name, account.id):
        return refusal
    place = next(place for place in places if place.id == claim.place_id)
    age = "unknown"
    if account.created is not None:
        age = f"{(_read_clock() - account.created).days} days"
    tell("One account posted the code:")
    tell(f"Shown name: {account.shown_name}")
    tell(f"Permanent ID: {account.id}")
    tell(f"Account age: {age}")
    tell(f"Place: {_describe_place(place)}")
    typed = ask(f"Type the shown name to add this account as the user {name}:")
    if not is_shown_name_typed(account.shown_name, typed):
        return _MISTYPED
    person = PersonEntry(
        name=name,
        role="user",
        id=account.id,
        shown_name=account.shown_name,
        registered=_read_clock(),
        place=place.id,
    )
    people_file = loaded.model_copy(
        update={"people": [*loaded.people, person]}
    )
    return _write_unless_changed(path, loaded, people_file)


def set_role(
    path: Path,
    adapter: Adapter,
    name: str,
    role: Literal["admin", "user"],
    ask: Callable[[str], str],
    tell: Callable[[str], None],
) -> PeopleFile | Refusal:
    """Changes a person's role; only making an admin asks for the shown name.

    It asks the chat app only for the bot, to refuse another bot's file.

    Args:
        path: The people.toml file.
        adapter: The bot's chat app.
        name: The person's name in the file.
        role: The new role.
        ask: Shows a question and returns the operator's answer.
        tell: Prints one line to the operator.

    Returns:
        The written file, or the refusal that stopped the command.
    """
    loaded = _load_existing(path)
    if isinstance(loaded, Refusal):
        return loaded
    if loaded is None:
        return Refusal("person-known", f"no person is named {name}")
    try:
        refusal = _check_bot(path, loaded.bot, adapter.get_bot())
    except ChatAppNoAnswer as error:
        return _refuse_no_answer(error)
    if refusal:
        return refusal
    people = loaded.people
    person = next((each for each in people if each.name == name), None)
    if person is None:
        return Refusal("person-known", f"no person is named {name}")
    if role == "admin":
        tell(f"{name}, a {person.role} of {loaded.bot.name}:")
        tell(f"Shown name: {person.shown_name}")
        tell(f"Permanent ID: {person.id}")
        tell(f"Registered: {person.registered:%Y-%m-%d %H:%M} UTC")
        typed = ask("Type the shown name to make this account an admin:")
        if not is_shown_name_typed(person.shown_name, typed):
            return _MISTYPED
    changed = [
        each.model_copy(update={"role": role}) if each is person else each
        for each in people
    ]
    people_file = loaded.model_copy(update={"people": changed})
    return _write_unless_changed(path, loaded, people_file)


def remove_person(path: Path, name: str) -> PeopleFile | Refusal:
    """Removes one person without asking or calling a chat app.

    Removing the last admin is allowed. It cannot spot a file made for
    another bot.

    Args:
        path: The people.toml file.
        name: The person's name in the file.

    Returns:
        The written file, or the refusal that stopped the command.
    """
    loaded = _load_existing(path)
    if isinstance(loaded, Refusal):
        return loaded
    if loaded is None:
        return Refusal("person-known", f"no person is named {name}")
    kept = [person for person in loaded.people if person.name != name]
    if len(kept) == len(loaded.people):
        return Refusal("person-known", f"no person is named {name}")
    people_file = loaded.model_copy(update={"people": kept})
    # No operator answer comes between the load and this write, so no
    # _write_unless_changed check.
    write_people_file(path, people_file)
    return people_file


def make_code() -> str:
    """Returns a new single-use code with 40 random bits, such as K7QF-2MXD.

    Returns:
        Two groups of four characters, joined by a hyphen.
    """
    characters = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    return f"{characters[:4]}-{characters[4:]}"


def _load_existing(path: Path) -> PeopleFile | Refusal | None:
    """Loads the people file, or returns None when there is none.

    Args:
        path: The people.toml file.

    Returns:
        The file, None when path does not exist, or a refusal when the
        file is in the ``TYPED_IDS`` format or does not load.
    """
    if not path.exists():
        return None
    try:
        return load_people_file(path)
    except TypedIdsFileError:
        return Refusal(
            "format-1",
            f"{path} is in format 1 and may hold another bot's people; "
            "set people in install.toml to a path of its own for this bot",
        )
    except PeopleFileError as error:
        return Refusal(
            "file-format",
            f"{error}; it may hold another bot's people, so edit it by "
            "hand or set people in install.toml to a path of its own",
        )


def _write_unless_changed(
    path: Path, loaded: PeopleFile | None, people_file: PeopleFile
) -> PeopleFile | Refusal:
    """Writes people_file unless another run changed the file since loaded.

    Two runs at once each wait on the operator, so without this check the
    later write would drop the other run's person or places.

    Args:
        path: The people.toml file.
        loaded: The file as this run first loaded it, or None.
        people_file: The data to write.

    Returns:
        The written file, or a file-unchanged refusal after writing
        nothing.
    """
    if _load_existing(path) != loaded:
        return Refusal(
            "file-unchanged",
            f"{path} changed while this command waited; run it again",
        )
    write_people_file(path, people_file)
    return people_file


def _check_bot(path: Path, made_for: BotEntry, bot: Bot) -> Refusal | None:
    """Refuses a people file that was made for another bot.

    Args:
        path: The people.toml file.
        made_for: The bot the file names.
        bot: The bot the chat app reports for the token.

    Returns:
        A file-for-this-bot refusal, or None when the bots are the same.
    """
    if (made_for.chat_app, made_for.id) == (bot.chat_app, bot.id):
        return None
    return Refusal(
        "file-for-this-bot",
        f"{path} was made for {made_for.name} ({made_for.id}), not "
        f"{bot.name} ({bot.id}); set people in install.toml to a new path",
    )


def _check_person_free(
    people_file: PeopleFile, name: str, account_id: str | None
) -> Refusal | None:
    """Refuses an invalid or taken person name, or a registered account.

    Args:
        people_file: The loaded people file.
        name: The person's name.
        account_id: The claimed account's ID, or None before a claim is accepted.

    Returns:
        A person-unique refusal, or None when both are free.
    """
    taken = {person.name for person in people_file.people}
    if not _NAME.fullmatch(name) or name in taken:
        return Refusal(
            "person-unique",
            f"{name!r} is taken or not a valid name; "
            "run neurokit auth grant with a free name such as sam",
        )
    for person in people_file.people:
        if person.id == account_id:
            return Refusal("person-unique", f"this account is {person.name}")
    return None


def _refuse_no_answer(error: ChatAppNoAnswer) -> Refusal:
    """Returns the chat-app-answers refusal for a missing answer.

    Args:
        error: The adapter's error, with any wait the chat app asked for.

    Returns:
        The refusal, which says to check the connection and the token.
    """
    wait = ""
    if error.wait_seconds is not None:
        wait = f", wait {error.wait_seconds:g} seconds"
    return Refusal(
        "chat-app-answers",
        f"{error}; check the connection and the bot token{wait}, then retry",
    )


def _describe_place(place: Place) -> str:
    """Returns a place as the operator reads it, such as #bots in home.

    Args:
        place: The place.

    Returns:
        The description.
    """
    if place.parent_name is None:
        return f"#{place.name}"
    return f"#{place.name} in {place.parent_name}"


def _read_clock() -> datetime:
    """Returns the time in UTC, to the second, as the people file keeps it.

    Returns:
        The current time.
    """
    return datetime.now(UTC).replace(microsecond=0)
