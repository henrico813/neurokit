# Run an app with Docker Compose

This page runs an app's Discord bot in its own small gateway container, next to the tool server that holds the tool's secret. The bot's token comes from a variable, people join with `neurokit auth` by posting a one-time code, and NeuroKit's Dockerfile builds the gateway image, so you write only settings.

The example is the TV app of [Serve a tool over MCP](serve-a-tool-over-mcp.md). Only its `tv-server` container holds `TV_KEY`, the TV's secret.

## What you need

- Docker with Compose.
- A Discord bot, made as "Make the Discord bot" in [Start an app in Discord](start-an-app-in-discord.md) shows. After "Save the app", add it to your server with the link `neurokit invite` prints, which asks for no permissions, so Discord makes no bot role.
- neurokit 2.0.0 or later on the host, for the `neurokit` command.
- The `tv-server` folder and the `tv_server_token` file from [Serve a tool over MCP](serve-a-tool-over-mcp.md).
- An app folder named `tv-app` with its `app.toml`, skills and `tv.tools.json`. Its `[[tools]]` entry names `TV_SERVER_URL` and `TV_SERVER_TOKEN`, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) lists it.

## Get NeuroKit's Dockerfile

In the folder that holds `compose.yaml`, clone this repository at a release:

```sh
git clone --branch v3.1.0 \
  https://github.com/henrico813/neurokit
```

The gateway image is built from `docker/gateway/Dockerfile` in that clone. It adds neurokit and fastmcp to the hermes-agent image you name, and prints the help of `neurokit gateway start` unless a service gives it a command. It mounts nothing itself: compose mounts the app folder at `/opt/app`, where the image's `neurokit` looks for it.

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
```

- `people` points at the file `neurokit auth` writes, kept on the host. Root owns it, so the app cannot change who may use it.
- The bot answers in the places `neurokit auth place` registers, so the file lists no channels.

## Write .env

Compose fills each `${...}` in `compose.yaml` from a `.env` file beside it. Put your values in place of the examples:

```sh
DISCORD_TOKEN=<the bot token>
OPENROUTER_API_KEY=<the model key>
TV_KEY=<the TV's key>
TV_API=http://192.0.2.10:8080
```

Make the file readable only by you:

```sh
chmod 600 .env
```

Keep `.env` out of Git by adding it to `.gitignore`. Commit a `.env.example` instead, with each name and an empty value, so the next admin knows what to fill in.

## Write compose.yaml

```yaml
name: tv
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
        && exec setpriv --reuid=10000
        --regid=10000 --clear-groups
        neurokit gateway start /opt/app
        --install /opt/app/install.toml
    depends_on:
      - tv-server
    secrets:
      - tv_server_token
    environment:
      HOME: /data
      DISCORD_TOKEN: ${DISCORD_TOKEN}
      OPENROUTER_API_KEY: ${OPENROUTER_API_KEY}
      TV_SERVER_URL: http://tv-server:8000/mcp
    volumes:
      - ./tv-app:/opt/app:ro
      - ./people:/etc/app:ro
      - tv-gateway-data:/data
  # The app's admin service: neurokit auth
  # and invite run in it, as root, with the
  # bot token, the app folder and the people
  # folder, which only this service writes.
  tv-admin:
    build:
      context: ./neurokit
      dockerfile: docker/gateway/Dockerfile
      args:
        HERMES_IMAGE: >-
          nousresearch/hermes-agent:v2026.8.19
    init: true
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
    environment:
      DISCORD_TOKEN: ${DISCORD_TOKEN}
    volumes:
      - ./tv-app:/opt/app:ro
      - ./people:/etc/app
volumes:
  tv-gateway-data:
secrets:
  tv_server_token:
    file: ./tv_server_token
```

- `TV_KEY` goes only to `tv-server`. The gateway, where the model works, never holds it.
- Give the gateway each variable by name, never `env_file: .env`, which would hand it `TV_KEY` too.
- To let the bot answer messages that do not mention it, add `answer_without_mention_env = "ANSWER_WITHOUT_MENTION"` under `[gateway]` in `install.toml`, `ANSWER_WITHOUT_MENTION=true` to `.env`, and `ANSWER_WITHOUT_MENTION: ${ANSWER_WITHOUT_MENTION}` under the gateway's `environment:`. Without that last line the bot still needs a mention.
- To keep the model's name in `.env` too, put `model_env = "MODEL"` in place of the `model` line in `install.toml`, add `MODEL=<the model's name>` to `.env`, and add `MODEL: ${MODEL}` under the gateway's `environment:`. Without that last line, start refuses with `MODEL is unset or empty`.
- Both containers read the server's token from the same secret file. [Serve a tool over MCP](serve-a-tool-over-mcp.md) explains the server's command line by line.
- `name: tv` fixes the Compose project's name, which `neurokit app add` saves below.
- `depends_on` names the tool server, so `neurokit status` shows its state too.
- `setpriv` runs `gateway start` as the image's `hermes` user, 10000, which owns `/data`. Keep it: the image's `hermes` command drops root, so a `start` run as root writes a profile the gateway cannot read.
- `init: true` gives each container a small init process, so `start` and the server are not PID 1.
- The gateway mounts `./people` read-only, so a chat message that takes over the model cannot change who may use the bot.
- `tv-admin` is the app's admin service: `neurokit auth` and `neurokit invite` run in it as root, and it is the only service that writes the people folder. `docker compose up -d` starts it once and it exits. Each `neurokit auth` or `invite` starts it again for one command.
- `cap_drop: [ALL]` leaves root in `tv-admin` able to write only into a folder that root owns. When `./people` does not exist, `docker compose up` creates it as root. If you made it yourself, run `sudo chown root: people` first, or `neurokit auth` cannot write the people file.

## Pick the hermes-agent version

`HERMES_IMAGE` names the hermes-agent image the gateway is built on. These steps match `v2026.8.19`; to pin it exactly, add its `@sha256:` digest.

The NeuroKit plugin needs fastmcp 4.1.1 or later, below 5. The Dockerfile installs 4.1.1, the newest fastmcp that works with the mcp 2.0.0 that `v2026.8.19` pins. For a hermes-agent with a newer mcp, add `FASTMCP_VERSION` under `args` with a fastmcp release that works with it.

## Save the app

From the folder that holds `compose.yaml`, build the images and save the app, so each `neurokit` command knows where it runs:

```sh
docker compose build
neurokit app add tv --local \
  --compose tv --service tv-gateway \
  --admin-service tv-admin --app-user 10000 \
  --compose-file "$PWD/compose.yaml"
```

On another machine, `--ssh <host>` in place of `--local` runs each command there over ssh, with the compose file's path on that host.

## Register people with a one-time code

Each person posts a one-time code from their own Discord account, and Discord says which account posted it. A copied ID then cannot make the wrong person an admin. Each command runs as root in the app's admin service, which holds the bot token and writes the people folder.

Pick the places where the bot answers. The command lists the places the bot can see, and you type their numbers:

```sh
neurokit auth place
```

Give the bot View Channel, Read Message History, Send Messages, Embed Links and Attach Files in each place you pick. Without Read Message History, Discord shows the bot no messages, so `auth grant` never sees the code and gives up after 10 minutes. `neurokit invite check` shows what each place lacks.

Add each person. The command shows a code, the person posts it in a registered place, and you type the account's shown name:

```sh
neurokit auth grant ana
```

The person must mention the bot itself, not the bot's role, which Discord's autocomplete can offer under the same name. `ana` becomes the person's name in the people file.

Make one person the admin. The command shows the person's account and asks you to type its shown name:

```sh
neurokit auth admin ana
```

Remove a person to take their access away. The command asks nothing and needs no bot token, so it works while the chat app is down:

```sh
neurokit auth revoke ana
```

Make another admin before you remove the only admin. With no admin, the gateway refuses to start, so the bot answers no one.

After you remove the only admin, revoke's restart waits 2 minutes and fails with `no Connected as line`. To start the bot again, make a signed-up person the admin with `neurokit auth admin`, then run `docker compose up -d`.

When the gateway runs, each `auth` command restarts it at the end, so the change takes effect. This restart is temporary: it goes once NeuroKit's no-restart reload is built.

## Start it

```sh
docker compose up -d
neurokit status
neurokit logs -f
```

`status` shows each service's state and the `Connected as` line once the bot reaches Discord. When `gateway start` refuses, the container stops and its last log line says why, such as `DISCORD_TOKEN is unset or empty`.

`status`, `logs` and `restart` read the gateway's log with this Docker Compose command:

```sh
docker compose exec -T -u <app-user> \
  <service> neurokit <command>
```

`<service>` is the gateway's entry under `services:` in `compose.yaml`, the name you saved with `--service`. `exec` runs the command inside the gateway's container that is already running, so it starts no new container. `-u` runs the command as the user `--app-user` names, who owns the log, and `-T` gives it no terminal.

`auth` and `invite` run in the admin service with this Docker Compose command:

```sh
docker compose run --rm --no-deps \
  <admin-service> neurokit <command>
```

`<admin-service>` is the name you saved with `--admin-service`. The command starts a short-lived copy of the admin service and runs the command in it. `--rm` deletes the copy when the command ends, and `--no-deps` leaves the other services alone.

The copy keeps the service's `environment:`, `secrets:` and volumes, so it gets `DISCORD_TOKEN`. It also runs the image's entrypoint, the program that runs first in a container. This page's image has none, but another image's entrypoint may load the bot token from a file.

When a service sets `command:`, `neurokit <command>` takes its place, so nothing in `command:` runs in the copy.

Your `compose.yaml` may set `cap_drop: [ALL]` on the gateway, which removes every Linux capability from the container. A capability is one of the extra rights root holds over other users, such as reading any file.

The gateway then needs only `cap_add: [SETUID, SETGID]`, the two capabilities `setpriv` uses to switch to the image's user. No `neurokit` command reads the log as root, so the gateway needs no capability to read any file.

To move the bot to another server or channel, add the bot to the new server in Discord, then run `neurokit auth place` again and pick the new places. The people keep their registration.
