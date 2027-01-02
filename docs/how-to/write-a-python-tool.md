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
uv add "$url"
```

Run your commands with `uv run`, so they find the library.

## Write the commands

Put the tool in one module. `NOTES_DIR` is a variable set where the tool runs, and this module keeps its notes there. Each function marked `@tool.command` is a command, and its type hints set the limits neurokit checks before your code runs:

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
    Done,
    Fail,
    Tool,
)
from pydantic import Field

Name = Annotated[
    str, Field(min_length=1, max_length=40)
]
Text = Annotated[str, Field(max_length=200)]

tool = Tool("notes", max_handlers=2)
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


@tool.command(errors=["no-note"], **LIMITS)
def read_note(name: Name) -> dict:
    """Returns the note called name."""
    notes = load_notes()
    if name not in notes:
        raise Fail("no-note", f"no note {name}")
    return {"text": notes[name]}


@tool.command(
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

A command with `mutating=True` changes something outside the tool, or changes a person's data in tool state (not a preview draft). Return `Done(..., write=VERIFIED)` once you read the change back from an outside service, or when you save to tool state in `kit.db`.

Return `Done(..., write=NOT_SENT)` only when nothing went out. Raise `Fail(..., write=SENT)` when a change went out without a matching read-back, such as `verification-failed`, or `Fail(..., write=NOT_SENT)` when nothing went out. When a change may have happened, never say `NOT_SENT`, because callers treat it as safe to retry.

Under `neurokit mcp`, `lock="write"` runs `save-note` alone, so two saves cannot overwrite each other's notes. In the app, `lock` has no effect, as [Where a tool runs](#where-a-tool-runs) says.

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

## What the model sees

The model picks a command from its name, its description and its input schema, which the tools file holds.

- The description is the docstring, with its lines joined into one. `neurokit tools` warns when one passes 400 characters, since every model call carries it.
- The input schema holds each argument's type, its limits and whether it is required. A `Field(description=...)` and a default value stay out of it, so the docstring says what each argument means and what it defaults to.
- An argument is text, a whole number, true or false, a list or a `TypedDict`. neurokit refuses a `float` or a `Literal` when it loads the tool, so a price goes in as whole cents, and the function checks a word against its own list.
- A list takes `Field(max_length=...)`, and neurokit refuses `min_length` on it.
- The model may leave out an argument typed `X | None = None`. neurokit refuses an explicit `null` for it as `invalid-request`, before the function runs.
- The model reads a command's `title` too: each refusal and error message that neurokit writes quotes it, such as `"Save a note" was not run: ...`, and an MCP tool list holds it.
- An approval message shows the title and the call's arguments on one line, such as `Add a note: text=buy milk`. It removes line breaks, markdown and `@everyone` or `@here`, and cuts the arguments at 200 characters. A call with no arguments shows only the title.

## Where a tool runs

A tool runs in the app, or behind `neurokit mcp` in its own container. In the app, it runs inside Hermes, the chat agent that `neurokit gateway start` runs in the gateway container. Some settings work in only one of the two places.

- In the app, a tool can keep one JSON value in `kit.db` for each chat, person or app: `Tool(..., state="chat")`, `"user"` or `"install"`. Each command that reads or writes the value sets `max_state_bytes` and takes a parameter typed `Call`.
- `call.state.get()` returns the value, or None before the first save, and `call.state.set(value)` replaces it. neurokit saves a new value when the command returns or raises `Fail`, and drops it after a crash.
- `chat` keeps one value per Hermes session, `user` one per person, and `install` one for the app. Calls on the same value take turns from read to save, and `call.conversation` names the session.
- `neurokit gateway start` runs Hermes with only `PATH`, `HOME`, `LANG`, `HERMES_HOME` and each MCP server's URL and token variables. So a tool in the app cannot read a variable of its own, such as a data folder's path.
- `approval=True` in the module works only in the app; to ask before a served command runs, list it under `approve` in `app.toml`. `neurokit mcp` refuses `state` and `approval=True`, and starts a new process per call, so its tool keeps data in files or in a service.
- In a chat app, once a command with `mutating=False` succeeds, the same command with the same arguments is refused until another call runs in that turn. The refusal tells the model to reuse the earlier result. A failed or denied call can run again.
- `max_handlers` and `lock="write"` take effect only under `neurokit mcp`. So do two checks on what a command returns: a `Fail` code that is neither shared nor in `errors` becomes `unexpected`, and a wrong pairing of `Done` or `Fail` with `write` becomes `change-unknown`. So a test of a tool in the app checks each code and each pairing.
- neurokit imports a tool file by its path and adds no folder to `sys.path`. So the file can import only packages installed in the Python that runs it.
- In the app, that Python is Hermes's own, `/opt/hermes/.venv/bin/python` in NeuroKit's gateway image, to which `docker/gateway/Dockerfile` adds only neurokit and fastmcp. So a tool in the app is one file that imports only neurokit, pydantic and the standard library.
- Under `neurokit mcp`, the Python is neurokit's environment, and `--with` adds a package to it, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows. So a tool there may import an installed package of its own.
- Do not mix private data with open web requests in one app. An open web request is one whose host, URL or query the model picks, or that reads a page or reply someone outside the app wrote. Text in that page or reply can tell the model to put private data into a web query or URL.
- A call to one fixed service that the app's owner runs, at an address the tool reads from its environment, is not an open web request. It is one when the service returns text that people outside the app wrote, such as a public forum's posts.
- Private data is anything the app's tools read or keep that its people would not make public, such as a person's expense log, a team budget or team notes. The chat counts too, since the model reads each message. So in an app with open web requests, a person types only what they would search the web for.
- Put tools that make open web requests in a separate app that holds no private data. A separate app has its own app folder and `app.toml`, and its own `neurokit gateway start`, so its model calls only the tools its own `app.toml` lists.
- Approval is not enough today, since the approval question shows no arguments. Once it shows a call's arguments, a command that makes an open web request may instead require approval. Then cap its query or URL with `Field(max_length=...)`, so the person can read the whole query before saying yes.

## Add it to an app

An app's model calls the tool once the app lists it. First give each command a `title`, such as `@tool.command(title="Save a note", ...)`, which the tools file needs.

- A tool with no secret, no variable of its own and no third-party package runs inside the app. Write its tools file with `uv run neurokit tools notes.py`, then add a `[[tools]]` entry to `app.toml`, as [Set up and check an app](check-an-app.md) shows.
- The app passes no variable of its own to a tool inside it, as [Where a tool runs](#where-a-tool-runs) says, so `notes` never gets `NOTES_DIR` there. Run `notes` behind `neurokit mcp`, whose service sets the variable, or keep its notes in tool state.
- A tool that holds a secret, or needs a variable or third-party package of its own, runs behind `neurokit mcp` in its own container. [Serve a tool over MCP](serve-a-tool-over-mcp.md) builds and starts that server.
