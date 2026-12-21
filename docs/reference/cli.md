# neurokit command reference

`python -m neurokit.cli.reference` writes this page from the command table in src/cli/commands.py. Run it from the repository root after changing a command; do not edit the page by hand.

Operator commands act on a saved app: the one `--app <name>` names, or the default app. Run `neurokit <command> --help` for the same text.

## Apps

### app

Save where each app runs; pick the default.

```text
usage: neurokit app <add|list|show|rm|default> ...

Saves where each app runs, in
~/.config/neurokit/apps.toml. Edit the file or use
these commands; the commands rewrite the file and
drop its comments.

  add <name> (--ssh <host> | --local)
      --compose <project> --service <service>
      [--admin-service <service>] [--app-user <uid>]
      [--compose-file <path>]... [--env-file <path>]
                  save an app and --local saves each
                  path as an absolute path
  list            saved apps; * marks the default
  show <name>     one app's settings, and the main docker
                  call of status, logs, restart and auth
  rm <name>       forget an app (changes nothing on it)
  default <name>  act on this app when --app is unset

Without --compose-file, compose reads compose.yaml
from the folder each command runs in.
```

Example:

```sh
neurokit app add notes --ssh myserver --compose ai --service notes-gateway
```

### init

Write a new app's app.toml and install.toml.

```text
usage: neurokit init <app folder> --chat-app <name>
           --token-env <VAR> [--install <file>]
           [--homeserver <url> --bot-id <id>]
Writes app.toml in the app folder, whose name becomes the app name,
and install.toml under ~/.config/neurokit-apps/<app name>/ or at
--install; a missing app folder is created. --chat-app is discord or
matrix; matrix also needs --homeserver, the homeserver's URL, and
--bot-id, the bot's Matrix ID, such as @notes:example.org. Refuses,
writing nothing, a bad folder name or flag value, an existing
app.toml or install.toml, or an --install that names app.toml or the
people file. Then prints the auth commands the app needs before it
starts.
```

Example:

```sh
neurokit init notes --chat-app discord --token-env NOTES_BOT_TOKEN
```

## People and places

### auth

Pick the bot's channels; add and remove people.

```text
usage: neurokit auth <place|grant|admin|revoke> ...
  place            pick where the bot answers: channels
                   in its Discord servers, or Matrix
                   rooms it is in or invited to
  grant <person>   show a code; the person posts it in a
                   picked channel, mentioning the bot;
                   on Matrix, in a room without
                   encryption
  admin <person>   make a signed-up person the admin
  revoke <person>  remove a person; asks nothing
Each restarts the gateway at the end when it runs
(temporary, until the no-restart reload).
The app starts only once it has picked channels and
an admin.
```

Example:

```sh
neurokit auth grant alice
```

## Running app

### status

Whether the app runs and reaches its chat.

```text
usage: neurokit status [--json]
Shows the gateway and tool server state and
whether the bot reached Discord or Matrix.
Exits 1 when something is down.
```

Example:

```sh
neurokit status --app notes
```

### logs

The gateway's output and its own log.

```text
usage: neurokit logs [-n <lines>] [-f]
Prints the gateway's container output and the chat
gateway's own log file, newest last.
```

Example:

```sh
neurokit logs -n 100 -f
```

### restart

Restart the app's gateway.

```text
usage: neurokit restart
Restarts only the app's gateway, then waits until it
reaches its chat or fails.
```

Example:

```sh
neurokit restart
```

## Chat

### invite

How to invite the bot, or check its rights.

```text
usage: neurokit invite [check]
  (none)  Discord: invite link with no permissions, so
          Discord makes no bot role; you pick the server.
          Matrix: the bot ID to invite to each room
  check   Discord, per picked channel: bot in its
          server, no bot role, and View Channel, Read
          Message History, Send Messages, Embed Links,
          Attach Files. Matrix, per picked room: bot in
          the room, power level to send
```

Example:

```sh
neurokit invite check
```

## Internal: an app's image runs these, not you

### gateway

Start the chat gateway (gateway start).

```text
usage: neurokit gateway start <app folder> [--install <file>]
Internal: an app's image runs this at start.
To restart a running app, use neurokit restart.
```

Example:

```sh
neurokit gateway start /opt/app --install /opt/app/install.toml
```

### mcp

Serve tool files over HTTP.

```text
usage: neurokit mcp --port <n> --token-env <VAR> [--host <addr>] [--output-dir <folder>] [--person <name> --app <name>] <tool file>...
```

Example:

```sh
neurokit mcp --port 8080 --token-env MCP_TOKEN fetch.tools.json
```

### mcp import

Import an existing MCP server's tool list (build step).

```text
usage: neurokit mcp import <url> --out <file> [--tool <name>]
    [--token-env <VAR>]
example: neurokit mcp import http://127.0.0.1:8931/mcp
    --out browser.tools.json
  writes a starting tools file from an existing MCP server
```

Example:

```sh
neurokit mcp import http://127.0.0.1:8931/mcp --out browser.tools.json
```

### tools

Write a tool's tools file (build step).

```text
usage: neurokit tools <module file>
```

Example:

```sh
neurokit tools fetch.py
```

## Config file

`neurokit app` saves apps in ~/.config/neurokit/apps.toml. Edit the file or use `neurokit app`, which rewrites the file and drops its comments. Its keys:

- `default` (optional): the app to act on when --app is unset.
- `apps` (optional): each saved app, as an [apps.<name>] table.

Each `[apps.<name>]` table has these keys:

- `ssh` (optional): ssh host that runs the app; left out for this machine.
- `compose_project` (required): Docker Compose project name, passed as -p.
- `service` (required): the app's gateway service.
- `compose_files` (optional): compose files on that host, each passed as -f.
- `env_file` (optional): env file on that host, passed as --env-file.
- `admin_service` (optional): the admin service, where auth and invite run. When it is not set, they run in the gateway service.
- `app_user` (optional): the user ID (uid) the gateway's app runs as, such as 10000 for the Hermes image's hermes user. The status, logs and restart commands run inside the gateway as this user.

For example:

```toml
default = "notes"

[apps.notes]
ssh = "myserver"
compose_project = "ai"
service = "notes-gateway"
admin_service = "notes-admin"
app_user = 10000
compose_files = ["/srv/ai/compose.yaml"]
env_file = "/srv/ai/.env"
```
