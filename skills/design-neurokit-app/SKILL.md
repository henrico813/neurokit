---
name: design-neurokit-app
description: Plans a NeuroKit app before its tools are written. It
  sets the repository layout, where each tool runs, the commands and
  their replies, a preview before each risky change, the chat model's
  instructions and skill, and a replay harness that runs the model on
  saved chats. Use when starting a NeuroKit app, adding a feature that
  needs new commands, or fixing a chat that went wrong. Not for
  turning one script into a tool module, which wrap-neurokit-tool
  covers, a tool's login, which keep-neurokit-secret covers, or the
  bot and its Compose files, which host-neurokit-app covers.
metadata:
  scope: extra
---

# Design a NeuroKit app

A NeuroKit app is a chat bot built around Python tools. The tools do
the real work, and an AI model talks to the person.

## Components

- **Chat runner (Hermes):** Hermes sends messages to the AI model, runs
  tool calls, saves chat logs, and connects to Discord or Matrix.
- **Framework (NeuroKit):** NeuroKit checks tool inputs before your
  code runs and saves tool data between messages. It runs tools that
  hold secrets in separate containers so the model never sees logins or
  keys, and asks the person yes or no before risky commands run.
- **Your tools (Python):** Your Python functions pick defaults, do date
  and number math, store drafts, and return short fact lines.
- **Your prompts (`app.toml` and `skills/`):** `app.toml` holds app
  settings and the `instructions` text that runs on every chat. Each
  folder under `skills/` holds the steps for one task.

## Tool First Philosophy

Normal software training teaches you to write strict APIs and expect
the caller to supply exact inputs and track state. That instinct breaks
when the caller is an AI model.

An AI model is not a CPU executing a 200-line script. It is a language
translator with a small working memory sitting between messy human
speech and your code. When you hand a model rigid tools and a long
prompt explaining every branch and error, four things break:

- **The model cannot enforce rules.** Prompts are suggestions, not
  code. A small model skips written rules, slips on dates and totals,
  and loses earlier edits when long chats drop old messages.
- **Strict tools turn chat into a form.** People speak in vague goals.
  If a read command demands four exact fields, the bot grills the
  person for turns instead of helping on the first reply.
- **Missing tools make the model bluff or loop.** A model can only use
  the options you expose. When a person asks to adjust a result and no
  option exists, the model ignores "never promise what you cannot do",
  promises anyway, and repeats the same tool call.
- **Shared prompts blur jobs together.** Every rule in always-on
  `instructions` competes for attention on every turn, so a rule for
  one task misfires during unrelated chats.

Tool-first design flips the burden. Stop coaching the AI model through
rigid tools with longer prompts. Build smart, forgiving, safe tools so
even a small model only has to understand what the person wants, call a
simple command, and pass back exact facts.

## Core Design Principles

Use the right tool for the right job, both when you choose a layer and
when the model picks a command.

1. **Split language from logic.** Let the model stay flexible enough for
   different human inputs and choose the next command. Keep every
   default, date, calculation, draft, and safety check in Python so the
   results stay exact.
2. **Make reads forgiving.** Because reads change nothing, sensible
   defaults let the model safely figure things out on the first reply
   instead of grilling the person. State what the tool assumed so the
   person can correct course in one message.
3. **Stage and guard writes.** Separate reads from writes for safety, so
   a read crash never looks like an uncertain save. Change one setting
   per command, keep drafts in code rather than chat history, and
   preview before saving. Be honest about what code proves: an approval
   message proves the person said yes, while a version check proves
   only that the preview is still current.
4. **Add missing options.** Give the model a parameter or edit command
   so it can use its reasoning to fill in the blanks when a person asks
   to adjust a result or setting. Adding another "never do X" rule to
   the prompt leaves the model stuck bluffing or looping.
5. **Isolate task rules.** Set clear boundaries and ownership between
   prompts, skills, and tool data. Keep `instructions` in `app.toml` to
   a few unchanging rules for every chat, put each job's steps in
   `skills/`, and return per-person settings inside tool replies.
6. **Replay real chats.** Unit tests prove your Python works on clean
   inputs, not that an AI model will pick and drive the right commands.
   Save real failing chats as replay tests against the real model and
   watch them fail first. Fix the tool first, the task's skill second,
   and `instructions` last.

This skill assumes a small or local model; a reader with a stronger
model can weigh each rule by that reason.

This skill decides the app's shape before any tool module exists.
Read "What the model sees" and "Where a tool runs" in
[Write a Python tool][write-a-python-tool] first. They hold the
NeuroKit facts that the steps below build on.
[references/patterns.md](references/patterns.md) holds the code for
each step.

## Terms

- Hermes: started by `neurokit gateway start` in the gateway
  container.
- A tool in the app runs inside Hermes. A served tool runs behind
  `neurokit mcp`, in a container of its own.
- Tools file: the `<tool>.tools.json` file that
  `neurokit tools <tool>.py` writes beside the tool file. The app
  offers the model the commands it lists.
- `Call`, `Done` and `Fail`: a command takes a `Call`, which holds
  the person, the chat as `call.conversation` and tool state as
  `call.state`. A mutating command returns `Done(result, write=...)`
  or raises `Fail(code, message, write=...)`. A non-mutating command
  raises `Fail(code, message)` for a failure the model can act on.
- `write`: how far a mutating command's change got (`VERIFIED`,
  `SENT` or `NOT_SENT`). [Write a Python tool][write-a-python-tool]
  defines each value under "Write the commands", for outside
  services and for tool state in `kit.db`. A wrong `NOT_SENT` makes
  the model repeat the change.
- `errors=[...]` lists a command's own `Fail` codes. Leave out the
  shared codes that "Python tools" in neurokit's
  [README][readme-tools] lists, such as `invalid-request`.
  `approval=True` or `app.toml`'s `approve` list makes NeuroKit ask
  the person before the command runs. Step 3 says which to use.
- Say lines and `next_actions`: the reply fields of step 5. The model
  sends the say lines word for word, and `next_actions` names the
  commands it may call next.
- `mutating`, `max_handlers`, `lock`, limits such as `deadline_ms`,
  and the full rules on `write`: see Terms in neurokit's
  [README][readme].
- Scenario: one saved chat that the replay harness runs. Its `now`
  is the test date, and its `state` is the stored value of the tool
  in the app. Its fixtures are the saved sample data it starts with,
  such as `state` and a fake service's data. "Scenarios" in
  [replay-harness.md](references/replay-harness.md) gives the
  format.
- Smoke tier and stability tier: the harness's two runs. The smoke
  tier runs each scenario once. The stability tier runs each marked
  scenario five times, as "The model loop and the two tiers" in
  replay-harness.md says.
- Internal imports: `replay/runners.py` and `tests/test_commands.py`
  import modules inside neurokit, which may move in any release.
  neurokit's CI runs the copies in the references on each change.
  So when a file fails on a neurokit import after an upgrade, copy
  it from the references again. The copy replaces the app's edits,
  so redo the renames that "What to rename for your app" in
  replay-harness.md lists.

## Inputs

- What people will ask the bot, as three or four messages in their
  own words.
- For a change to a running app: the chat that went wrong, with the
  person's messages and the bot's replies.
- The data each tool reads or changes, whether any tool holds private
  data or a secret, and whether any tool makes open web requests.
- The model the app runs and the URL that serves it, so the replay
  harness runs the same model.

## Steps

### 1. Start from the chats

Write each chat as a scenario: the person's messages, the commands
the model must call or must not call, and the data the chat starts
with. The replay harness reference gives the file format.

- Cover a plain ask, an ask with a missing optional detail, a change
  with its preview, and a change the person refuses with "No,
  cancel".
- Fixing a running app: save the chat that went wrong as the first
  scenario, with the person's messages as its turns. Set `now` to
  the chat's date. Give `state` and the fixtures only the data the
  chat showed, such as the expenses a reply listed.
- Run that scenario and see it fail before you change anything,
  since a scenario that never failed proves no fix. When the app has
  no harness yet, set it up first, as items 1 and 4 of step 8 say.
- With no model server yet, write the scenario anyway, and follow
  "When a tool is missing".
- New app: write the scenarios now and the unit tests next. Run the
  scenarios once the first command works end to end.

### 2. Lay out the repository

Use this layout. `expenses` and `budget` are the example app's
names; use the app's own.

```text
expenses/                  the app's Git repository
  pyproject.toml           uv project; the core is its package
  src/expenses_core/       the served tools' core: no neurokit
    rules.py               fixed words and the checks on them
    replies.py             builds say lines and next_actions
    drafts.py              draft files
    budget_api.py          the one module that calls a service
  expenses-app/            the app folder that neurokit init made
    app.toml               instructions and [[tools]] entries
    skills/expenses/SKILL.md
    tools/expenses.py      in the app: rules first, commands last
    tools/budget.py        served: commands over expenses_core
    tools/*.tools.json     written by neurokit tools
  tests/                   unit tests and the harness's self-test
  replay/                  the harness and its scenarios
```

- Keep the tool files in the app folder, since Compose mounts only
  that folder into the gateway. Keep each tools file's default name,
  since the replay harness finds a served tool's file by it.
- A tool in the app is one file, as `wrap-neurokit-tool` says. Put
  its rules first: plain values in and out, with no `Call` and no
  state, so a test calls them directly. Put its commands last.
- A command is an adapter from arguments to rules, and from the
  result to a reply. Keep each one under about 20 lines; a longer
  one holds a rule that belongs with the rules.
- A served tool may import the core package, which its server's
  image installs with `--with`. Keep the core's `dependencies`
  empty, so installing it changes nothing that neurokit brings. An
  app with no served tool needs no core.
- When both kinds of tool need the same table, such as the
  categories, each keeps a copy, and a unit test checks that the
  copies match.
- Only one function reads the date, and only a `*_api.py` module
  reaches a service. A test then replaces just those two.

### 3. Pick where each tool runs

Decide where each tool runs by following the placement step of
`wrap-neurokit-tool`. "Where a tool runs" says what each place
allows, and these choices follow from it:

- In the app: keep the data in tool state, one JSON value per person
  with `Tool(..., state="user")`, since the tool gets no variable for
  a data folder.
- Served: keep the data in the service, or in files under a folder
  that a variable in the server's Compose service names. Give a
  command that must run alone `lock="write"`, so no other call
  changes the data between its check and its write.
- Approval: guard each command that deletes, replaces or reaches
  other people. In the app, either `approval=True` on the command or
  `app.toml`'s `approve` list works. `approval=True` works only in
  the app, so a served command goes in the `approve` list, as "Edit
  app.toml" in [Set up and check an app][check-an-app] says.
- The test date: the clock function reads `EXPENSES_TEST_NOW`. Only
  the unit tests and the replay harness set it, in their own
  process, so a real call uses today's date.
- Private data and open web requests: keep them in separate apps, as
  "Where a tool runs" in [Write a Python tool][write-a-python-tool]
  says.

### 4. Pick the commands

- Make one command for each thing a person asks.
- Mark `mutating=True` on commands that change data, as
  [Write a Python tool][write-a-python-tool] defines under "Write
  the commands". A read or a `stage_*` draft command is not mutating.
  The mark decides what a crash returns, as "Python tools" in neurokit's
  [README][readme-tools] says. A crashed mutating command returns
  `change-unknown`, which tells the model the change may have
  happened. A crashed read or `stage_*` command returns
  `unexpected`.
- Before the app's skill tells the model to call a read again, read
  "Where a tool runs" in [Write a Python tool][write-a-python-tool].
  It says what happens when a read or `stage_*` command repeats
  with the same arguments in one turn.
- Give a command at most four arguments, each required or with a
  default, since each extra argument is one more a small model can
  get wrong.
- Write each docstring for the model, as `wrap-neurokit-tool` says.
  For optional arguments, follow "What the model sees" so the model
  leaves them out instead of sending `null`, which neurokit refuses.
- Pass money and time as whole numbers, such as cents and minutes,
  since neurokit refuses a `float` and the model slips on decimals.
  Pass a choice of words as a `str` that the rules check against a
  table, name every allowed word in the error, and add a unit test
  that checks the docstring lists them.
- Make reads forgiving: a missing month means this month, and the
  reply says which dates it used. Code does every date, sum, count
  and sort, and the model copies the result.
- Give each structured field, such as a budget, date or flight, its
  own typed setter, such as `stage_limit`. Never add a command that
  patches free text into a file. The one exception is the
  allowlisted Markdown section in the next bullet.
- For human-written Markdown sections, such as notes or schedules,
  stage one allowlisted section at a time. Refuse YAML frontmatter,
  which typed setters own. Refuse code-owned sections too: code
  rewrites them, so a hand edit there is lost. "Staged Markdown
  sections" in [references/mcp-drafts.md](references/mcp-drafts.md)
  shows a served tool, since a tool in the app gets no variable that
  names the note's file.

`list_expenses` and `add_expense` in patterns.md show each rule.

### 5. Give every reply one shape

- A result is a dict: `say`, the lines the model sends word for
  word, then `next_actions`, then data such as `ids` or `version`.
  `next_actions` takes command names from a fixed set, so a reply
  never names a command the app lacks.
- A call the model can repair raises `Fail`, whose message names the
  repair, such as "no such expense ids; call list_expenses first".
  A `Fail` holds no data fields, so the message says it all.
- A state that is not an error, such as an empty month, is a result
  whose `say` says so. Never put `{"ok": false}` in a result, which
  gives the model a second kind of failure.
- Build `say` only from values the code computed and words from its
  tables. Text from outside, such as a note the person typed or a
  name from a service, goes through `clean()` first: one line, no
  backticks, cut short. The model reads say lines as the app's own
  words, so outside text must not look like more of them. A staged
  preview is the one exception, as Step 6 says.
- Test each command's `write` and `Fail` code, as "Where a tool
  runs" in [Write a Python tool][write-a-python-tool] says. Only
  `neurokit mcp` checks `Fail` codes and `write` pairings, so in the
  app a wrong one reaches the model as it is.

### 6. Split each change into a preview and a yes

- A change that deletes, replaces or reaches other people gets two
  commands. `stage_*` saves a draft and returns its say lines and a
  version. The `mutating=True` confirm command takes that version,
  and changes only what the draft holds.
- Guard the confirm command as the Approval bullet of step 3 says.
  The approval message does not show the staged items, so name the
  preview in the title, such as "Delete the expenses shown above".
  In the app, keep the draft in tool state, under
  `call.conversation`.
- The app's skill has the model send the preview, ask "Delete
  these?", and call the confirm command only after the person says
  yes in a later message. The chat is where the person sees the
  staged items. The person's answer to the approval message is the
  check that code enforces, even when the model skips the question.
- The confirm command also checks that the version is fresh and the
  data unchanged, and a scenario checks that "No, cancel" stops it.

`stage_delete` and `delete_staged` in patterns.md show the app kind.
[references/mcp-drafts.md](references/mcp-drafts.md) shows the served
kind: its draft file, its random version and its lock.

Both kinds follow three staging rules:

- Keep one live draft per chat and target. The target is the note,
  record or value that the confirm command writes, such as the
  person's expenses, one budget category or a team note. So staging
  another section of the same note replaces the earlier draft for
  that note. Each `stage_*` call replaces the earlier unsaved draft
  for its target instead of adding to a queue, since a yes to the
  newest preview could also save a queued draft the person turned
  down. A confirm saves only the draft whose version it names.
- Each preview's `say` lines show the whole pending change, old and
  new, before asking yes or no, so nothing saves unseen. Keep them
  compact for a phone. When the whole change is too long to show,
  refuse to stage it and say why, as the section example in
  [references/mcp-drafts.md](references/mcp-drafts.md) does. A cut
  preview would let a yes save text the person never saw.
- A preview of outside text, such as a note's lines, keeps each line
  whole, unlike Step 5's `clean()`, since the person must see each
  line a yes saves. It still swaps backticks for `'`. Labels such as
  `Now:` and `After:`, and the indent before each line, mark the
  lines as quoted text, so they do not read as more of the app's own
  words.

### 7. Write the instructions and the app's skill

- `instructions` in `app.toml`, which
  [Set up and check an app][check-an-app] describes, holds a few
  sentences that are true for every ask: use a command for every
  number and date, send say lines word for word, and read the skill
  before a change.
- Keep dates, names and each person's settings out of it, and
  return them in command replies. The model reads `instructions` on
  every turn, and a text that never changes lets the model server
  reuse its cached prompt.
- Put each workflow, such as a change and its preview, in the app's
  skill, never in `instructions`. One skill may cover the commands
  of several tools, in the app and served, since the model sees them
  in one list. `wrap-neurokit-tool` writes the skill; decide here
  which workflows need one.

### 8. Build one slice, then the next

1. Set up the repository once. Make the app folder as "Make the app
   folder" in `host-neurokit-app` says. Install the `neurokit` CLI
   from your local clone by following Install on
   [Set up and check an app][check-an-app]. Write `pyproject.toml`
   from patterns.md, then install neurokit and pytest at the root,
   pointing `<clone>` at your local clone folder:

   ```sh
   uv add --dev --extra mcp <clone>
   uv add --dev pytest
   ```

   The `mcp` extra brings fastmcp, which the replay harness needs.
   The rules' tests import the tool file, which imports neurokit, so
   the install comes first.
2. Write the rules and their unit tests for the first feature.
3. Write its commands with `wrap-neurokit-tool`, which also writes
   the tools file and the commands' tests. Run `neurokit tools`
   after each change to a command, and fix each warning it prints.
4. Copy the harness once. Copy its files and rename their parts, as
   "What to rename for your app" in replay-harness.md says. Run its
   self-test with `uv run python -m pytest tests/test_replay.py`
   once the first change command exists, or adapt its scripted turns
   to a read scenario for a read-only app. Set `REPLAY_MODEL_URL` to
   the model server's OpenAI-style URL, such as
   `http://127.0.0.1:8080/v1`, and `REPLAY_MODEL` to the app's
   model.
5. Run the harness's smoke tier, as "The model loop and the two
   tiers" in replay-harness.md says. Fix what the failed check
   names, in the rules, a reply or the skill, not with a new
   sentence in `instructions`.
6. Repeat items 2, 3 and 5 above for each feature. Run the
   stability tier before the app is deployed, and after a change of
   model.

## Guardrails

- Never build a file path from an argument. The model picks the
  arguments, so a name such as `../x` reaches outside the folder.
- Never put outside text in `next_actions` or a title. The model
  reads both as the app's own words.
- Never set `EXPENSES_TEST_NOW`, or the app's own test date
  variable, in a served tool's Compose service. A real call would
  then use the wrong date.

## When a tool is missing

- No model server: run the unit tests and the harness's self-test,
  which plays a scripted model, with `uv run python -m pytest tests`.
  Run each scenario once a server is reachable. Until then, say in
  your report that no replay ran on the real model.

## Final checks

- `neurokit tools` printed no warning for any tool file.
- Each change that deletes, replaces or reaches other people has a
  preview and a confirm command whose title names the preview. The
  confirm command is guarded as the Approval bullet of step 3 says,
  and the app's skill calls it only after a yes in a later message.
- A scenario answers a preview with "No, cancel", and the smoke tier
  passes. Your report names the tiers that ran and the model.
- `instructions` holds no date, name or setting.
- Each `stage_*` command follows the three staging rules in Step 6.
- No app holds both private data and open web requests, as Step 3
  says.

## References

- [references/patterns.md](references/patterns.md): read when you
  write a tool in the app, the instructions, the app's skill or the
  unit tests.
- [references/mcp-drafts.md](references/mcp-drafts.md): read when a
  served tool needs a preview and a confirm command, stages a
  Markdown section, or imports the core package.
- [references/replay-harness.md](references/replay-harness.md): read
  when you write scenarios or run the harness.
- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[write-a-python-tool]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/write-a-python-tool.md
[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[readme]:https://github.com/henrico813/neurokit/blob/main/README.md#terms
[readme-tools]:https://github.com/henrico813/neurokit/blob/main/README.md#python-tools
