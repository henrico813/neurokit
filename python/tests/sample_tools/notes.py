"""A sample notes tool for the tools file tests.

``notes.tools.json`` beside it is what ``neurokit tools`` writes for it.
Each command's docstring is the description the model reads in the tools
file.
"""

from typing import Annotated

from pydantic import Field

from neurokit import NOT_SENT, VERIFIED, Broker, Done, Fail

broker = Broker(
    "notes", broker_url_env="NOTES_URL", max_handlers=1, state="chat"
)
# The kit stores no tool state yet, so the notes live in this process.
notes: list[str] = []


@broker.command(
    title="Add a note",
    mutating=True,
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
    max_state_bytes=4096,
)
def add_note(
    text: Annotated[str, Field(min_length=1, max_length=200)],
) -> Done:
    """Adds a note to this chat's list."""
    notes.append(text)
    return Done({"number": len(notes)}, write=VERIFIED)


@broker.command(
    title="List the notes",
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=10_000,
    max_state_bytes=4096,
)
def list_notes() -> list[dict]:
    """Returns the notes as [{"number": 1, "text": "buy milk"}]."""
    return [
        {"number": number, "text": text}
        for number, text in enumerate(notes, start=1)
    ]


@broker.command(
    title="Close a note",
    mutating=True,
    errors=["no-such-note"],
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
    max_state_bytes=4096,
)
def close_note(number: Annotated[int, Field(ge=1, le=99)]) -> Done:
    """Closes the note shown as that number in the last list."""
    if number > len(notes):
        raise Fail(
            "no-such-note", f"there is no note {number}", write=NOT_SENT
        )
    del notes[number - 1]
    return Done({"closed": number}, write=VERIFIED)


@broker.command(
    title="Clear all notes",
    mutating=True,
    approval=True,
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
    max_state_bytes=4096,
)
def clear_notes() -> Done:
    """Deletes every note in this chat.

    Use only when the person asks to clear all of them.
    """
    notes.clear()
    return Done({"cleared": True}, write=VERIFIED)
