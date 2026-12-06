# Run an app with Docker Compose

This page runs an app's Discord bot in its own small gateway container, next to the tool server that holds the tool's secret. The bot's token, people and channel come from variables, and NeuroKit's Dockerfile builds the gateway image, so you write only settings.

The example is the TV app of [Serve a tool over MCP](serve-a-tool-over-mcp.md). Only its `tv-server` container holds `TV_KEY`, the TV's secret.

## What you need

- Docker with Compose.
- A Discord bot and the Discord IDs, as [Start an app in Discord](start-an-app-in-discord.md) makes them.
- The `tv-server` folder and the `tv_server_token` file from [Serve a tool over MCP](serve-a-tool-over-mcp.md).
- An app folder named `tv-app` with its `app.toml`, skills and `tv.tools.json`. Its `[[tools]]` entry names `TV_SERVER_URL` and `TV_SERVER_TOKEN`, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) lists it.

## Get NeuroKit's Dockerfile

In the folder that holds `compose.yaml`, clone this repository at a release:

```sh
git clone --branch v1.6.0 \
  https://github.com/henrico813/neurokit
```

The gateway image is built from `docker/gateway/Dockerfile` in that clone. It adds neurokit and fastmcp to the hermes-agent image you name, and prints neurokit's app-provider help unless a service gives it a command.

## Write install.toml

Save this as `tv-app/install.toml`. Put a model your provider offers in place of `vendor/model-name`:

```toml
format = 1
people = "/etc/app/people.toml"
data_dir = "/data/app"
model = "vendor/model-name"

[gateway]
model_key_env = "OPENROUTER_API_KEY"

[gateway.chat_apps.discord]
token_env = "DISCORD_TOKEN"
channels_env = "DISCORD_CHANNEL_ID"
```

- `channels_env` names the variable that holds the channel IDs, comma-separated, such as `333` or `333,444`. Start adds them to any `channels` list in the file, and the first channel, in text order, becomes Hermes's home channel.
- `people` points at the file the gateway writes at each start. Root owns it, so the app cannot change who may use it.

## Write .env

Compose fills each `${...}` in `compose.yaml` from a `.env` file beside it. Put your values in place of the examples:

```sh
DISCORD_TOKEN=<the bot token>
DISCORD_USER_IDS=111,222
DISCORD_CHANNEL_ID=333
OPENROUTER_API_KEY=<the model key>
TV_KEY=<the TV's key>
TV_API=http://192.0.2.10:8080
```

`DISCORD_USER_IDS` lists who may use the bot. The first ID becomes the admin, and the others users. Make the file readable only by you:

```sh
chmod 600 .env
```

Keep `.env` out of Git by adding it to `.gitignore`. Commit a `.env.example` instead, with each name and an empty value, so the next admin knows what to fill in.

## Write compose.yaml

```yaml
services:
  tv-server:
    build: ./tv-server
    init: true
    command:
      - sh
      - -c
      - >-
        TV_SERVER_TOKEN=$$(cat
        /run/secrets/tv_server_token)
        exec setpriv --reuid=65534
        --regid=65534 --clear-groups
        neurokit mcp
        --host 0.0.0.0 --port 8000
        --token-env TV_SERVER_TOKEN tv.py
    secrets:
      - tv_server_token
    environment:
      TV_KEY: ${TV_KEY}
      TV_API: ${TV_API}
  tv-gateway:
    build:
      context: ./neurokit
      dockerfile: docker/gateway/Dockerfile
      args:
        HERMES_IMAGE: >-
          nousresearch/hermes-agent:v2026.8.19
    init: true
    command:
      - sh
      - -c
      - >-
        TV_SERVER_TOKEN=$$(cat
        /run/secrets/tv_server_token)
        && export TV_SERVER_TOKEN
        && neurokit app-provider write-people
        /etc/app/people.toml --chat-app discord
        --ids-env DISCORD_USER_IDS
        && exec setpriv --reuid=10000
        --regid=10000 --clear-groups
        neurokit app-provider start /opt/app
        --install /opt/app/install.toml
    secrets:
      - tv_server_token
    environment:
      HOME: /data
      DISCORD_TOKEN: ${DISCORD_TOKEN}
      DISCORD_USER_IDS: ${DISCORD_USER_IDS}
      DISCORD_CHANNEL_ID: ${DISCORD_CHANNEL_ID}
      OPENROUTER_API_KEY: ${OPENROUTER_API_KEY}
      TV_SERVER_URL: http://tv-server:8000/mcp
    volumes:
      - ./tv-app:/opt/app:ro
      - tv-gateway-data:/data
volumes:
  tv-gateway-data:
secrets:
  tv_server_token:
    file: ./tv_server_token
```

- `TV_KEY` goes only to `tv-server`. The gateway, where the model works, never holds it.
- Give the gateway each variable by name, never `env_file: .env`, which would hand it `TV_KEY` too.
- Both containers read the server's token from the same secret file. [Serve a tool over MCP](serve-a-tool-over-mcp.md) explains the server's command line by line.
- `write-people` runs as root and writes `/etc/app/people.toml` from `DISCORD_USER_IDS` each time the gateway starts, so the list in `.env` always wins.
- `setpriv` then runs `start` as the image's `hermes` user, 10000, which owns `/data`. Keep it: the image's `hermes` command drops root, so a `start` run as root writes a profile the gateway cannot read.
- `init: true` gives each container a small init process, so `start` and the server are not PID 1.

## Pick the hermes-agent version

`HERMES_IMAGE` names the hermes-agent image the gateway is built on. These steps match `v2026.8.19`; to pin it exactly, add its `@sha256:` digest.

The NeuroKit plugin needs fastmcp 4.1.1 or later, below 5. The Dockerfile installs 4.1.1, the newest fastmcp that works with the mcp 2.0.0 that `v2026.8.19` pins. For a hermes-agent with a newer mcp, add `FASTMCP_VERSION` under `args` with a fastmcp release that works with it.

## Start it

```sh
docker compose up -d --build
docker compose logs -f tv-gateway
```

The log shows `wrote 2 people to /etc/app/people.toml`, then the gateway's lines. When `write-people` or `start` refuses, the container stops and its last log line says why, such as `DISCORD_CHANNEL_ID is unset or empty`.

To change who may use the bot or where it answers, edit `.env` and run `docker compose up -d` again. Compose starts a new gateway container, which writes the new list.

## Register people with a one-time code

From v1.6.0, people can join the bot without typed IDs. Each person posts a one-time code from their own Discord account, and Discord says which account posted it. A copied ID then cannot make the wrong person an admin.

Keep the people file on the host. In `compose.yaml`, take the three `write-people` lines out of the gateway's command, and add this line under its `volumes`:

```yaml
      - ./people:/etc/app
```

Delete the `DISCORD_USER_IDS` lines from `compose.yaml` and `.env` too, since only `write-people` read them.

Pick the places where the bot answers. The command lists the places the bot can see, and you type their numbers:

```sh
docker compose run --rm tv-gateway \
  neurokit auth place /opt/app \
  --install /opt/app/install.toml
```

Give the bot the View Channel and Read Message History permissions in each place you pick. Without Read Message History, Discord shows the bot no messages, so `auth grant` never sees the code and gives up after 10 minutes.

Add each person. The command shows a code, the person posts it in a registered place, and you type the account's shown name:

```sh
docker compose run --rm tv-gateway \
  neurokit auth grant /opt/app \
  --name ana --install /opt/app/install.toml
```

The person must mention the bot itself, not the bot's role, which Discord's autocomplete can offer under the same name. `--name` sets the person's name in the file; without it, grant makes one from the shown name, and `auth admin` takes that name.

Start lists the registered places as the bot's channels. To drop `DISCORD_CHANNEL_ID`, delete `channels_env` from `install.toml` first, since the check refuses it while its variable is unset. Then delete the `DISCORD_CHANNEL_ID` lines from `compose.yaml` and `.env`.

Make one person the admin, then start the gateway. The admin command shows the person's account and asks you to type its shown name:

```sh
docker compose run --rm tv-gateway \
  neurokit auth admin /opt/app ana \
  --install /opt/app/install.toml
docker compose up -d
```

- The commands run as root in a one-off container that holds the bot token. Root owns the file, so the app cannot change who may use it.
- A later change takes effect when the gateway next starts, so run `docker compose restart tv-gateway` after it.
- `write-people` refuses to replace this file. A start command that still runs it stops with a `[no-id-input]` line.

To move the bot to another server or channel, add the bot to the new server in Discord. Run the `auth place` command above again, pick the new places, and restart the gateway. The people keep their registration.
