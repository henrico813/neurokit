# Check an app

This page sets up an app that people reach through a chat app, such as Discord, and checks the setup with `neurokit app-provider check`. The check runs before the app does, so a missing admin or an unset bot token shows up as one plain line instead of a silent bot.

An app is a folder with an `app.toml`. It runs on Hermes, an agent that answers chat messages, with the app's tools. This version can check an app; starting it comes in a later version.

## Install

You need Python 3.14 and git. `neurokit app-provider check` arrives in the next release. Until then, clone this repository and run this from the clone's root:

```sh
pip install "./python[hermes]"
```

The `hermes` extra installs Hermes from git, at the one commit neurokit is tested with.

The check refuses any other Hermes copy, since the app was tested only at that commit. It also refuses a Python older than 3.14, where Hermes installs without its own dependencies.

## The three files

- `app.toml` sits in the app folder. The app author writes it, and it holds no secret and no person.
- `install.toml` belongs to the admin who runs the app. It sits at `~/.config/neurokit-apps/<app name>/install.toml` unless `--install` names another file.
- `people.toml` lists the people of the host. Every app on the host reads the same file, so one name means one person everywhere.

Each file starts with `format = 1`. A field the loader does not know is refused, so a misspelled setting never goes quietly unset.

## Write app.toml

```toml
format = 1
name = "notes-app"
instructions = "Keeps a short list of notes."

[[tools]]
path = "notes.py"
tools_file = "notes.tools.json"
```

- `name` starts with a lowercase letter and uses only `a-z`, `0-9` and `-`. The check refuses any other name.
- `instructions` is one paragraph that the model reads on every turn. The check warns when it passes 8 KB, since every byte costs tokens on every message.
- Each `[[tools]]` entry sets `path`, a tool module file, or `broker_url_env`, the variable that holds a broker's URL, but not both. It also sets `tools_file`, the file `neurokit tools` writes, and both paths are relative to the app folder.
- `approve` is an optional list of command names that need a person's yes before they run, such as `approve = ["add_note"]`.

## Write people.toml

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

- `name` follows the same rule as the app's name, and each name appears once.
- `role` is `admin` or `user`. For each chat app in `install.toml`, the check refuses a file with no admin ID on that chat app, since Hermes then lets everyone there use the approval commands `/yolo` and `/approvals`.
- `ids` holds each chat app ID as `<platform>:<id>`, such as `discord:111`. An ID belongs to one person only.

## Write install.toml

```toml
format = 1
people = "~/.config/neurokit/people.toml"
data_dir = "~/.local/state/notes-app"

[hermes.chat_apps.discord]
token_env = "NOTES_BOT_TOKEN"
channels = ["9002"]
```

- `people` is the path to `people.toml`, by default `~/.config/neurokit/people.toml`. A relative path is taken from the folder of `install.toml`, as is `data_dir`.
- `data_dir` is the folder for the app's own data. Keep it outside the app folder.
- Each `[hermes.chat_apps.<name>]` table turns on one chat app, by Hermes's name for it. This version supports `discord`.
- `token_env` names the variable that holds the bot token, never the token itself. `channels` lists the channel IDs where the bot answers.
- `model`, `litellm_url_env` and `[hermes]` `model_key_env` name the model and its key. The check accepts them now, and starting the app will need them.

## Run the check

Set the bot token variable in the shell where you run the check, then run it on the app folder:

```sh
read -rs NOTES_BOT_TOKEN
export NOTES_BOT_TOKEN
neurokit app-provider check notes-app
```

Add `--install <file>` when `install.toml` is somewhere else. `neurokit app-provider check --help` prints the usage line.

## Read its lines

A clean check prints `no problems found` on stdout and exits 0. Each problem is one line on stderr that starts with `neurokit app-provider check:`. Each line names the file to fix, except the Python and Hermes lines.

- A refusal makes the check exit 1. Fix the file the line names, then run the check again.
- A line with `warning:` refuses nothing, so the check still exits 0.
- A usage mistake, such as leaving out the app folder, exits 2 and prints the usage line.

The check refuses these:

- A Python older than 3.14, a Hermes copy that is not the pinned commit, or no Hermes at all. Install again as Install shows.
- A file that does not load, such as a bad name, an unknown field or a newer format. The check stops there, since the next file's path comes from this one.
- An `install.toml` with no chat app table, or a chat app this version does not support.
- A `token_env` variable that is unset or empty where the check runs.
- A chat app in `install.toml` with no admin ID in `people.toml`, such as no `discord:` ID on a person with role `admin`.
