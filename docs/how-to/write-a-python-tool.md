# Write a Python tool

This page builds `notes`, a small tool that saves and reads short notes, from start to finish. Follow it to write a new tool or move an old one onto neurokit. The README's [Python tools](../../README.md#python-tools) section lists every rule; this page shows them working together.

Each command's docstring is the description the model reads in the tools file.

A tool is one Python file. An app runs its commands for the model, inside the app or behind `neurokit mcp` in the tool's own container. [Add it to an app](#add-it-to-an-app) says which to pick.

## Install

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/) 0.5.29 or later, which `uv init --bare` needs. Run these commands in your tool's folder; they make it a uv project and install the library and the `neurokit` command into it:

```sh
nk=github.com/henrico813/neurokit
url=https://$nk/archive/v2.0.0.tar.gz
uv init --bare --python 3.12 .
uv add "$url#subdirectory=python"
```

Run your commands with `uv run`, so they find the library.

## Write the commands

Put the tool in one module. `NOTES_DIR` is a variable set where the tool runs, and this module keeps its notes there. Each function marked `@broker.command` is a command, and its type hints set the limits neurokit checks before your code runs:

```python
# notes.py
"""Saves and reads short notes in NOTES_DIR."""

import json
import os
from pathlib import Path
from typing import Annotated

from neurokit import (
    SENT,
    VERIFIED,
    Broker,
    Done,
    Fail,
)
from pydantic import Field

Name = Annotated[
    str, Field(min_length=1, max_length=40)
]
Text = Annotated[str, Field(max_length=200)]

broker = Broker("notes", max_handlers=2)
LIMITS = dict(
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)


def store_path():
    """Returns the file that holds every note."""
    folder = Path(os.environ["NOTES_DIR"])
    return folder / "notes.json"


def load_notes():
    """Returns every saved note, by name."""
    store = store_path()
    if not store.exists():
        return {}
    return json.loads(store.read_text())


@broker.command(errors=["no-note"], **LIMITS)
def read_note(name: Name) -> dict:
    """Returns the note called name."""
    notes = load_notes()
    if name not in notes:
        raise Fail("no-note", f"no note {name}")
    return {"text": notes[name]}


@broker.command(
    mutating=True,
    lock="write",
    **LIMITS,
)
def save_note(name: Name, text: Text) -> Done:
    """Saves the note and reads it back."""
    notes = load_notes()
    notes[name] = text
    store_path().write_text(json.dumps(notes))
    if load_notes().get(name) != text:
        raise Fail(
            "verification-failed",
            "the note did not read back",
            write=SENT,
        )
    return Done({"saved": name}, write=VERIFIED)
```

The command's name is the function's name with `_` changed to `-`, so `save_note` is `save-note`. `Fail` takes a [shared code](../../README.md#python-tools), such as `verification-failed`, or one listed in the command's `errors`. Any other exception is a crash, which the caller gets as `unexpected`, or `change-unknown` for a mutating command.

A command with `mutating=True` changes something outside the tool, so it must say how far its change got. Return `Done(..., write=VERIFIED)` only after you read the change back, and `write=NOT_SENT` only when nothing was sent. When a change may have happened, never say `NOT_SENT`, because callers treat it as safe to retry.

`lock="write"` runs `save-note` alone, so two saves cannot overwrite each other's notes.

## Test it

Each command is a plain function, so a test calls it directly. Set `NOTES_DIR` to a folder the test owns:

```python
# test_notes.py
"""Runs the notes tool's commands."""

import pytest
from neurokit import Fail

import notes


@pytest.fixture(autouse=True)
def notes_dir(tmp_path, monkeypatch):
    """Keeps the notes in tmp_path."""
    monkeypatch.setenv("NOTES_DIR", str(tmp_path))


def test_saved_note_reads_back():
    """A confirmed save is what reads see.

    Callers trust a verified save, so a read
    right after it must return the note.
    """
    done = notes.save_note("todo", "milk")

    assert done.result == {"saved": "todo"}
    assert notes.read_note("todo") == {
        "text": "milk"
    }


def test_missing_note_fails_with_no_note():
    """A missing note fails with no-note.

    Callers tell a missing note from a crash
    by this code.
    """
    with pytest.raises(Fail) as raised:
        notes.read_note("todo")

    assert raised.value.code == "no-note"
```

A direct call skips the argument limits, which neurokit checks before it runs a command for a caller.

Add pytest as a dev dependency, then run the tests from the folder that holds `notes.py`:

```sh
uv add --dev pytest
uv run python -m pytest test_notes.py
```

## Add it to an app

An app's model calls the tool once the app lists it. First give each command a `title`, such as `@broker.command(title="Save a note", ...)`, which the tools file needs.

- A tool that holds no secret runs inside the app. Write its tools file with `uv run neurokit tools notes.py`, then add a `[[tools]]` entry to `app.toml`, as [Set up and check an app](check-an-app.md) shows.
- A tool that holds a secret runs behind `neurokit mcp` in its own container, so the model never reads the secret. [Serve a tool over MCP](serve-a-tool-over-mcp.md) builds and starts that server.
