# Set up and check an app

This page sets up an app that people reach through a chat app, such as Discord, with `neurokit app-provider init`, and checks that setup with `neurokit app-provider check`. A missing admin or an unset bot token then shows up as one plain line instead of a silent bot.

An app is a folder with an `app.toml`. It runs on Hermes, an agent that answers chat messages, with the app's tools. [Start an app in Discord](start-an-app-in-discord.md) starts one.

## Install

You need Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

The check does not install Hermes or look for it, so a clean check does not mean that Hermes is installed.

`neurokit app-provider init` is not in a release yet: clone this repository and install neurokit from the clone with uv to get it:

```sh
git clone https://github.com/henrico813/neurokit
cd neurokit
uv tool install ./python
```

uv puts the `neurokit` command in `~/.local/bin`. That folder must be on your `PATH`; uv warns when it is not.

After each `git pull`, run this line again from the clone:

```sh
uv tool install --reinstall ./python
```

## Run init once

The app's name is its folder's name, so pick that name now; init creates the folder. Set the bot token first. The `read` line shows no prompt and hides what you type: paste the token, then press Enter.

```sh
read -rs NOTES_BOT_TOKEN
export NOTES_BOT_TOKEN
```

Now run init once. It writes the files, then prints the check's lines for them:

```sh
neurokit app-provider init notes-app \
  --chat-app discord --token-env NOTES_BOT_TOKEN \
  --admin-id 111 --channel 9002
```

- `--chat-app` names a chat app neurokit supports. This version supports `discord`.
- `--token-env` names the variable that holds the bot token, never the token itself.
- `--admin-id` is your ID on that chat app. init writes you into `people.toml` as its one admin only when the host has no `people.toml` yet; when one exists init leaves it alone and says so.
- Repeat `--channel` for each channel the bot answers in.
- `--install <file>` puts `install.toml` somewhere other than `~/.config/neurokit-apps/<app name>/install.toml`. Pass the same `--install` to `check` later, which does not learn it from init.
- init names the app after the folder, and creates the folder when it is missing.
- init refuses, and writes nothing, when the folder's name is bad, `app.toml` or `install.toml` already exists, or `--install` names the path of `app.toml` or `people.toml`.
- init also refuses a `--chat-app` it does not support, a `--token-env` that is not a variable name, and an `--admin-id` or `--channel` that is empty or holds a space or an unprintable character, such as a control or zero-width character.
- To recover from a refusal, fix what its line named; for an existing `app.toml` or `install.toml`, delete that file only if you mean to start over. A failed write removes the files and folders init just made, so the same line can run again.
- init ends with check's exit code, so an unset token variable exits 1 even though the files are written; fix the variable and run `check`, with the same `--install` if you used one.

## Read the lines

init and check print one line per problem on stderr, each naming the file or flag to fix. A clean check prints `no problems found` on stdout and exits 0.

- A refusal exits 1. Fix the named file, then run the check again, for example `neurokit app-provider check notes-app`, adding the `--install` that init used.
- A line with `warning:` refuses nothing, so the check still exits 0.
- A usage mistake, such as leaving out the app folder, exits 2 and prints the usage line. `--help` prints it too.
- The check reads files in order and stops at the first that does not load, such as one with a bad name, an unknown field or a newer format.
- It also refuses an `install.toml` with no chat app table, a chat app this version does not support, a token variable that is unset or empty, and a chat app with no admin ID in `people.toml`.
- It refuses a `server_url_env` or `server_token_env` variable that is unset or empty too. [Serve a tool over MCP](serve-a-tool-over-mcp.md) sets up the server and its variables.

## The three files

init writes these files; edit them later by hand.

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
- `approve` is an optional list of command names that need a person's yes before they run, such as `approve = ["add-note"]`. This version reads the list but does not enforce it yet.
- To ask for a yes today, mark the command `approval=True` in the tool module, as the sample app's `clear_notes` is. A tool behind an MCP server cannot ask.
- `skills` names the folder of skills the model reads, by default `skills` in the app folder. Each skill is a folder that holds a `SKILL.md`, such as `skills/notes/SKILL.md`. The model can read these skills but not change them.

### Edit people.toml

init writes the one admin when the host has no `people.toml`; add each further person by hand.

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
- `ids` holds each chat app ID as `<platform>:<id>`, such as `discord:111`. An ID belongs to one person only.
- `neurokit app-provider write-people <file> --chat-app discord --ids-env DISCORD_USER_IDS` replaces the file with one person per ID in that variable, such as `111,222`. The first becomes the admin, and each is named after its ID, such as `discord-111`.

### Edit install.toml

init writes the paths, the chat app table and the channels from your flags.

```toml
format = 1
people = "~/.config/neurokit/people.toml"
data_dir = "~/.local/state/notes-app"

[gateway.chat_apps."discord"]
token_env = "NOTES_BOT_TOKEN"
channels = ["9002"]
```

- `people` is the path to `people.toml`, by default `~/.config/neurokit/people.toml`; `data_dir` is the folder for the app's own data, kept outside the app folder.
- Each `[gateway.chat_apps.<name>]` table turns on one chat app, by Hermes's name for it. This version supports `discord`.
- `token_env` names the variable that holds the bot token, never the token itself. The check refuses a value that is not a variable name, such as a pasted token, without printing it. `channels` lists the channel IDs where the bot answers.
- `channels_env` names a variable that holds more channel IDs, comma-separated, such as `channels_env = "DISCORD_CHANNEL_ID"`. Its IDs join `channels`, and the check refuses it when the variable is unset or empty. start also refuses an item that is not a channel ID.
- `model` and `model_url_env` go at the top of the file, and `model_key_env` goes in the `[gateway]` table. The check accepts the file with or without these three settings, but `neurokit app-provider start` needs `model`.
- `[tool_output_dirs]` names the output folder of each tool that returns files. [Send its files to the chat](serve-a-tool-over-mcp.md#send-its-files-to-the-chat) shows how to set it.
