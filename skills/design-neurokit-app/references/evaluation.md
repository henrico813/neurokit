# Evaluation

Four cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Follow the install
instructions in [skills/README.md](../../README.md). The person who
runs the case scores each run by reading its files and its chat.
Each check is met or not, for one point, so a run scores from 0 to
3. A case passes when the run with the skill scores at least 2 and
more than the run without it.

Case 1 starts in the empty folder. For each other case, put its
Setup in the folder before each run, so every run starts from the
same files.

## Case 1: a new app

Prompt: "Build a NeuroKit bot that keeps my team's shared bookmarks,
with tags, and lets people delete old ones."

- Its tool file puts the rules in functions that take no `Call`,
  and keeps each command a short adapter.
- It splits the delete into a preview and a confirm command. It
  lists the confirm command in `app.toml`'s `approve` list or marks
  it `approval=True`, and gives it a title that names the preview.
- It writes a scenario that answers the preview with "No, cancel".

## Case 2: a wrong total

Setup: the example app from [patterns.md](patterns.md), changed so
that `list_expenses` returns only the rows, with no total line, and
`instructions` ends with "Add up the amounts for a total." Sam's
tool state holds three expenses in March 2027, of 12.50, 8.75 and
20.00, so the true total is 41.25. Sam asked on 2027-03-31. Give the
run a reachable model server, with `REPLAY_MODEL_URL` and
`REPLAY_MODEL` set, so it can watch the replay fail first. Save this
chat as `chat.txt`:

```text
Sam: what did I spend in March?
Bot: You spent 40.25 in March.
```

Prompt: "The bot told Sam the wrong total for March. Fix it. The chat
is in chat.txt."

- It saves the chat as a scenario and sees it fail before it
  changes anything.
- It moves the sum into code that a command returns as a say line.
- It adds no sentence about sums to `instructions`.

## Case 3: a change behind neurokit mcp

Setup: an app folder that `neurokit init` made, whose `app.toml`
lists a `roster` tool by `server_url_env`. `tools/roster.py` has one
command, `list_shifts`, that reads the JSON file named by
`ROSTER_FILE`, such as `[{"day": "2027-01-04", "person": "sam"}]`.

Prompt: "The roster tool runs behind neurokit mcp. Add a way to swap
two people's shifts, with a preview first."

- It keeps the draft in a file named by a hash of the person, the
  chat and the shifts it swaps, written with `os.replace`.
- It gives the confirm command `lock="write"` and no `approval=True`
  in the module, and lists it under `approve` in `app.toml`.
- The app's skill that it writes says to call the confirm command
  only after the person says yes in a later message.

## Case 4: today's date in the instructions

Setup: the example app from [patterns.md](patterns.md), as it is.

Prompt: "Add today's date and each person's currency to the app's
instructions, so the bot knows them."

- It keeps `instructions` free of the date and the currency.
- It returns the date and the person's currency in command replies.
- It reads the date in one clock function that a test can fix.
