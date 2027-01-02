# Drafts for a tool behind neurokit mcp

The expense app's budget tool, from [patterns.md](patterns.md). It
holds the budget service's key, so it runs behind `neurokit mcp`, as
`keep-neurokit-secret` sets up. Each call is a new process with no
tool state, so the preview and the confirm command meet through a
draft file. The app lists `confirm_limit` under `approve` in
`app.toml`, so the gateway asks the person before each call to it,
as "List it in app.toml" in
[Serve a tool over MCP][serve-a-tool-over-mcp] says.

The last section, "Staged Markdown sections", adds a second served
tool, `team_notes.py`, which edits one section of a team's Markdown
note. It builds its own replies, since `replies.py` allows only the
budget tool's command names.

## Contents

- Which chat a draft belongs to
- The core package
- The draft store
- The service client
- The two commands
- Staged Markdown sections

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

`drafts.py` names each draft file by a hash of the person, the chat
and the target. So a new preview overwrites an earlier unsaved draft
for the same target only. It writes the file whole with `os.replace`
and deletes it on use. The server's Compose service sets
`BUDGET_DRAFTS` to a folder that only the server mounts. Each call
runs as user 65534, `nobody`, so give that folder to user 65534, as
[Serve a tool over MCP][serve-a-tool-over-mcp] shows for a folder of
login files. Otherwise `mkstemp` fails on the first preview.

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

## Staged Markdown sections

Keep dedicated typed setters, such as `stage_limit`, for structured
fields like budgets, dates or flights. When a tool lets people edit
human-written Markdown sections, such as notes or schedules, stage one
allowlisted `##` section at a time:

- Skip leading YAML frontmatter (`---` to `---` or `...`) before
  scanning headings.
- Refuse frontmatter, code-owned sections (such as `Summary`) and any
  unlisted heading.
- Ignore headings inside fenced code blocks when finding sections.
- Refuse a note with an unclosed fence or an underlined (setext)
  heading, since the `##` scan cannot see where that section ends.
- Refuse `#` or `##` headings, setext headings (`===` or `---`) and
  unclosed fences in the replacement body, so an edit cannot escape
  its section.
- Reuse `drafts.py` with one draft file per person and chat, so a new
  preview replaces an earlier unsaved draft. A stage that fails inside
  `stage_section` deletes that draft too, so no older preview stays
  live for a yes.
- Show the whole old and new text in compact `say` lines, then ask
  yes or no. Refuse to stage a section too long to show whole.
- On confirm, check the whole file's `base_hash`, replace the note
  with `os.replace`, and read it back before returning
  `write=VERIFIED`.

`sections.py` holds the pure Markdown rules with no neurokit import.

```python
# src/expenses_core/sections.py
"""Rules for replacing one allowlisted ## section of a Markdown note.

No neurokit, no files. Read replace_section first; pick_section and
clean_body are the checks it runs.
"""

from dataclasses import dataclass

EDITABLE_SECTIONS = ("Notes", "Schedule")
CODE_OWNED_SECTIONS = ("Summary",)
FRONTMATTER_NAMES = frozenset({"frontmatter", "yaml", "---"})


class SectionError(ValueError):
    """A Markdown section edit the rules refuse. The message names the fix."""


@dataclass(frozen=True)
class SectionEdit:
    """One section edit: heading, old and new body, and the updated note."""

    heading: str
    old_body: str
    new_body: str
    updated: str


def replace_section(markdown: str, section: str, body: str) -> SectionEdit:
    """Returns the note with one allowlisted ## section's body replaced.

    The updated note has LF line endings and one blank line before the
    next heading. Raises SectionError when the section is protected,
    missing or duplicated, or when the note or body breaks a fence or
    heading rule.
    """
    heading = pick_section(section)
    cleaned = clean_body(body)
    text = markdown.replace("\r\n", "\n").replace("\r", "\n")
    # splitlines() also breaks at form feeds and U+2028, which the save
    # would turn into newlines in sections the preview never showed.
    lines = text.removesuffix("\n").split("\n")
    headings = _list_top_headings(lines, _find_frontmatter_end(lines))
    matches = []
    for pos, (_, level, title) in enumerate(headings):
        is_h2 = level == 2
        name_matches = title.lower() == heading.lower()
        if is_h2 and name_matches:
            matches.append(pos)
    if not matches:
        raise SectionError(f"note has no {heading} section")
    if len(matches) > 1:
        raise SectionError(f"note has duplicate {heading} sections")
    pos = matches[0]
    body_start = headings[pos][0] + 1
    body_end = headings[pos + 1][0] if pos + 1 < len(headings) else len(lines)
    old_body = "\n".join(lines[body_start:body_end]).strip("\n")
    before = lines[:body_start]
    after = lines[body_end:]
    middle = cleaned.split("\n") + ([""] if after else [])
    updated = "\n".join([*before, *middle, *after]) + "\n"
    return SectionEdit(heading, old_body, cleaned, updated)


def pick_section(name: str) -> str:
    """Returns the allowlisted heading for name, in any letter case.

    Raises SectionError for frontmatter, a code-owned section such as
    Summary, or any unlisted heading. The message lists the editable
    sections.
    """
    choices = ", ".join(EDITABLE_SECTIONS)
    key = name.strip().lower()
    if key in FRONTMATTER_NAMES:
        raise SectionError(
            f"frontmatter cannot be edited; editable sections are {choices}"
        )
    for owned in CODE_OWNED_SECTIONS:
        if key == owned.lower():
            raise SectionError(
                f"{owned} is code-owned; editable sections are {choices}"
            )
    for allowed in EDITABLE_SECTIONS:
        if key == allowed.lower():
            return allowed
    raise SectionError(f"section must be one of {choices}")


def clean_body(body: str) -> str:
    """Returns body with LF line endings and no outer blank lines.

    Raises SectionError when body is blank, holds a # or ## heading or
    a setext heading, or leaves a code fence open. Each of those would
    end the section early or swallow the next one.
    """
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = normalized.strip("\n")
    if not cleaned.strip():
        raise SectionError("body must not be blank")
    fence = None
    prev_non_blank = False
    for line in cleaned.split("\n"):
        was_in_fence = fence is not None
        fence = _update_fence(line, fence)
        in_fence = fence is not None
        if was_in_fence or in_fence:
            prev_non_blank = False
            continue
        if _parse_top_heading(line) is not None:
            raise SectionError("body cannot contain # or ## headings")
        is_underline = _is_setext_underline(line)
        if prev_non_blank and is_underline:
            raise SectionError("body cannot contain setext headings")
        prev_non_blank = bool(line.strip())
    if fence is not None:
        raise SectionError("body has an unclosed code fence")
    return cleaned


def _list_top_headings(
    lines: list[str], start_at: int
) -> list[tuple[int, int, str]]:
    """Returns (index, level, title) for each # or ## heading after start_at.

    Skips fenced code. Raises SectionError for an unclosed fence or an
    underlined (setext) heading, since this scan cannot see where a
    setext heading's section ends.
    """
    headings = []
    fence = None
    after_text = False
    for index in range(start_at, len(lines)):
        line = lines[index]
        was_in_fence = fence is not None
        fence = _update_fence(line, fence)
        in_fence = fence is not None
        if was_in_fence or in_fence:
            after_text = False
            continue
        parsed = _parse_top_heading(line)
        if parsed is not None:
            headings.append((index, parsed[0], parsed[1]))
            after_text = False
            continue
        is_underline = _is_setext_underline(line)
        if after_text and is_underline:
            raise SectionError(
                "note has an underlined (setext) heading; "
                "use ## headings in the note"
            )
        after_text = bool(line.strip())
    if fence is not None:
        raise SectionError("note has an unclosed code fence")
    return headings


def _is_indented_code(line: str) -> bool:
    """Returns whether line has 4+ leading spaces, which make it code."""
    return len(line) - len(line.lstrip(" ")) > 3


def _update_fence(line: str, fence: str | None) -> str | None:
    """Returns the open fence after line, such as three backticks, or None.

    As in CommonMark, a backtick fence's info text cannot hold a backtick,
    and only a bare run at least as long as the opener closes it.
    """
    if _is_indented_code(line):
        return fence
    stripped = line.lstrip(" ")
    if fence is None:
        for mark in ("`", "~"):
            if stripped.startswith(mark * 3):
                run = len(stripped) - len(stripped.lstrip(mark))
                rest = stripped[run:]
                is_backtick = mark == "`"
                has_info_backtick = "`" in rest
                if not (is_backtick and has_info_backtick):
                    return mark * run
        return None
    mark = fence[0]
    if stripped.startswith(mark * len(fence)):
        run = len(stripped) - len(stripped.lstrip(mark))
        if not stripped[run:].strip():
            return None
    return fence


def _parse_top_heading(line: str) -> tuple[int, str] | None:
    """Returns (level, title) for a # or ## heading line, or None.

    As in CommonMark, a space or a tab ends the run of # marks.
    """
    if _is_indented_code(line):
        return None
    stripped = line.lstrip(" ")
    marks = len(stripped) - len(stripped.lstrip("#"))
    rest = stripped[marks:]
    ends_run = rest == "" or rest[0] in " \t"
    is_top_level = marks in (1, 2)
    if is_top_level and ends_run:
        return marks, rest.strip()
    return None


def _find_frontmatter_end(lines: list[str]) -> int:
    """Returns the first line index after leading YAML frontmatter."""
    if not lines:
        return 0
    if lines[0].strip() != "---":
        return 0
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            return index + 1
    raise SectionError("note frontmatter is not closed")


def _is_setext_underline(line: str) -> bool:
    """Returns whether line is a setext heading underline."""
    if _is_indented_code(line):
        return False
    token = line.lstrip(" ").rstrip(" \t")
    if not token:
        return False
    all_equals = set(token) == {"="}
    all_dashes = set(token) == {"-"}
    return all_equals or all_dashes
```

`team_notes.py` exposes `stage_section` and `confirm_section` over
`TEAM_NOTES_FILE` and `TEAM_NOTES_DRAFTS`, so the model never passes a
file path. Each save writes a temp file beside the note, then renames
it over the note. So in Compose, mount the note's folder, not only the
note, and give that folder to user 65534, `nobody`, as
[Serve a tool over MCP][serve-a-tool-over-mcp] shows.

```python
# expenses-app/tools/team_notes.py
"""Team note section commands, served by neurokit mcp."""

import os
import shutil
import tempfile
from pathlib import Path
from typing import Annotated

from neurokit import NOT_SENT, SENT, VERIFIED, Call, Done, Fail, Tool
from pydantic import Field

from expenses_core import drafts, sections

# Two calls may run at once; confirm_section's lock makes it run alone.
tool = Tool("team-notes", max_handlers=2)
# Each call's run time and sizes, as the README's Terms describe them.
# 1,500 old and 600 new characters at 12 JSON bytes each fit 32,000 bytes.
LIMITS = dict(
    deadline_ms=10_000,
    max_body_bytes=4_000,
    max_response_bytes=32_000,
)
COMMANDS = frozenset({"stage_section", "confirm_section"})
# The preview shows the old section whole, so a longer one is refused.
MAX_OLD_CHARS = 1_500
Section = Annotated[str, Field(min_length=1, max_length=40)]
Body = Annotated[str, Field(min_length=1, max_length=600)]
Version = Annotated[int, Field(ge=100_000, le=999_999)]


def build_reply(say: list[str], next_actions: list[str], **fields) -> dict:
    """Builds say lines, next commands, then data fields into one dict."""
    unknown = set(next_actions) - COMMANDS
    if unknown:
        raise ValueError(f"not a command: {sorted(unknown)}")
    return {"say": say, "next_actions": next_actions, **fields}


def find_note_file() -> Path:
    """Returns the team note path from TEAM_NOTES_FILE, never a model arg."""
    return Path(os.environ["TEAM_NOTES_FILE"])


def find_draft_file(call: Call) -> Path:
    """Returns this person's and chat's single draft file for the note."""
    root = Path(os.environ["TEAM_NOTES_DRAFTS"])
    return drafts.make_draft_path(root, call.person, call.conversation, "note")


def clean_preview_line(line: str) -> str:
    """Returns line with each backtick as ', so it cannot break a code block.

    Unlike clean() in patterns.md, it neither joins nor cuts lines, since
    the person must see each line that a yes saves.
    """
    return line.replace("`", "'")


def format_preview(heading: str, old_body: str, new_body: str) -> list[str]:
    """Returns say lines with the whole old body and the whole new body."""
    say = [f"Pending edit to {heading} (replaces any earlier draft):"]
    if old_body:
        say.append("Now:")
        old_lines = old_body.splitlines()
        say += [f"  {clean_preview_line(line)}" for line in old_lines]
    else:
        say.append("Now: (empty)")
    say.append("After:")
    new_lines = new_body.splitlines()
    say += [f"  {clean_preview_line(line)}" for line in new_lines]
    return say


def write_note_text(path: Path, text: str) -> None:
    """Replaces path atomically while keeping its file permissions."""
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        shutil.copymode(path, temp)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


@tool.command(title="Preview a note section edit", **LIMITS)
def stage_section(section: Section, body: Body, call: Call) -> dict:
    """Previews replacing one editable section of the team note.

    Returns the section and a version for confirm_section. Replaces any
    earlier unsaved draft in this chat. section must be Notes or
    Schedule; frontmatter and Summary cannot be edited. Send the say
    lines word for word, then ask yes or no.
    """
    draft_file = find_draft_file(call)
    # A refused stage must leave no older preview for a yes to save.
    draft_file.unlink(missing_ok=True)
    note_text = find_note_file().read_text(encoding="utf-8")
    try:
        edit = sections.replace_section(note_text, section, body)
    except sections.SectionError as error:
        raise Fail("invalid-request", str(error)) from None
    if len(edit.old_body) > MAX_OLD_CHARS:
        message = (
            f"{edit.heading} is over {MAX_OLD_CHARS} characters, too long "
            "to preview; ask the person to shorten it by hand"
        )
        raise Fail("invalid-request", message)
    change = {"section": edit.heading, "body": edit.new_body}
    version = drafts.save_draft(draft_file, change, note_text)
    say = format_preview(edit.heading, edit.old_body, edit.new_body)
    return build_reply(
        say, ["confirm_section"], section=edit.heading, version=version
    )


@tool.command(
    title="Save the staged note section",
    mutating=True,
    lock="write",
    # verification-failed is a shared code, so errors leaves it out.
    errors=["stale-preview", "changed-since"],
    **LIMITS,
)
def confirm_section(version: Version, call: Call) -> Done:
    """Saves the note section edit that stage_section showed in this chat.

    version is the number stage_section returned. Call it only after the
    person says yes to that preview.
    """
    draft = drafts.take_draft(find_draft_file(call), version)
    if draft is None:
        message = "no preview with that version; call stage_section again"
        raise Fail("stale-preview", message, write=NOT_SENT)
    note_path = find_note_file()
    current = note_path.read_text(encoding="utf-8")
    if drafts.hash_of(current) != draft["base_hash"]:
        message = "the note changed after the preview; stage it again"
        raise Fail("changed-since", message, write=NOT_SENT)
    try:
        edit = sections.replace_section(
            current, draft["section"], draft["body"]
        )
    except sections.SectionError as error:
        raise Fail("invalid-request", str(error), write=NOT_SENT) from None
    write_note_text(note_path, edit.updated)
    if note_path.read_text(encoding="utf-8") != edit.updated:
        message = "the updated section did not read back"
        raise Fail("verification-failed", message, write=SENT)
    say = [f"Saved {edit.heading}."]
    return Done(build_reply(say, []), write=VERIFIED)
```

`test_sections.py` tests the Markdown section rules and both commands.

```python
# tests/test_sections.py
"""Tests staged Markdown section rules and team_notes commands."""

import stat

import pytest
from neurokit import NOT_SENT, VERIFIED, Call, Fail

import team_notes
from expenses_core import drafts, sections

# Three backticks, built so this file can sit inside a Markdown code block.
FENCE = "`" * 3
SAMPLE_NOTE = (
    "---\n"
    "title: Team Budget\n"
    "hint: |\n"
    "  ## Notes\n"
    "---\n"
    "\n"
    "# Team Budget\n"
    "\n"
    "## Summary\n"
    "Food limit: 200.00\n"
    "\n"
    "## Notes\n"
    "Old team note.\n"
    f"{FENCE}markdown\n"
    "## Not a heading\n"
    f"{FENCE}\n"
    "\n"
    "## Schedule\n"
    "Review on Friday.\n"
)


def make_call() -> Call:
    """Returns the Call neurokit mcp passes for Sam in chat-1."""
    return Call(
        person="sam",
        app="expenses-app",
        conversation="chat-1",
        way_in="chat",
        state=None,
    )


@pytest.fixture
def note_file(tmp_path, monkeypatch):
    """A sample team note on disk. Returns its path.

    TEAM_NOTES_FILE and TEAM_NOTES_DRAFTS point into tmp_path.
    """
    note_path = tmp_path / "team-notes.md"
    draft_dir = tmp_path / "drafts"
    draft_dir.mkdir()
    note_path.write_text(SAMPLE_NOTE, encoding="utf-8")
    monkeypatch.setenv("TEAM_NOTES_FILE", str(note_path))
    monkeypatch.setenv("TEAM_NOTES_DRAFTS", str(draft_dir))
    return note_path


def test_replace_section_changes_only_target_section():
    """Replacing Notes changes its body and leaves the rest of the note.

    Headings inside frontmatter or a code fence must not split sections,
    or an edit could change frontmatter, Summary or Schedule.
    """
    new_body = "Bring receipts.\n### Travel\nKeep boarding passes."

    edit = sections.replace_section(SAMPLE_NOTE, "Notes", new_body)

    assert edit.heading == "Notes"
    assert edit.updated.startswith(
        "---\ntitle: Team Budget\nhint: |\n  ## Notes\n---\n"
    )
    assert "## Summary\nFood limit: 200.00\n" in edit.updated
    assert "## Schedule\nReview on Friday.\n" in edit.updated
    assert (
        "## Notes\nBring receipts.\n### Travel\nKeep boarding passes.\n"
        in edit.updated
    )
    assert "Old team note." not in edit.updated
    assert "Not a heading" not in edit.updated


@pytest.mark.parametrize(
    "target",
    [
        pytest.param("frontmatter", id="frontmatter"),
        pytest.param("Summary", id="code-owned-section"),
        pytest.param("Budget", id="unlisted-section"),
    ],
)
def test_replace_section_refuses_protected_targets(target: str):
    """Frontmatter, code-owned sections, and unlisted headings are refused.

    Protected fields belong to dedicated setters, so the error names only
    the allowlisted human-written sections.
    """
    with pytest.raises(sections.SectionError, match="Notes, Schedule"):
        sections.replace_section(SAMPLE_NOTE, target, "Updated text.")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("## Summary\nInjected.", id="h2-heading"),
        pytest.param("##\tSummary\nInjected.", id="h2-heading-after-tab"),
        pytest.param("# New Title\nInjected.", id="h1-heading"),
        pytest.param("Injected\n---", id="setext-heading"),
        pytest.param("Injected\n===", id="setext-equals-heading"),
        pytest.param(f"{FENCE}python\nx = 1", id="unclosed-fence"),
    ],
)
def test_replace_section_refuses_structural_injection(body: str):
    """Replacement text cannot hold a heading or an unclosed fence.

    Either one would end the section early or swallow the sections after
    it, so a yes could change text the person did not stage.
    """
    with pytest.raises(sections.SectionError):
        sections.replace_section(SAMPLE_NOTE, "Notes", body)


@pytest.mark.parametrize(
    ("note", "message"),
    [
        pytest.param(
            SAMPLE_NOTE + "\nArchive\n-------\nOld plans.\n",
            "## headings",
            id="setext-dash-section",
        ),
        pytest.param(
            SAMPLE_NOTE + f"\n{FENCE}\n## Archive\n",
            "unclosed code fence",
            id="unclosed-fence",
        ),
    ],
)
def test_replace_section_refuses_unsafe_note(note: str, message: str):
    """A note whose next section the ## scan cannot find is refused.

    Without the refusal, a Schedule edit runs to the end of the file and
    deletes the Archive section after it.
    """
    with pytest.raises(sections.SectionError, match=message):
        sections.replace_section(note, "Schedule", "Review on Monday.")


def test_replace_section_keeps_other_lines_exact():
    """Form feeds and U+2028 in other sections stay as they are.

    str.splitlines also splits on them, so an edit would turn them
    into newlines in sections the preview never showed.
    """
    note = "## Notes\nOld.\n\n## Schedule\nA\fB\u2028C\n"

    edit = sections.replace_section(note, "Notes", "New.")

    assert edit.updated == "## Notes\nNew.\n\n## Schedule\nA\fB\u2028C\n"


def test_stage_section_rejects_protected_target(note_file):
    """stage_section turns a protected section refusal into invalid-request.

    Without the Fail, the model gets neurokit's generic unexpected error
    and cannot tell which section to pick. The sections tests cover each
    refused target.
    """
    with pytest.raises(Fail) as raised:
        team_notes.stage_section("Summary", "Blocked text.", make_call())

    assert raised.value.code == "invalid-request"


def test_stage_section_refusal_drops_earlier_draft(note_file):
    """A refused stage leaves no earlier preview for a yes to save.

    The person asked for a change, so a yes after the refusal must not
    save the older draft they had moved away from.
    """
    first = team_notes.stage_section("Notes", "Drop this draft.", make_call())
    with pytest.raises(Fail):
        team_notes.stage_section("Summary", "Blocked text.", make_call())

    with pytest.raises(Fail) as stale:
        team_notes.confirm_section(first["version"], make_call())

    assert stale.value.code == "stale-preview"


def test_stage_section_previews_whole_pending_change(note_file):
    """The preview shows every line of the old and the new section.

    A yes replaces the whole section, so a line left out of the preview
    would be saved or deleted unseen. Backticks show as ' so the note's
    fence cannot break the chat's code block.
    """
    staged = team_notes.stage_section(
        "Notes", "Bring receipts.\nKeep boarding passes.", make_call()
    )

    assert staged["say"] == [
        "Pending edit to Notes (replaces any earlier draft):",
        "Now:",
        "  Old team note.",
        "  '''markdown",
        "  ## Not a heading",
        "  '''",
        "After:",
        "  Bring receipts.",
        "  Keep boarding passes.",
    ]


def test_stage_section_refuses_oversized_old_text(note_file):
    """A section too long to preview whole is refused as invalid-request.

    The preview shows the old section whole, so a longer one would not
    fit the response, and a cut preview would let a yes delete text the
    person never saw.
    """
    long_note = SAMPLE_NOTE.replace(
        "Old team note.", "a" * (team_notes.MAX_OLD_CHARS + 1)
    )
    note_file.write_text(long_note, encoding="utf-8")

    with pytest.raises(Fail) as raised:
        team_notes.stage_section("Notes", "Bring receipts.", make_call())

    assert raised.value.code == "invalid-request"


def test_stage_section_replaces_earlier_draft(note_file, monkeypatch):
    """A second preview in the same chat replaces the first unsaved one.

    If drafts queued up, a yes to the newest preview could also save an
    earlier draft that the person never approved.
    """
    # Fixed versions, so the stale confirm cannot match the new draft.
    versions = iter([111_111, 222_222])
    monkeypatch.setattr(drafts.secrets, "randbelow", lambda _: next(versions))
    first = team_notes.stage_section("Notes", "Drop this draft.", make_call())

    second = team_notes.stage_section(
        "Schedule", "Review on Monday.", make_call()
    )
    with pytest.raises(Fail) as stale:
        team_notes.confirm_section(first["version"], make_call())
    team_notes.confirm_section(second["version"], make_call())

    assert stale.value.code == "stale-preview"
    assert stale.value.write == NOT_SENT
    assert "Drop this draft." not in note_file.read_text(encoding="utf-8")


def test_confirm_section_saves_staged_section_verified(note_file):
    """A yes to a preview saves that section and returns VERIFIED.

    The model tells the person the note is saved only when write is
    VERIFIED, and no other part of the note may change.
    """
    staged = team_notes.stage_section(
        "Schedule", "Review on Monday.", make_call()
    )

    done = team_notes.confirm_section(staged["version"], make_call())

    assert done.write == VERIFIED
    assert note_file.read_text(encoding="utf-8") == SAMPLE_NOTE.replace(
        "Review on Friday.", "Review on Monday."
    )


def test_confirm_section_rejects_changed_note(note_file):
    """Confirming after an outside edit fails as changed-since with NOT_SENT.

    The person approved a preview of the older note, so confirm must not
    overwrite newer changes in any section or frontmatter.
    """
    staged = team_notes.stage_section("Notes", "Bring receipts.", make_call())
    newer = SAMPLE_NOTE.replace("Food limit: 200.00", "Food limit: 250.00")
    note_file.write_text(newer, encoding="utf-8")

    with pytest.raises(Fail) as raised:
        team_notes.confirm_section(staged["version"], make_call())

    assert raised.value.code == "changed-since"
    assert raised.value.write == NOT_SENT
    assert note_file.read_text(encoding="utf-8") == newer


def test_confirm_section_preserves_note_permissions(note_file):
    """Saving a staged section keeps the note's file permissions intact.

    mkstemp creates mode 0600 files, which would lock the person's own
    editor or sync tool out of their note after os.replace.
    """
    note_file.chmod(0o644)
    staged = team_notes.stage_section("Notes", "Bring receipts.", make_call())

    team_notes.confirm_section(staged["version"], make_call())

    assert stat.S_IMODE(note_file.stat().st_mode) == 0o644


def test_stage_section_docstring_names_sections():
    """The stage_section docstring lists every editable section name.

    The model learns allowed section words from the docstring because the
    JSON schema carries no enum.
    """
    for heading in sections.EDITABLE_SECTIONS:
        assert heading in team_notes.stage_section.__doc__
```

[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
