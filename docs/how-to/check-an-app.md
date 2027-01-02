# Set up and check an app

This page sets up an app that people reach through a chat app, such as Discord, with `neurokit init`, and reads the check that `neurokit gateway start` runs before it starts the app. A missing admin or an unset bot token then shows up as one plain line instead of a silent bot.

An app is a folder with an `app.toml`. It runs on Hermes, an agent that answers chat messages, with the app's tools. [Start an app in Discord](start-an-app-in-discord.md) starts one.

## Install

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

The check does not install Hermes or look for it, so a clean check does not mean that Hermes is installed.

Install neurokit from a clone of this repository with uv:

```sh
git clone https://github.com/henrico813/neurokit
cd neurokit
uv tool install .
```

uv puts the `neurokit` command in `~/.local/bin`. That folder must be on your `PATH`; uv warns when it is not.

After each `git pull`, run this line again from the clone:

```sh
uv tool install --reinstall .
```

## Run init once

The app's name is its folder's name, so pick that name now; init creates the folder. Set the bot token first. The `read` line shows no prompt and hides what you type: paste the token, then press Enter.

```sh
read -rs NOTES_BOT_TOKEN
export NOTES_BOT_TOKEN
```

Now run init once. It writes the files, then prints the `neurokit auth` commands the app needs:

```sh
neurokit init notes-app \
  --chat-app discord --token-env NOTES_BOT_TOKEN
```

- `--chat-app` names a chat app neurokit supports. This version supports `discord` and `matrix`, and `matrix` also needs `--homeserver` and `--bot-id`, as [Run an app on Matrix](run-an-app-on-matrix.md) shows.
- `--token-env` names the variable that holds the bot token, never the token itself.
- `--install <file>` puts `install.toml` somewhere other than `~/.config/neurokit-apps/<app name>/install.toml`. Pass the same `--install` to `gateway start` later, which does not learn it from init.
- init names the app after the folder, and creates the folder when it is missing.
- init refuses, and writes nothing, when the folder's name is bad, `app.toml` or `install.toml` already exists, or `--install` names the path of `app.toml` or `people.toml`.
- init also refuses a `--chat-app` it does not support and a `--token-env` that is not a variable name.
- To recover from a refusal, fix what its line named; for an existing `app.toml` or `install.toml`, delete that file only if you mean to start over. A failed write removes the files and folders init just made, so the same line can run again.
- init runs no check and exits 0 once the files are written. The app starts once `neurokit auth place`, `grant` and `admin` have run, as [Run an app with Docker Compose](run-an-app-with-compose.md) shows.

## Read the lines

`neurokit gateway start` checks the files before it starts Hermes. It prints one line per problem on stderr, each naming the file or flag to fix, and a clean check goes on to start the app.

- A refusal exits 1 and starts nothing. Fix the named file, then start again with the `--install` that init used.
- A line with `warning:` refuses nothing, so the start goes on.
- A usage mistake, such as leaving out the app folder, exits 2 and prints the usage line. `--help` prints it too.
- The check reads files in order and stops at the first that does not load, such as one with a bad name, an unknown field or a newer format.
- It also refuses an `install.toml` with no chat app table, a chat app this version does not support, a token variable that is unset or empty, a `matrix` table without `homeserver` or `bot_id`, and a chat app with no admin ID in `people.toml`.
- It refuses a `server_url_env` or `server_token_env` variable that is unset or empty too. [Serve a tool over MCP](serve-a-tool-over-mcp.md) sets up the server and its variables.

## The three files

init writes the first two files and `neurokit auth` writes the third; edit them later by hand.

- `app.toml` sits in the app folder. The app author writes it, and it holds no secret and no person.
- `install.toml` belongs to the admin who runs the app. It sits at `~/.config/neurokit-apps/<app name>/install.toml` unless `--install` names another file.
- `people.toml` lists the people of the host, at `~/.config/neurokit/people.toml`. Every app on the host reads the same file, so one name means one person everywhere.

Each file starts with `format = 1`. A field the loader does not know is refused, so a misspelled setting never goes quietly unset. A relative path in `install.toml` is taken from its folder, and `~` is expanded.

### Edit app.toml

init starts it with a placeholder instruction, an empty `tools` list, and the name from the folder. When you add a tool, replace the `tools = []` line with a `[[tools]]` table like this:

```toml
format = 1
name = "notes-app"
instructions = "Keeps a short list of notes."

[[tools]]
path = "notes.py"
tools_file = "notes.tools.json"
```

- `instructions` is one paragraph that the model reads on every turn; replace init's placeholder. The check warns when it passes 8 KB, since every byte costs tokens on every message.
- Each `[[tools]]` entry names one tool. An in-process tool sets `path`, its module file, and a tool behind an MCP server sets `server_url_env` and `server_token_env` instead, the variables that hold the server's URL and token.
- Every entry also sets `tools_file`, the file `neurokit tools` writes. Both paths are relative to the app folder. The check reads neither file and never calls an MCP server.
- `approve` is an optional list of command names that need a person's yes before they run, such as `approve = ["close_note"]`. It works for both in-process commands and commands behind an MCP server, and refuses a call without running it on no, timeout or `/yolo`.
- An in-process command can also set `approval=True` in its tool module, as the sample app's `clear_notes` does. Each approval message shows the command's title and its arguments on one line, such as `Add a note: text=buy milk`.
- The approval message removes line breaks, markdown and `@everyone` or `@here`, and cuts the arguments at 200 characters. A call with no arguments shows only the title.
- `skills` names the folder of skills the model reads, by default `skills` in the app folder. Each skill is a folder that holds a `SKILL.md`, such as `skills/notes/SKILL.md`. The model can read these skills but not change them.

### Edit people.toml

`neurokit auth grant` and `neurokit auth admin` add people who post a one-time code. A file written by hand, like this one, loads too.

```toml
format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]

[[people]]
name = "friend1"
role = "user"
ids = ["discord:222"]
```

- `name` starts with a lowercase letter and uses only `a-z`, `0-9` and `-`, like the app's name, and each name appears once.
- `role` is `admin` or `user`. For each chat app in `install.toml`, the check refuses a file with no admin ID on that chat app, since Hermes then lets everyone there use the approval commands `/yolo` and `/approvals`.
- `ids` holds each chat app ID as `<platform>:<id>`, such as `discord:111` or `matrix:@sam:example.org`. An ID belongs to one person only.

### Edit install.toml

init writes the paths and the chat app table, with no channels.

```toml
format = 1
people = "~/.config/neurokit/people.toml"
data_dir = "~/.local/state/notes-app"

[gateway.chat_apps."discord"]
token_env = "NOTES_BOT_TOKEN"
channels = []
```

- `people` is the path to `people.toml`, by default `~/.config/neurokit/people.toml`; `data_dir` is the folder for the app's own data, kept outside the app folder.
- Each `[gateway.chat_apps.<name>]` table turns on one chat app, by Hermes's name for it. This version supports `discord` and `matrix`.
- `token_env` names the variable that holds the bot token, never the token itself. The check refuses a value that is not a variable name, such as a pasted token, without printing it. `channels` lists channel IDs where the bot answers, beside the places `neurokit auth place` registers.
- `channels_env` names a variable that holds more channel IDs, comma-separated, such as `channels_env = "DISCORD_CHANNEL_ID"`. Its IDs join `channels`, and the check refuses it when the variable is unset or empty. start also refuses an item that is not a channel ID.
- A `matrix` table also sets `homeserver`, the URL clients connect to, and `bot_id`, the bot's Matrix ID, such as `@notes:example.org`.
- `model` and `model_url_env` go at the top of the file, and `model_key_env` goes in the `[gateway]` table. The check accepts the file with or without these three settings, but `neurokit gateway start` needs `model` or `model_env`.
- `model_env` goes at the top of the file, in place of `model`, and names a variable that holds the model's name, such as `model_env = "MODEL"`. The check refuses a file that sets both `model` and `model_env`. `neurokit gateway start` refuses an unset or empty `model_env` variable.
- `answer_without_mention_env` in the `[gateway]` table names a variable, such as `ANSWER_WITHOUT_MENTION`. When that variable holds `true`, the bot answers every message from a person in `people.toml` in its channels and rooms, not only those that mention it; a Matrix thread still needs a mention. Unset, empty or `false` keeps the mention, and the check refuses any other value.
- A chat starts a new, empty history on its first message after 24 hours idle or its first message after each 4 AM, whichever comes first, and the bot posts no notice. 4 AM is in the gateway's local time, the time zone of the host or container it runs in.
- `session_idle_minutes` in the `[gateway]` table changes that idle time, such as `session_idle_minutes = 120`. `reset_sessions = false` in that table turns both resets off. The check refuses more than 525600 minutes, one year, and `session_idle_minutes` with `reset_sessions = false`.
- `[tool_output_dirs]` names the output folder of each tool that returns files. [Send its files to the chat](serve-a-tool-over-mcp.md#send-its-files-to-the-chat) shows how to set it.
- `delete_files_from` goes at the top of the file and lists the tools whose returned files the gateway deletes an hour after they come back. It keeps every other tool's files. The check refuses a name that has no `[tool_output_dirs]` entry.
- `[tool_call_seconds]` gives a tool on an MCP server its own time limit for each call, in seconds, in place of the default 120. [How a call travels](serve-a-tool-over-mcp.md#how-a-call-travels) shows how to set it. The check refuses a name that is not a tool on one of the app's MCP servers, and a limit over 1800 seconds.
