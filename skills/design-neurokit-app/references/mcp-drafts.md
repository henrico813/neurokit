# Drafts for a tool behind neurokit mcp

The expense app's budget tool, from [patterns.md](patterns.md). It
holds the budget service's key, so it runs behind `neurokit mcp`, as
`keep-neurokit-secret` sets up. Each call is a new process with no
tool state, so the preview and the confirm command meet through a
draft file. The app lists `confirm_limit` under `approve` in
`app.toml`, so the gateway asks the person before each call to it,
as "List it in app.toml" in
[Serve a tool over MCP][serve-a-tool-over-mcp] says.

## Contents

- Which chat a draft belongs to
- The core package
- The draft store
- The service client
- The two commands

## Which chat a draft belongs to

A draft file's name hashes `call.person`, `call.conversation` and the
category, so each chat gets its own draft.

- Behind a NeuroKit app, start `neurokit mcp` without `--person` and
  `--app`. The app then sends each call's own chat as
  `call.conversation`.
- With `--person` and `--app`, as an agent outside NeuroKit needs,
  `call.conversation` is `mcp` for every call. All of that person's
  chats then share one draft per category.
- In both cases, the version is a random number that only the chat
  that made the preview has read. So another chat cannot confirm it
  without that number, and the skill tells the model to confirm only
  the preview it just showed.

## The core package

This tool imports its service client and its draft store from the
app's core package, `src/expenses_core/` in the app's repository,
with an empty `__init__.py`. `neurokit mcp` runs each call in
neurokit's own environment, so install the core there. In the
server's image from "Build the server's image" in
[Serve a tool over MCP][serve-a-tool-over-mcp], copy the app's
repository to `/opt/expenses`, and add `--with` to the install line:

```dockerfile
RUN uv tool install "/opt/neurokit[mcp]" \
    --with /opt/expenses
```

`rules.py` holds the category words. `tools/expenses.py` keeps its
own copy, since a tool in the app cannot import the core, and a
unit test checks that the two lists match.

```python
# src/expenses_core/rules.py
"""The budget's rules: no neurokit, no service, no files."""

# tools/expenses.py keeps the same words, since it cannot import this
# package; a unit test checks that the two lists match.
CATEGORIES = ("food", "travel", "office", "other")


class RuleError(ValueError):
    """A request the rules refuse. The message names the fix."""


def pick_category(word: str) -> str:
    """Returns the category for word, in any letter case."""
    key = word.strip().lower()
    if key not in CATEGORIES:
        choices = ", ".join(CATEGORIES)
        raise RuleError(f"category must be one of {choices}")
    return key
```

`replies.py` builds the same reply shape that the tool in the app
returns. `COMMANDS` holds this tool's command names.

```python
# src/expenses_core/replies.py
"""Builds the one reply shape that the served commands return."""

# next_actions may hold only the budget tool's command names.
COMMANDS = frozenset({"stage_limit", "confirm_limit"})


def format_money(cents: int) -> str:
    """Returns cents as "12.50"."""
    return f"{cents // 100}.{cents % 100:02d}"


def reply(say: list[str], next_actions: list[str], **fields) -> dict:
    """Builds say lines, next commands, then data fields into one dict."""
    unknown = set(next_actions) - COMMANDS
    if unknown:
        raise ValueError(f"not a command: {sorted(unknown)}")
    return {"say": say, "next_actions": next_actions, **fields}
```

## The draft store

`drafts.py` names each draft file by a hash, writes it whole with
`os.replace`, and deletes it on use. The server's Compose service
sets `BUDGET_DRAFTS` to a folder that only the server mounts. Each
call runs as user 65534, `nobody`, so give that folder to user 65534,
as [Serve a tool over MCP][serve-a-tool-over-mcp] shows for a folder
of login files. Otherwise `mkstemp` fails on the first preview.

```python
# src/expenses_core/drafts.py
"""Drafts on disk, for a tool behind neurokit mcp, one file each.

Each call runs in a new process, so a draft lives in a file. Each call
runs as user 65534, nobody, so that user must be able to write the
folder.
"""

import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path


def make_draft_path(root: Path, person: str, chat: str, item: str) -> Path:
    """Returns the draft's file; its name is a hash, never model text."""
    key = "\0".join((person, chat, item)).encode()
    return root / f"{hashlib.sha256(key).hexdigest()}.json"


def hash_of(value: object) -> str:
    """Returns a hash of a JSON value, to tell if it changed."""
    text = json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def save_draft(path: Path, change: dict, base: object) -> int:
    """Writes the change and its base's hash; returns its version."""
    version = secrets.randbelow(900_000) + 100_000
    body = {"version": version, "base_hash": hash_of(base), **change}
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(handle, "w") as file:
        json.dump(body, file)
    os.replace(temp, path)  # a reader sees the old file or the new one
    return version


def take_draft(path: Path, version: int) -> dict | None:
    """Returns and deletes the draft when version matches, else None."""
    try:
        body = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if body["version"] != version:
        return None
    path.unlink()  # one use only
    return body
```

## The service client

`budget_api.py` is the one module that calls the service. It reads
`BUDGET_API` and `BUDGET_KEY` when a call runs, so the replay harness
points it at a fake service.

```python
# src/expenses_core/budget_api.py
"""The budget service's client: the one module that talks to it."""

import json
import os
from urllib.request import Request, urlopen


def _ask(path: str, body: dict | None = None) -> dict:
    """Sends one request with the key; reads both variables per call."""
    data = None if body is None else json.dumps(body).encode()
    request = Request(os.environ["BUDGET_API"] + path, data)
    request.add_header("X-Key", os.environ["BUDGET_KEY"])
    if data is not None:
        request.method = "PUT"
    with urlopen(request, timeout=5) as answer:
        return json.loads(answer.read())


def read_limits() -> dict:
    """Returns each category's monthly limit in cents."""
    return _ask("/limits")


def write_limit(category: str, cents: int) -> None:
    """Sets one category's monthly limit."""
    _ask(f"/limits/{category}", {"cents": cents})
```

## The two commands

`confirm_limit` takes the lock, checks the version and the hash, and
reads the change back before it says `write=VERIFIED`.
`verification-failed` is one of neurokit's shared codes, so the
command's `errors` list leaves it out.

- The hash covers every category's limit, so a change to any limit
  after the preview fails as `changed-since`. This is coarse on
  purpose: one hash of the whole reply needs no rule for which fields
  matter, and the person only previews again.
- `stage_limit` returns the category beside the version, so the model
  has both arguments of `confirm_limit` in one reply.

```python
# expenses-app/tools/budget.py
"""Team budget commands, served by neurokit mcp with BUDGET_KEY."""

import os
from pathlib import Path
from typing import Annotated

from neurokit import NOT_SENT, SENT, VERIFIED, Call, Done, Fail, Tool
from pydantic import Field

from expenses_core import budget_api, drafts, rules
from expenses_core.replies import format_money, reply

# Two calls may run at once; confirm_limit's lock makes it run alone.
tool = Tool("budget", max_handlers=2)
# Each call's run time and sizes, as the README's Terms describe them.
LIMITS = dict(
    deadline_ms=10_000,
    max_body_bytes=1_000,
    max_response_bytes=4_000,
)
Word = Annotated[str, Field(min_length=1, max_length=20)]
Cents = Annotated[int, Field(ge=0, le=100_000_000)]
Version = Annotated[int, Field(ge=100_000, le=999_999)]


def find_draft_file(call: Call, category: str) -> Path:
    """Returns this person's and chat's draft file for the category."""
    root = Path(os.environ["BUDGET_DRAFTS"])
    chat = call.conversation
    return drafts.make_draft_path(root, call.person, chat, category)


@tool.command(title="Preview a budget limit", **LIMITS)
def stage_limit(category: Word, cents: Cents, call: Call) -> dict:
    """Shows a new monthly limit for a category.

    Returns the category and a version for confirm_limit. category is
    food, travel, office or other. cents is whole cents: 300.00 is
    30000. Send the say line word for word.
    """
    try:
        word = rules.pick_category(category)
    except rules.RuleError as error:
        raise Fail("invalid-request", str(error)) from None
    limits = budget_api.read_limits()
    change = {"category": word, "cents": cents}
    version = drafts.save_draft(find_draft_file(call, word), change, limits)
    old = format_money(limits.get(word, 0))
    say = [f"{word}: {old} a month now, {format_money(cents)} after."]
    return reply(say, ["confirm_limit"], category=word, version=version)


@tool.command(
    title="Set a budget limit",
    mutating=True,
    lock="write",
    # verification-failed is a shared code, so errors leaves it out.
    errors=["stale-preview", "changed-since"],
    **LIMITS,
)
def confirm_limit(category: Word, version: Version, call: Call) -> Done:
    """Sets the limit that stage_limit showed in this chat.

    category and version are the ones stage_limit returned. Call it only
    after the person says yes to that preview.
    """
    try:
        word = rules.pick_category(category)
    except rules.RuleError as error:
        raise Fail("invalid-request", str(error), write=NOT_SENT) from None
    draft = drafts.take_draft(find_draft_file(call, word), version)
    if draft is None:
        message = "no preview with that version; call stage_limit again"
        raise Fail("stale-preview", message, write=NOT_SENT)
    if drafts.hash_of(budget_api.read_limits()) != draft["base_hash"]:
        message = "the budget changed after the preview; stage it again"
        raise Fail("changed-since", message, write=NOT_SENT)
    budget_api.write_limit(draft["category"], draft["cents"])
    if budget_api.read_limits().get(draft["category"]) != draft["cents"]:
        message = "the new limit did not read back"
        raise Fail("verification-failed", message, write=SENT)
    new = format_money(draft["cents"])
    say = [f"{draft['category']} is now {new} a month."]
    return Done(reply(say, []), write=VERIFIED)
```

[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
