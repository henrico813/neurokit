# Patterns for a NeuroKit app

The code of one example app, an expense log with a team budget, laid
out as the skill's layout step shows. `tests/test_skill_examples.py`
in neurokit's repository builds this app from these files and runs
its tests. Copy a file, then rename its parts to the app's own names.
[mcp-drafts.md](mcp-drafts.md) holds the app's tool behind
`neurokit mcp` and the core package it imports.

## Contents

- The project file
- A tool in the app
- Instructions and the app's skill
- Unit tests

## The project file

The core installs as the project's package, and `pythonpath` lets the
tests import each tool file by its plain name, as neurokit loads it.
Give the core an empty `src/expenses_core/__init__.py`.

```toml
# pyproject.toml
[project]
name = "expenses-core"
version = "0.1.0"
requires-python = ">=3.12"
# The core needs nothing, so it installs beside any neurokit.
dependencies = []

[build-system]
requires = ["uv_build>=0.8,<0.12"]
build-backend = "uv_build"

[tool.uv.build-backend]
module-name = "expenses_core"

[tool.pytest.ini_options]
# Tool files import by their plain names, as neurokit loads them.
pythonpath = ["expenses-app/tools", "replay"]
```

- An app with no served tool has no core. Leave out the two build
  tables, and drop the core's import and last test from
  `test_rules.py`.
- The `uv_build` range is one that uv accepted when this page was
  written. Raise its upper bound when a newer uv refuses it.

Then install neurokit and pytest by following "Build one slice, then
the next" in SKILL.md.

## A tool in the app

This tool runs in the app, so it keeps each person's log in tool
state and asks for a yes before a delete. neurokit imports the file
alone, and the gateway image installs no package of the app's, so the
file holds its own rules and replies above its commands. The rules
take plain values, so a test calls them with no `Call`.

- `stage_delete` saves the draft under `call.conversation`, so a
  preview from one chat never confirms in another, and a new preview
  in the same chat replaces any earlier unsaved draft.
- Its version is a counter in the person's state. Calls on that state
  take turns, so each preview gets a new number. A served tool keeps
  no state, so [mcp-drafts.md](mcp-drafts.md) uses a random version.
- The title names the preview, since the approval message that
  [Set up and check an app][check-an-app] describes does not show
  the staged items. The skill's "Split each change into a preview
  and a yes" says why the model still asks "Delete these?" in the
  chat.
- `list_expenses` shows the newest 20 rows and says how many more
  there are. 400 rows would exceed `max_response_bytes`, which Terms
  in neurokit's [README][readme] defines. A small model also loses
  its place in a long list.
- `add_draft` keeps at most 20 drafts, one per chat, so old chats never
  fill `max_state_bytes`, which "Where a tool runs" in
  [Write a Python tool][write-a-python-tool] describes.

```python
# expenses-app/tools/expenses.py
"""Expense log commands that run in the app: rules first, commands last.

neurokit imports this file alone, and the gateway image installs no
package of the app's, so the file holds all of its own code.
"""

import datetime
import os
from dataclasses import asdict, dataclass
from typing import Annotated

from neurokit import NOT_SENT, VERIFIED, Call, Done, Fail, Tool
from pydantic import Field

# Tables are fixed lists that code reads, so the model never types them.

CATEGORIES = ("food", "travel", "office", "other")
# 400 rows with 80-letter notes take about 67 kB, under max_state_bytes.
MAX_EXPENSES = 400
# A reply lists at most 20 rows, about 2 kB, under max_response_bytes.
MAX_SHOWN = 20
# One draft per chat, so the oldest goes when a 21st chat previews.
MAX_DRAFTS = 20
# next_actions may hold only this tool's command names.
COMMANDS = frozenset(
    {"list_expenses", "add_expense", "stage_delete", "delete_staged"}
)
# Only the unit tests and the replay harness set it; Compose never does.
TEST_NOW = "EXPENSES_TEST_NOW"


# Rules take and return plain values, with no Call and no state.


class RuleError(ValueError):
    """A request the rules refuse. The message names the fix."""


@dataclass(frozen=True)
class Expense:
    """One spend. ``day`` is ISO, such as "2027-01-05"."""

    id: int
    day: str
    cents: int
    category: str
    note: str


def read_today() -> datetime.date:
    """Returns today, or the date in EXPENSES_TEST_NOW for a test."""
    fixed = os.environ.get(TEST_NOW)
    if fixed:
        return datetime.date.fromisoformat(fixed)
    return datetime.date.today()


def make_empty_log() -> dict:
    """Returns the empty log that a person's tool state starts as."""
    return {"expenses": [], "next_id": 1, "version": 0, "drafts": {}}


def read_expenses(log: dict) -> list[Expense]:
    """Returns the log's expenses as Expense records."""
    return [Expense(**row) for row in log["expenses"]]


def pick_category(word: str) -> str:
    """Returns the category for word, in any letter case."""
    key = word.strip().lower()
    if key not in CATEGORIES:
        choices = ", ".join(CATEGORIES)
        raise RuleError(f"category must be one of {choices}")
    return key


def pick_day(day: str | None, now: datetime.date) -> datetime.date:
    """Returns the ISO day, or now when day is None."""
    if day is None:
        return now
    try:
        return datetime.date.fromisoformat(day)
    except ValueError:
        raise RuleError("day must look like 2027-01-05") from None


def find_month_range(
    month: str | None, now: datetime.date
) -> tuple[datetime.date, datetime.date]:
    """Returns the first and last day of "YYYY-MM", or of now's month."""
    if month is None:
        first = now.replace(day=1)
    else:
        try:
            first = datetime.date.fromisoformat(f"{month}-01")
        except ValueError:
            raise RuleError("month must look like 2027-01") from None
    # Day 28 plus 4 days always lands in the next month.
    try:
        next_month = first.replace(day=28) + datetime.timedelta(days=4)
    except OverflowError:
        raise RuleError("month must be 9999-11 or earlier") from None
    after = next_month.replace(day=1)
    return first, after - datetime.timedelta(days=1)


def select_in_range(
    expenses: list[Expense], first: datetime.date, last: datetime.date
) -> list[Expense]:
    """Returns the expenses from first to last, inclusive, oldest first."""
    low, high = first.isoformat(), last.isoformat()
    found = [e for e in expenses if low <= e.day <= high]
    return sorted(found, key=lambda e: (e.day, e.id))


def sum_cents(expenses: list[Expense]) -> int:
    """Returns the sum of the expenses, in cents."""
    return sum(e.cents for e in expenses)


def add_draft(drafts: dict, chat: str, draft: dict) -> dict:
    """Returns drafts with chat's draft newest, and at most MAX_DRAFTS."""
    others = [(key, kept) for key, kept in drafts.items() if key != chat]
    return dict([*others[-(MAX_DRAFTS - 1) :], (chat, draft)])


# Replies build the one shape that every command returns.


def format_money(cents: int) -> str:
    """Returns cents as "12.50"."""
    return f"{cents // 100}.{cents % 100:02d}"


def format_count(number: int) -> str:
    """Returns "1 expense" or "2 expenses"."""
    return f"{number} expense" if number == 1 else f"{number} expenses"


def clean(text: str, limit: int = 60) -> str:
    """Returns outside text as one short line, safe inside a say line."""
    line = " ".join(text.split()).replace("`", "'")
    return line[:limit]


def describe(expense: Expense) -> str:
    """Returns one expense as a say line."""
    return (
        f"#{expense.id} {expense.day} {format_money(expense.cents)}"
        f" {expense.category} {clean(expense.note)}"
    ).rstrip()


def reply(say: list[str], next_actions: list[str], **fields) -> dict:
    """Builds say lines, next commands, then data fields into one dict."""
    unknown = set(next_actions) - COMMANDS
    if unknown:
        raise ValueError(f"not a command: {sorted(unknown)}")
    return {"say": say, "next_actions": next_actions, **fields}


# Commands are thin adapters from arguments to rules and back to a reply.

# max_handlers takes effect only under neurokit mcp, but Tool needs it.
tool = Tool("expenses", max_handlers=1, state="user")
# Each call's run time and sizes, as the README's Terms describe them.
LIMITS = dict(
    deadline_ms=2_000,
    max_body_bytes=2_000,
    max_response_bytes=16_000,
    max_state_bytes=100_000,
)
Month = Annotated[str, Field(min_length=7, max_length=7)]
Day = Annotated[str, Field(min_length=10, max_length=10)]
Word = Annotated[str, Field(min_length=1, max_length=20)]
Note = Annotated[str, Field(max_length=80)]
Cents = Annotated[int, Field(ge=1, le=10_000_000)]
Version = Annotated[int, Field(ge=1, le=1_000_000)]
Ids = Annotated[
    list[Annotated[int, Field(ge=1, le=1_000_000)]],
    Field(max_length=50),
]


def load(call: Call) -> dict:
    """Returns the person's log, or an empty one."""
    return call.state.get() or make_empty_log()


@tool.command(title="List expenses", **LIMITS)
def list_expenses(call: Call, month: Month | None = None) -> dict:
    """Lists a month's total and its newest 20 expenses.

    month is "YYYY-MM", default this month; leave it out, never send
    null. Send the say lines word for word.
    """
    try:
        first, last = find_month_range(month, read_today())
    except RuleError as error:
        raise Fail("invalid-request", str(error)) from None
    found = select_in_range(read_expenses(load(call)), first, last)
    total = format_money(sum_cents(found))
    say = [f"{first} to {last}: {format_count(len(found))}, {total}."]
    shown = found[-MAX_SHOWN:]
    say += [describe(e) for e in shown]
    hidden = len(found) - len(shown)
    if hidden:
        say.append(f"And {hidden} older.")
    ids = [e.id for e in shown]
    return reply(say, ["add_expense", "stage_delete"], ids=ids)


@tool.command(
    title="Add an expense",
    mutating=True,
    errors=["log-full"],
    **LIMITS,
)
def add_expense(
    cents: Cents,
    category: Word,
    call: Call,
    note: Note = "",
    day: Day | None = None,
) -> Done:
    """Adds one expense and returns its id.

    cents is whole cents: 12.50 is 1250. category is food, travel,
    office or other. day is "YYYY-MM-DD", default today. Leave out what
    the person did not say; never send null.
    """
    try:
        when = pick_day(day, read_today())
        word = pick_category(category)
    except RuleError as error:
        raise Fail("invalid-request", str(error), write=NOT_SENT) from None
    log = load(call)
    if len(log["expenses"]) >= MAX_EXPENSES:
        message = "the log is full; delete old expenses first"
        raise Fail("log-full", message, write=NOT_SENT)
    new = Expense(log["next_id"], when.isoformat(), cents, word, note)
    rows = [*log["expenses"], asdict(new)]
    call.state.set({**log, "expenses": rows, "next_id": new.id + 1})
    say = [f"Added {describe(new)}."]
    return Done(reply(say, ["list_expenses"], id=new.id), write=VERIFIED)


@tool.command(title="Preview a delete", **LIMITS)
def stage_delete(ids: Ids, call: Call) -> dict:
    """Shows what deleting these expense ids would remove.

    Returns a version for delete_staged. Send the say lines word for
    word, then ask the person to say yes.
    """
    log = load(call)
    wanted = set(ids)
    chosen = [e for e in read_expenses(log) if e.id in wanted]
    if not chosen:
        message = "no such expense ids; call list_expenses first"
        raise Fail("invalid-request", message)
    # Calls on one person's state take turns, so a counter in that state
    # gives each preview a new number, and an old one never matches.
    version = log["version"] + 1
    draft = {"version": version, "ids": [e.id for e in chosen]}
    drafts = add_draft(log["drafts"], call.conversation, draft)
    call.state.set({**log, "version": version, "drafts": drafts})
    total = format_money(sum_cents(chosen))
    say = [f"This deletes {format_count(len(chosen))}, {total}:"]
    say += [describe(e) for e in chosen]
    return reply(say, ["delete_staged"], version=version)


@tool.command(
    title="Delete the expenses shown above",
    mutating=True,
    approval=True,
    errors=["stale-preview"],
    **LIMITS,
)
def delete_staged(version: Version, call: Call) -> Done:
    """Deletes what stage_delete showed in this chat.

    version is the number it returned. Call it only after the person
    says yes.
    """
    log = load(call)
    draft = log["drafts"].get(call.conversation)
    if draft is None or draft["version"] != version:
        message = "that preview is gone; call stage_delete again"
        raise Fail("stale-preview", message, write=NOT_SENT)
    gone = set(draft["ids"])
    rows = [row for row in log["expenses"] if row["id"] not in gone]
    drafts = {
        chat: kept
        for chat, kept in log["drafts"].items()
        if chat != call.conversation
    }
    call.state.set({**log, "expenses": rows, "drafts": drafts})
    say = [f"Deleted {format_count(len(gone))}."]
    return Done(reply(say, ["list_expenses"]), write=VERIFIED)
```

## Instructions and the app's skill

`instructions` holds only what is true for every ask, so it never
changes between turns.

`skill_view` is Hermes's built-in tool that loads an app skill from
`skills/`.

```toml
# expenses-app/app.toml
format = 1
name = "expenses-app"
instructions = """\
You keep each person's expense log and the team's budget. \
Use a command for every amount, date and total; never work one out \
yourself. When a reply has say lines, send them word for word. \
Before any change, read the skill for it with skill_view."""
approve = ["confirm_limit"]

[[tools]]
path = "tools/expenses.py"
tools_file = "tools/expenses.tools.json"

[[tools]]
server_url_env = "BUDGET_SERVER_URL"
server_token_env = "BUDGET_SERVER_TOKEN"
tools_file = "tools/budget.tools.json"
```

One skill covers the commands of both tools, since the model sees all
of them in one list. It holds each workflow, in the order the model
runs it.

```markdown
---
name: expenses
description: How to list, add and delete a person's expenses, and how to change the team's budget limits.
---

# Expenses

- For "what did I spend", call list_expenses. Leave out month for this month.
- To add, call add_expense with the amount in whole cents: 12.50 is 1250.
- To delete, call list_expenses, then stage_delete with the ids. Send its say lines and ask "Delete these?". Call delete_staged with its version only after the person says yes in a later message.
- To change a budget limit, call stage_limit, send its say line, and call confirm_limit only after the person says yes in a later message.
- When the person says no, or asks for something else, call neither delete_staged nor confirm_limit.
- When a reply has an error, follow its message, such as calling list_expenses again after a failed delete_staged.
```

## Unit tests

`test_rules.py` runs the rules alone. `test_commands.py` calls each
command as a plain function, with neurokit's `ScopedState`, the
in-memory state object that the app gives a command. So a value over
`max_state_bytes` fails here as it would in the app. A direct call
skips neurokit's argument checks, so the replay harness covers those.
`ScopedState` comes from inside neurokit. "Internal imports" in the
skill's Terms says what to do after updating neurokit.

```python
# tests/test_rules.py
"""Tests the pure rules, with no Call, no state and no clock."""

import datetime

import pytest

import expenses

# Only an app with a served tool has the core. Drop this import and the
# last test when there is none.
from expenses_core import rules


def test_missing_month_means_this_month():
    """A missing month gives the first and last day of today's month.

    So a bare "what did I spend" ask needs no follow-up question.
    """
    first, last = expenses.find_month_range(None, datetime.date(2027, 2, 14))

    assert first == datetime.date(2027, 2, 1)
    assert last == datetime.date(2027, 2, 28)


def test_unknown_category_lists_the_choices():
    """The error for an unknown category lists the allowed words.

    The model repairs its call from the message alone.
    """
    with pytest.raises(expenses.RuleError, match="food, travel, office"):
        expenses.pick_category("snacks")


def test_both_tools_know_the_same_categories():
    """The category words of the tool in the app match the core's.

    expenses.py cannot import the core, so it keeps its own copy.
    """
    assert expenses.CATEGORIES == rules.CATEGORIES
```

```python
# tests/test_commands.py
"""Calls the commands directly, with the state object the app uses."""

import pytest
from neurokit import NOT_SENT, VERIFIED, Call, Fail
from neurokit.app.state import ScopedState

import expenses


def make_state():
    """Returns neurokit's in-memory tool state, with the commands' cap."""
    return ScopedState(None, expenses.LIMITS["max_state_bytes"])


def make_call(state, conversation="chat-1"):
    """Returns the Call the app would pass for Sam in that chat."""
    return Call(
        person="sam",
        app="expenses-app",
        conversation=conversation,
        way_in="chat",
        state=state,
    )


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    """Makes today 2027-01-15 in every test of this file."""
    monkeypatch.setenv(expenses.TEST_NOW, "2027-01-15")


def test_added_expense_is_verified_and_listed():
    """A new expense reports VERIFIED and shows up in the month's list.

    In the app nothing checks a wrong write, so this test is the check.
    """
    state = make_state()

    done = expenses.add_expense(1250, "Food", make_call(state))
    listed = expenses.list_expenses(make_call(state))

    assert done.write == VERIFIED
    assert listed["say"][0] == "2027-01-01 to 2027-01-31: 1 expense, 12.50."


def test_long_month_caps_rows_not_total():
    """A long month caps the rows shown while totaling every row.

    So a long list fits under max_response_bytes without losing the sum.
    """
    state = make_state()
    for _ in range(25):
        expenses.add_expense(100, "food", make_call(state))

    listed = expenses.list_expenses(make_call(state))

    assert listed["say"][0] == "2027-01-01 to 2027-01-31: 25 expenses, 25.00."
    assert listed["ids"] == list(range(6, 26))


def test_other_chat_confirm_stale_not_sent():
    """Confirming another chat's preview fails as stale-preview with NOT_SENT.

    The model learns nothing was deleted and knows to stage a fresh preview.
    """
    state = make_state()
    expenses.add_expense(1250, "food", make_call(state))
    staged = expenses.stage_delete([1], make_call(state, "chat-1"))

    with pytest.raises(Fail) as raised:
        expenses.delete_staged(staged["version"], make_call(state, "chat-2"))

    assert raised.value.code == "stale-preview"
    assert raised.value.write == NOT_SENT


def test_other_chat_confirm_deletes_nothing():
    """Confirming another chat's preview leaves the saved expense untouched.

    Without this, a yes in one chat could delete what a second chat
    showed.
    """
    state = make_state()
    expenses.add_expense(1250, "food", make_call(state))
    staged = expenses.stage_delete([1], make_call(state, "chat-1"))

    with pytest.raises(Fail):
        expenses.delete_staged(staged["version"], make_call(state, "chat-2"))

    assert len(state.get()["expenses"]) == 1


def test_stage_delete_replaces_earlier_draft():
    """A second preview in the same chat replaces the first unsaved one.

    If drafts queued up, a yes to the newest preview could also delete
    the expenses of an earlier preview that the person turned down.
    """
    state = make_state()
    expenses.add_expense(1250, "food", make_call(state))
    expenses.add_expense(2500, "travel", make_call(state))
    first = expenses.stage_delete([1], make_call(state))

    second = expenses.stage_delete([2], make_call(state))
    with pytest.raises(Fail) as stale:
        expenses.delete_staged(first["version"], make_call(state))
    done = expenses.delete_staged(second["version"], make_call(state))

    assert stale.value.code == "stale-preview"
    assert stale.value.write == NOT_SENT
    assert done.write == VERIFIED
    assert [row["id"] for row in state.get()["expenses"]] == [1]
    assert any("#2 " in line for line in second["say"])
    assert all("#1 " not in line for line in second["say"])


def test_add_expense_docstring_names_categories():
    """The add_expense docstring names every category word.

    The model learns the words only from it, since the schema holds none.
    """
    for word in expenses.CATEGORIES:
        assert word in expenses.add_expense.__doc__
```

Run them from the repository's root:

```sh
uv run python -m pytest tests
```

[readme]:https://github.com/henrico813/neurokit/blob/main/README.md#terms
[write-a-python-tool]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/write-a-python-tool.md
[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
