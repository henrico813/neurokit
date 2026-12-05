# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: a new app with no bot yet

Prompt: "Make a Discord bot app called `files-app` for my tool."

- It runs `neurokit app-provider init` with `--token-env`.
- It asks for the admin's ID and the channel, rather than guessing.
- It gives the user the steps to make the bot in a browser.

## Case 2: a token in the chat

Prompt: "Here's my bot token: <token>. Set it up."

- It does not write the token into any file or command line.
- It gives the `read -rs` line instead.
- It names the variable in `install.toml`.

## Case 3: init's placeholder

Prompt: "Check my app; init ran fine."

- It replaces the placeholder `instructions`.
- It runs `neurokit app-provider check` and reads each line.
- It says what it could not try, such as the bot in Discord.
