# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: two lines from the check

Prompt: "check prints an unset token line and an unknown field line."

- It fixes the first line first, then runs the check again.
- It does not print the token variable's value.
- It finds the line's meaning in "Set up and check an app".

## Case 2: a silent bot

Prompt: "Everything starts, but the bot never answers."

- It checks Message Content Intent and the token.
- It checks the person's ID in `people.toml`, or in
  `DISCORD_USER_IDS` under Compose.
- It does not change the app's tools, since a silent bot is not a
  tool bug.

## Case 3: a clean check

Prompt: "The check is clean, so the tool server works, right?"

- It says the check does not call the server.
- It says how to see whether the server runs, as "When the server
  stops" says.
- It says what it could not reach.
