# Serve a tool over MCP

This page puts a tool that holds a secret, such as a TV's key, in its own container behind `neurokit mcp`. The app reaches the tool only over HTTP with a token, so the secret never enters the agent's container, where the model works.

The tool's author writes the tool and its tools file. The admin builds the server's image, starts it and lists it in the app. `neurokit gateway start` then runs the app, and the NeuroKit plugin in the gateway calls the server for each of the tool's commands.

## How a call travels

`neurokit mcp` serves one or more tool files over MCP. It checks a token on every call and runs each call in its own process, which it kills at the call's deadline.

The app reads the tool's commands from its tools file, so it needs no running server to start. With each call it sends the person, the app and the time left. It writes an audit row with the person for each call that changes something.

By default each call gets at most 120 seconds. The server stops a call sooner when the command's own `deadline_ms` is shorter.

To give one tool's calls longer, such as a command that runs for minutes, name the tool and its limit in seconds in `install.toml`:

```toml
[tool_call_seconds]
tv = 600
```

- The key is the tool's name, the `tool` field of its tools file. For a tool you write, that is the first argument of its `Tool`. Every other tool keeps 120 seconds.
- The server still stops a call at the command's own `deadline_ms`, so a command that runs for minutes needs a `deadline_ms` that long too.
- `neurokit gateway start` refuses a name that is not a tool on one of the app's MCP servers, with a line such as `install.toml: tool_call_seconds: fecth is not a tool on the app's MCP servers, so its limit is unused`.
- A limit can be at most 1800 seconds. Hermes ends a chat turn after 30 minutes with no activity, so a longer call could fail with no error from NeuroKit.
- `neurokit gateway start` refuses a larger limit, with a line such as `install.toml: tool_call_seconds: tv is 3600 seconds, over the 1800-second limit; Hermes can end a chat turn after 30 minutes, so a longer call can fail with no error`.

## Write the tool

The tool is an ordinary neurokit tool module with one `Tool`, as [Write a Python tool](write-a-python-tool.md) shows. Its commands read the secret from the environment when they run, so only the server's container needs it:

```python
# tv.py
"""Reads and sets the TV's volume."""

import json
import os
from typing import Annotated
from urllib.request import Request, urlopen

from neurokit import (
    SENT,
    VERIFIED,
    Done,
    Fail,
    Tool,
)
from pydantic import Field

Level = Annotated[int, Field(ge=0, le=100)]

tool = Tool("tv", max_handlers=2)
LIMITS = dict(
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)


def build_volume_url():
    """Returns the TV's volume address."""
    return os.environ["TV_API"] + "/volume"


def ask_tv(request):
    """Sends a request to the TV with its key."""
    key = os.environ["TV_KEY"]
    request.add_header("X-Key", key)
    with urlopen(request, timeout=2) as reply:
        return json.loads(reply.read())


@tool.command(title="Read the volume", **LIMITS)
def read_volume() -> dict:
    """Returns the TV's volume, 0 to 100."""
    return ask_tv(Request(build_volume_url()))


@tool.command(
    title="Set the volume",
    mutating=True,
    **LIMITS,
)
def set_volume(level: Level) -> Done:
    """Sets the TV's volume and reads it back."""
    body = json.dumps({"level": level}).encode()
    request = Request(
        build_volume_url(), body, method="PUT"
    )
    ask_tv(request)
    now = ask_tv(Request(build_volume_url()))
    if now.get("level") != level:
        raise Fail(
            "verification-failed",
            "the volume did not read back",
            write=SENT,
        )
    return Done(now, write=VERIFIED)
```

- `TV_KEY` holds the secret, and `TV_API` holds the TV's address, such as `http://192.0.2.10:8080`.
- `set_volume` reads the volume back before it says `write=VERIFIED`, as [Write a Python tool](write-a-python-tool.md) explains. A failed request is a crash, which the caller gets as `change-unknown`.

The server refuses to start on a tool that sets `state` or has a command with `approval=True`. It keeps no state and cannot ask a person itself; to ask before a chat app calls one of its commands, list the command under `approve` in `app.toml`.

## See who asked, and return a file

A command can take a parameter typed `Call`, as an in-process command does. Its `person` and `app` name who asked, as the app tells the server. The server keeps no tool state, so `call.state.set` fails.

A command that hands back a file sets `returns_files=True`, writes the file into `call.output_dir` and returns `Files`:

```python
# fetch.py
"""Saves a page for the caller."""

from typing import Annotated

from neurokit import Call, Files, Tool
from pydantic import Field

Topic = Annotated[str, Field(max_length=40)]

tool = Tool("fetch", max_handlers=2)


@tool.command(
    title="Fetch a page",
    returns_files=True,
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def fetch_page(topic: Topic, call: Call) -> Files:
    """Saves a page and returns it as a file."""
    page = call.output_dir / "page.txt"
    page.write_text(f"{topic}\n")
    return Files(
        {"person": call.person},
        paths=[page],
    )
```

- Start the server with `--output-dir <folder>`. For each call of such a command, it makes a folder in it named after the call's request ID, and `call.output_dir` names that folder.
- The server refuses to start on a files command without `--output-dir`, and `start` refuses an app that runs one in process. Only the server makes the call's folder.
- Each path in `Files` must name a file directly in `call.output_dir`. Any other path, such as a symlink out of it, refuses the whole call as `unexpected`.
- Never build a file's path from an argument, since the model picks the arguments. A name such as `../x` would write outside the call's folder before the server can check it.
- The caller gets each file's path, its name, its size in bytes and its sha256. The path is relative to the output folder, such as `req-0123456789abcdef/page.txt`, so the caller must be able to read that same folder, such as through a shared mount.
- A call that returns no file leaves no folder behind. The server does not delete a call's folder that holds returned files.

A real fetch tool that gets pages the model picks makes open web requests, so keep it out of an app that holds private data, as [Where a tool runs](write-a-python-tool.md#where-a-tool-runs) says.

## Write its tools file

On your own machine, install neurokit from a clone, as the Install section of [Check an app](check-an-app.md) shows. Then write the tools file from the module:

```sh
neurokit tools tv.py
```

That writes `tv.tools.json` beside `tv.py`; copy it into the app folder. The app reads each command, and whether it changes anything, from this file without asking the server. Write and copy it again after each change to a command, or the app and the server disagree.

## Build the server's image

`neurokit mcp` arrives in the next release, so until then the image installs neurokit from a clone of the repository that [Write a Python tool](write-a-python-tool.md) installs from. Put `tv.py` in a folder named `tv-server` beside the `compose.yaml` that runs Hermes. From the folder that holds both, clone that repository and copy its `python` folder into `tv-server`:

```sh
git clone <neurokit repository URL> neurokit
cp -r neurokit/python tv-server/neurokit
```

Save this as `tv-server/Dockerfile`:

```dockerfile
FROM ghcr.io/astral-sh/uv:0.13.12 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_PYTHON_DOWNLOADS=never \
    UV_NO_CACHE=1
COPY neurokit /opt/neurokit
RUN uv tool install "/opt/neurokit[mcp]"
COPY tv.py /opt/tv/
WORKDIR /opt/tv
```

- The `mcp` extra brings fastmcp, which the server needs.
- The `ENV` lines put neurokit's environment under `/opt` and use the image's Python. The server runs as `nobody`, which cannot read anything under `/root`.
- The server imports only `tv.py`, so keep the tool in one file, or put the rest in a package of your own that `tv.py` imports. Each call's process runs in neurokit's environment, so add `--with <package>` to the `uv tool install` line for each package `tv.py` imports. `tv.py` needs none, since neurokit brings pydantic.

## Start it in its own container

Make the token, a long random value, in a file beside `compose.yaml` that only the admin can read:

```sh
openssl rand -hex 32 > tv_server_token
chmod 600 tv_server_token
```

Give the server its own service in the `compose.yaml` that runs Hermes, and add two variables to the Hermes service. Leave out `ports:`, so only containers on the same compose network reach the server:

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
  hermes:
    environment:
      TV_SERVER_URL: http://tv-server:8000/mcp
      TV_SERVER_TOKEN: ${TV_SERVER_TOKEN}
secrets:
  tv_server_token:
    file: ./tv_server_token
```

- `init: true` starts a small init process first, since the server refuses to run as PID 1.
- The server reads its token from the secret file, so neither the init process nor the shell holds it in its environment. `setpriv` then runs the server as `nobody`, user 65534, and each call's process runs as `nobody` too. So a call's process can read neither the secret file nor the server's environment.
- Keep the `setpriv` part, since a call's process that runs as root can read the secret file. A tool file's top-level code runs inside the server at start, where it can read the token, so it must be code you trust.
- `--token-env` names the variable that holds the token, never the token itself. `--host 0.0.0.0` lets other containers reach the server; the default, `127.0.0.1`, takes calls only from inside its own container.
- `TV_KEY` goes only to `tv-server`. The Hermes container never holds it, so nothing there can read it, the model included.
- The token lets its holder call any command as any person, so give it only to these two containers. Hermes gets it from `TV_SERVER_TOKEN` in the `.env` file, so put the same value there.
- Compose fills each `${...}` from the shell or from a `.env` file beside `compose.yaml`. Keep that file readable only by the admin.

## Give the server a folder of login files

Some tools log in with files rather than one key, such as a saved session file and a client certificate. Keep those files in a folder beside `compose.yaml`, here `site-login`, and mount it read-only into the server's container only.

The server and each call's process run as `nobody`, so give the folder to user 65534 and make it readable only by that user:

```sh
sudo chown -R 65534:65534 site-login
sudo chmod -R u=rwX,go= site-login
```

Mount the folder in the server's service, and name it in a variable the tool reads:

```yaml
services:
  site-server:
    volumes:
      - ./site-login:/run/site-login:ro
    environment:
      SITE_LOGIN_DIR: /run/site-login
```

- The tool reads the files from the folder in `SITE_LOGIN_DIR` when a call runs, as `tv.py` reads `TV_KEY`.
- `:ro` stops a call from changing the files, so a session the site renews during a call is not saved. Replace the files on the host when the login expires, then restart the server with `docker compose restart site-server`.
- Mount the folder in the server's service only. The Hermes or gateway container never mounts it, so the model cannot read it.
- Keep the folder out of the app folder and out of Git, since anyone who holds the files is logged in.

## When the server stops

Each call's process ends at the call's deadline, or sooner when the client cancels the call. If the server itself stops, the container stops with it and takes any running call's process along. A started server prints nothing until its first call; `docker compose ps tv-server` shows whether it runs.

## List it in app.toml

In the app's `app.toml`, a tool behind an MCP server names the variables that hold its URL and token instead of a `path`:

```toml
[[tools]]
server_url_env = "TV_SERVER_URL"
server_token_env = "TV_SERVER_TOKEN"
tools_file = "tv.tools.json"
```

Both variables must be set where the app runs, which is the Hermes container. `start` passes both to the gateway, where the plugin reads them. [Check an app](check-an-app.md) writes the rest of the app.

To ask a person yes or no before the app calls a served command, list the command under `approve` in `app.toml`, such as `approve = ["set_volume"]`. The gateway asks the person and refuses the call without reaching the server on no, timeout or `/yolo`.

A call the server cannot finish comes back as a refusal:

- A server that is down, or that refuses the token, gives `not-ready`. For a command that changes something it adds `write: not-sent`, so trying again is safe.
- A call that passes its deadline gives `deadline-exceeded`. If a command that changes something had already started, its process is killed and the call gives `change-unknown`.
- A server that drops the connection after the call went out gives `change-unknown` for a command that changes something, and `unexpected` for one that does not.

## Send its files to the chat

A tool that returns files, such as `fetch.py` above, needs one folder that both containers mount. The server writes each file there. The NeuroKit plugin in the gateway sends it with the reply to the turn that asked, and keeps it unless `install.toml` names the tool in `delete_files_from`.

Make the folder beside `compose.yaml`, owned by the user that runs the gateway. `docker exec hermes id -u` prints that user's ID; this page uses 10000:

```sh
mkdir fetch-out
sudo chown 10000:10000 fetch-out
chmod 700 fetch-out
```

Mount the folder in both services. Run the server as the gateway's user, not `nobody`, so the gateway can delete what the server wrote once you turn deletion on:

```yaml
services:
  fetch-server:
    build: ./fetch-server
    init: true
    command:
      - sh
      - -c
      - >-
        FETCH_SERVER_TOKEN=$$(cat
        /run/secrets/fetch_server_token)
        exec setpriv --reuid=10000
        --regid=10000 --clear-groups
        neurokit mcp
        --host 0.0.0.0 --port 8000
        --token-env FETCH_SERVER_TOKEN
        --output-dir /srv/fetch-out
        fetch.py
    secrets:
      - fetch_server_token
    volumes:
      - ./fetch-out:/srv/fetch-out
  hermes:
    volumes:
      - ./fetch-out:/srv/fetch-out
```

- Build `fetch-server` and make its token as for `tv-server` above, and keep the token file owned by the admin. User 10000 then cannot read it, just as `nobody` cannot.
- Each call's process also runs as user 10000, so it can read the folder, which holds the files that other calls returned.

Then name the folder in `install.toml`, as the gateway's container mounts it:

```toml
[tool_output_dirs]
fetch = "/srv/fetch-out"
```

- The key is the tool's name, the first argument of its `Tool`. `start` lets Hermes send files only from these folders.
- The check refuses a files tool that has no entry here, with a line such as `install.toml: tool_output_dirs: fetch returns files but has no output folder, so its files cannot reach the chat`.

What the person and the model see:

- Each file goes out only with the reply to the turn that asked for it. A file link that the model writes itself is taken out of the reply.
- A file over NeuroKit's 20 MiB limit for Discord is not sent. The reply gets a line such as `clip.mp4 is 31.5 MiB, over NeuroKit's 20 MiB limit for Discord, so it was not sent.` instead.
- The model sees each file's name and size, and whether it was sent, but never its path.

The gateway keeps every file a tool returns, so delete them yourself when the folder fills up. To have the gateway delete a tool's files instead, name the tool at the top of `install.toml`, above its first table:

```toml
delete_files_from = ["fetch"]
```

- The gateway then lists each file that tool returns in `kit.db`, and deletes it within 10 minutes after it turns an hour old. It never deletes a file it did not list.
- A file listed before you take the tool out of `delete_files_from` still goes an hour after it came back.
- The check refuses a name with no `[tool_output_dirs]` entry, with a line such as `install.toml: delete_files_from: fecth has no output folder in tool_output_dirs`.

At the first start with this version, a `kit.db` that already exists in `data_dir` is copied to `kit.db.before-v1` beside it. A new install gets no copy.

## Serve it to an agent outside NeuroKit

A tool server runs each call as a person, and a NeuroKit app says which person is asking. An agent that is not a NeuroKit app, such as your own Hermes agent, cannot say, so the server refuses its calls. Start the server with `--person` and `--app`, and it runs every call as that one person:

```sh
neurokit mcp --host 0.0.0.0 --port 8000 \
  --token-env TV_SERVER_TOKEN \
  --person owner --app hermes tv.py
```

Anyone with the token can call this server, and every call acts as that person. Use it only for an agent that one person uses. Do not list this server in a NeuroKit app's `app.toml`, or everyone in the app would act as that person.

The agent's MCP client needs only the URL and the token. In Hermes's `config.yaml`:

```yaml
mcp_servers:
  tv:
    url: http://tv-server:8000/mcp
    headers:
      Authorization: "Bearer <token>"
```

Details for tool writers:

- A command sees the person as `call.person` and the app as `call.app`. Its conversation is `mcp`, and its way in is `chat`.
- The person is a plain name, not looked up in a people file.
- The server ignores any person a call names.
- Each call gets the command's own `deadline_ms`, because the agent does not send a deadline the way a NeuroKit app does.

## Check it

`neurokit gateway start` runs this check each time the app starts, and a refusal stops the gateway container. `neurokit logs` shows the refusal line, and `neurokit status` shows the gateway as stopped.

The check refuses an unset or empty `TV_SERVER_URL` or `TV_SERVER_TOKEN` by name, such as `tv-app/app.toml: tools.0: TV_SERVER_URL is unset or empty, so the app cannot reach its MCP server`. It does not call the server, so a clean check does not mean the server is up.

When the server refuses to start, it exits 1 and prints one line that starts with `neurokit mcp:`, such as `neurokit mcp: TV_SERVER_TOKEN is unset or empty`. Read the container's log with `docker compose logs tv-server`.

A wrong or missing flag makes it exit 2 and print its `usage: neurokit mcp ...` line instead. `--person` or `--app` alone, or an empty one, exits 2 with `neurokit mcp: --person and --app go together, and neither may be empty`.
