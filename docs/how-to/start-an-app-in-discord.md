# Start an app in Discord

This page takes you from no bot to the sample notes app answering in your Discord server. You make a Discord bot, copy the sample app into the Hermes container, write two setup files there, and run `neurokit gateway start`.

Hermes is an agent that answers chat messages with a model. `start` runs Hermes's gateway, the part that connects the bot to Discord, and offers the model only the app's tools.

The sample app keeps a short list of notes for each person in each chat. Its `clear_notes` command is marked for approval, so the bot first shows an approval message, and nothing is cleared until someone presses Allow Once, Allow Session or Always Allow.

[Check an app](check-an-app.md) explains every setting of the three files. You do not need it to follow this page.

## What you need

- A Discord server where you may add a bot, which takes the Manage Server permission.
- A running Hermes container. These steps match Hermes v2026.8.19.
- A model: an API key for one of Hermes's built-in providers, such as OpenRouter, or the URL of your own model endpoint.
- A clone of this repository on the host, for the sample app's files.

## Make the Discord bot

1. Open https://discord.com/developers/applications and click New Application. Name it `notes`.
2. Open Bot, turn on Message Content Intent under Privileged Gateway Intents, and save. Hermes always asks Discord for this intent, so the bot cannot connect without it.
3. On the same page, click Reset Token and copy the token. Keep it out of every file you write; you paste it into the shell later.
4. Open OAuth2, then URL Generator, and tick `bot` under Scopes.
5. Under Bot Permissions, tick View Channels, Send Messages, Send Messages in Threads, Attach Files and Read Message History.
6. The generated URL now holds `permissions=274878008320`. Open it, pick your server and authorize the bot.

The bot answers direct messages. By default, in your server it answers only messages that mention it, in threads too, and never reads channel messages that do not mention it. [Write install.toml](#write-installtoml) shows how to let it answer every message from a listed person in its channels.

## Find the Discord IDs

1. In Discord, open User Settings, then Advanced, and turn on Developer Mode.
2. Right-click your own name and click Copy User ID. This is the admin's ID.
3. Copy the user ID of each other person who may use the app.
4. Right-click the channel where the bot should answer and click Copy Channel ID.

Only people listed in `people.toml` with a Discord ID can talk to the bot. Anyone on that list can press an Allow button on an approval message, even for another person's request.

## Copy the sample app

On the host, clone this repository if you have not, and find your Hermes container's name with `docker ps`. This page calls the container `hermes`:

```sh
git clone https://github.com/henrico813/neurokit
cd neurokit
docker ps
```

Copy the sample app and its tools into the container. The two folders sit side by side, since the app's `app.toml` finds its tools at `../sample_tools`:

```sh
docker exec hermes mkdir -p /tmp/nk-sample
cd tests
docker cp sample-app hermes:/tmp/nk-sample/
docker cp sample_tools hermes:/tmp/nk-sample/
```

`/tmp` is fine for a try. For an app you keep, use a folder on one of the container's volumes, so it survives a new container.

## Open a shell in the container

Every command from here on runs in this shell:

```sh
docker exec -it hermes bash
```

The setup files go in the container's home folder, and the app's data goes in `data_dir`. For an app you keep, put both on a volume too.

## Check that Hermes can load neurokit

Hermes loads the NeuroKit plugin into its own Python, so neurokit must be installed in the Python that runs `hermes`. The first line of the `hermes` script names that Python:

```sh
py=$(head -1 "$(command -v hermes)" | cut -c3-)
$py -c 'import neurokit.gateway.plugin'
neurokit gateway start --help
```

The import prints nothing when it works, and the help prints the `gateway start` usage. When the shell does not find `neurokit`, run `$py -m neurokit.cli` in its place.

When the import fails, or `gateway start` is missing, the Hermes image lacks neurokit 2.0.0 or later. Add neurokit to the image's build:

- Install neurokit into the Python that runs `hermes`, from release tag v2.0.0 or later, never from `main`.
- Install `fastmcp` 4.1.1 or later, below 5, which the plugin needs.
- Rebuild the image, start the new container and run the lines above again.

An install in the running container is lost when a new container starts from the image.

## Write people.toml

Put your own user ID in place of `111` and the other person's in place of `222`. Each name uses only lowercase letters, digits and `-`:

```sh
mkdir -p ~/.config/neurokit
cat > ~/.config/neurokit/people.toml <<'EOF'
format = 1

[[people]]
name = "admin"
role = "admin"
ids = ["discord:111"]

[[people]]
name = "friend1"
role = "user"
ids = ["discord:222"]
EOF
```

Leave out the second `[[people]]` table when you are the only person. A person with role `admin` can use Hermes's admin commands in Discord, such as `/approvals`.

## Write install.toml

This file names the model, the bot token's variable and the channel. Put your channel ID in place of `333`, and a model your provider offers in place of `vendor/model-name`:

```sh
d=~/.config/neurokit-apps/sample-app
mkdir -p $d
cat > $d/install.toml <<'EOF'
format = 1
people = "~/.config/neurokit/people.toml"
data_dir = "~/.local/state/sample-app"
model = "vendor/model-name"

[gateway]
model_key_env = "OPENROUTER_API_KEY"

[gateway.chat_apps.discord]
token_env = "NOTES_BOT_TOKEN"
channels = ["333"]
EOF
```

- `token_env` names the variable that holds the bot token, never the token itself.
- `model_key_env` names the variable that holds the model's API key. Hermes picks its built-in provider by that variable, so use the provider's own name, such as `OPENROUTER_API_KEY`.
- For your own endpoint, add `model_url_env = "MODEL_URL"` below `model`, and set `MODEL_URL` to the endpoint's URL. `model_key_env` is then optional, and its name is yours to pick.
- To keep the model's name out of this file, put `model_env = "MODEL"` in place of the `model` line, and run `export MODEL=<the model's name>` before `start`. A file may set `model` or `model_env`, not both.
- To let the bot answer every message from a listed person in its channels, not only those that mention it, add `answer_without_mention_env = "ANSWER_WITHOUT_MENTION"` under `[gateway]`, and run `export ANSWER_WITHOUT_MENTION=true` before `start`. `start` reads it once, so start again after you change it.
- `channels` lists the channels where the bot answers in your server. Direct messages reach it from any listed person. The first channel, in text order, becomes Hermes's home channel, so Hermes does not ask for `/sethome`.
- `start` refuses a file with neither `model` nor `model_env`, and an `_env` setting whose variable is unset or empty in the shell, other than `answer_without_mention_env`.

## Set the secrets

Run each `read` line on its own. It shows no prompt and hides what you type. Paste the value, then press Enter:

```sh
read -rs NOTES_BOT_TOKEN
read -rs OPENROUTER_API_KEY
export NOTES_BOT_TOKEN OPENROUTER_API_KEY
```

`start` copies these values into `.env` in the Hermes profile, a file only your user can read. The gateway reads them from there, and gets only PATH, HOME and LANG from your shell. For an app with a tool behind an MCP server, `start` also passes that server's URL and token variables, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows.

## Start it

```sh
cd /tmp/nk-sample
neurokit gateway start sample-app
```

- `gateway start` checks the app first. When it prints a line, fix the file the line names and run it again.
- It then writes the Hermes profile to `~/.local/state/sample-app/hermes`, and runs the gateway until you press Ctrl-C.
- `start` rewrites the profile each time, so change the setup files and the app, never the profile.
- Keep this shell open while the bot runs, and stop the bot with Ctrl-C.
- `start` exits with the gateway's exit code. A refusal prints one line that starts with `neurokit gateway start:` and exits 1.

## Try it

In the channel, type `@notes`, pick the bot from the list that appears, and send `@notes remember to buy milk`. The bot adds a note, and `@notes list my notes` shows it.

Then send `@notes clear all notes`. A message with four buttons appears; press Allow Once to clear the notes.

Deny, or no answer within five minutes, clears nothing.

Hermes's `/yolo` command skips the approval message, so `clear_notes` is then refused instead of run.

## When start refuses

- `hermes is not on PATH`: you ran `start` outside the Hermes container.
- `runs behind an MCP server, which cannot ask for approval`: remove that command from `approve` in `app.toml`.
- `model is not set`: add `model`, or `model_env`, to `install.toml`.
- `set model or model_env, not both`: delete one of the two lines from `install.toml`.
- `is unset or empty`: export the variable the line names in this shell, then start again.
- `must be true or false`: set the variable the line names to `true` or `false`, or unset it.
- `is not a profile neurokit wrote`: `hermes` in `data_dir` holds another program's files. Set `data_dir` to a new folder.
- `is not a discord user ID`: fix the ID the line names in `people.toml`; a Discord user ID is all digits.

When the bot stays offline, read the gateway's lines in the shell. Check Message Content Intent and the token first.

When the bot ignores a person, add their Discord ID to `people.toml` and start again.
