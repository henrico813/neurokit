"""A sample notes tool for the tools file and call path tests.

``notes.tools.json`` beside it is what ``neurokit tools`` writes for it.
Each chat's tool state is its list of note texts, and a note's number is
its place in that list. Each command's docstring is the description the
model reads in the tools file.
"""

from typing import Annotated

from pydantic import Field

from neurokit import NOT_SENT, VERIFIED, Broker, Call, Done, Fail

broker = Broker(
    "notes", broker_url_env="NOTES_URL", max_handlers=1, state="chat"
)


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
    call: Call,
) -> Done:
    """Adds a note to this chat's list."""
    notes = [*(call.state.get() or []), text]
    call.state.set(notes)
    return Done({"number": len(notes)}, write=VERIFIED)


@broker.command(
    title="List the notes",
    deadline_ms=1_000,
    max_body_bytes=1_000,
    max_response_bytes=10_000,
    max_state_bytes=4096,
)
def list_notes(call: Call) -> list[dict]:
    """Returns the notes as [{"number": 1, "text": "buy milk"}]."""
    return [
        {"number": number, "text": text}
        for number, text in enumerate(call.state.get() or [], start=1)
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
def close_note(number: Annotated[int, Field(ge=1, le=99)], call: Call) -> Done:
    """Closes the note shown as that number in the last list."""
    notes = call.state.get() or []
    if number > len(notes):
        raise Fail(
            "no-such-note", f"there is no note {number}", write=NOT_SENT
        )
    call.state.set(notes[: number - 1] + notes[number:])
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
def clear_notes(call: Call) -> Done:
    """Deletes every note in this chat.

    Use only when the person asks to clear all of them.
    """
    call.state.set([])
    return Done({"cleared": True}, write=VERIFIED)
