# neurokit

neurokit is the Python package that guards the boundary between an AI assistant's command-line tools and the broker containers that hold their credentials. Each tool lists its commands in a `manifest.json`.

In a broker container, `neurokit serve` checks every request against that manifest and runs the tool's handler program for it, in its own process group and under a hard deadline. On the assistant's side, the `neurokit` command and `neurokit.call` are the client: see [Calling a broker](#calling-a-broker).

`1.0.0` is neurokit's first all-Python version. [Moving from v0.1.0](#moving-from-v010) says what changed, and [Layout](#layout) lists what each part holds.

[How a request travels](docs/explanation/request-lifecycle.md) follows one request through the broker and its handler, including what happens when the client hangs up, the deadline passes or the broker stops.

## Terms

- **Broker:** the HTTP server in a tool's container. It holds the tool's credentials; the assistant's container, where the CLI runs, holds none.
- **Handler:** the tool's own program. The broker runs it once per request. It reads its arguments as one JSON object on stdin and writes its answer on file descriptor 3, the answer pipe.
- **Manifest:** a tool's `manifest.json`. It lists the tool's commands, their arguments and their limits: `max_handlers`, the most handlers that run at once, for the whole tool, and `deadline_ms`, `max_body_bytes` and `max_response_bytes` for each command.
- **Slot:** each handler uses memory, about 67 MiB for a real one, so a tool runs at most `max_handlers` handlers at once, one per slot. A command takes one slot while its handler runs and waits when none is free; a `lock: write` command takes every slot, so it runs alone.
- **Spec version:** one number, `spec` in the manifest, that versions both the manifest format and the HTTP wire between client and broker. The client sends it in the `Neurokit-Spec` header on every command request. A broker on another version replies `spec-mismatch` and runs nothing; the fix is to rebuild the older image.
- **`mutating` and `lock: write`** are separate settings: `mutating: true` means the command changes something outside the broker, so its replies carry a `write` field. `lock: write` means the command runs alone, with no other handler running. A mutating command without `lock: write` runs beside reads.
- **`write`** says whether a mutating command's change reached the provider, the outside service the tool talks to: `verified` (the provider is confirmed to match the request), `sent` (the request reached the provider, but its state is not confirmed), `not-sent` (nothing reached the provider) or `unknown`.
- **`change-unknown`** is the error code that comes with `write: unknown`: the change may or may not have happened, so read the provider's state before doing anything else.
- **Approval label:** an optional `approval` field of up to 200 characters, such as `policy:fantasy-autofix`, that a command with `approval: true` accepts. It is only a record: the broker writes it to the audit log entry and removes it before the handler runs, so no tool can treat it as permission.
- **Audit log entry:** the `audit` entry the broker logs for every mutating command that reached its handler, whether it succeeded or failed: the request ID, command, approval label, code and `write`.
- **`not-sent` must never be a guess.** Callers treat it as safe to retry, so the broker sends it only when it refused a request before any handler ran, or when the handler itself reported it. The client sends it only when it never sent the request.

## Calling a broker

`neurokit call <manifest> <command> <json>` sends one command, with its arguments as one JSON object, to the broker at the URL in the variable that the manifest's `broker_url_env` names. A Python CLI runs it instead of making its own HTTP calls.

It prints one JSON object on stdout: the broker's reply, or a body the client built. It exits 0 for a result, 1 for an error, with one line on stderr, and 2 for bad arguments, which it checks before sending anything.

A mutation that gets no usable reply after connecting is `change-unknown`, because the broker may already have run it. It is `broker-unavailable` with `write: not-sent` only when the client never connected. A mutation reply whose `write` does not show whether the change happened is printed as `change-unknown` too.

`neurokit run <manifest> <command> --flags` sends the same request with flags built from the manifest: `slot_id` becomes `--slot-id`, a boolean is a bare flag, and a list is a repeated flag. An object, or a list of objects or lists, needs `call`. Both print and exit the same way.

`neurokit health <manifest>` asks the broker's `/readyz` and waits at most 3 s. When the URL variable is unset or empty, it asks `http://127.0.0.1:8080`, where `serve` listens inside a broker container. Its output and exit status follow `call`'s.

`neurokit help <manifest>` lists the commands, and `neurokit help <manifest> <command>` lists one command's flags; `--help` after a command prints that command's flags. With no manifest, `help` prints the version and the usage line.

## Python tools

`python/neurokit` is a Python library for writing a tool as plain functions; it writes the tool's manifest and answers the broker's requests, so the tool has no code of its own for either. uv installs the library with the `neurokit` command and pydantic. The distribution is `neurokit-broker`, and it needs Python 3.12 or later.

[Write a Python tool](docs/how-to/write-a-python-tool.md) builds a small tool from start to finish: its commands, its manifest, a caller and tests against a real broker.

A tool module defines one `Broker`. Each command is a function. The command's name is the function's name with `_` changed to `-`, so `save_greeting` becomes `save-greeting`.

Every argument needs a type hint. A `str` needs `Field(max_length=...)`, an `int` needs `Field(ge=..., le=...)`, and a list needs `Field(max_length=...)`, because the broker checks these limits before your code runs. An object argument is a `TypedDict`, and the function gets a dict.

`Field(min_length=1)` on a `str` makes the broker refuse empty text. Text of only spaces still passes, so a function that needs non-blank text checks for that itself.

A default value on the parameter makes the argument optional; `Field(default=...)` is refused. A parameter typed `X | None = None` is an optional `X`, so the function gets a value or `None`; any other union is refused.

```python
from typing import Annotated

from neurokit import Broker
from pydantic import Field

broker = Broker(
    "greeter",
    broker_url_env="GREETER_URL",
    max_handlers=1,
)


@broker.command(
    deadline_ms=5_000,
    max_body_bytes=1_000,
    max_response_bytes=1_000,
)
def greet(
    name: Annotated[str, Field(max_length=20)],
) -> dict:
    return {"greeting": f"hello {name}"}
```

Import `Done`, `Fail` and the `write` values from `neurokit`.

A function returns its result, or raises `Fail(code, message)` for a failure the caller should understand. Any other exception is a crash: the caller gets `unexpected` (`change-unknown` for a mutating command), and the traceback goes only to the broker's log.

`code` must be a shared code, one of `invalid-request`, `forbidden`, `not-found`, `unexpected`, `provider-unavailable`, `provider-rejected`, `change-unknown` and `verification-failed`, or one listed in the command's `errors=[...]`. Any other code reaches the caller as `unexpected`.

A mutating command (`mutating=True`) returns `Done(result, write=VERIFIED)` once it has confirmed the change, or `Done(result, write=NOT_SENT)` when it sent nothing, such as for a preview. A failure raises `Fail(..., write=NOT_SENT)` or `Fail(..., write=SENT)`, and `verification-failed` needs `SENT`.

Any other pairing reaches the caller as `change-unknown`: a plain return value, a `Done` with `SENT` or no `write`, a `Fail` with `VERIFIED` or no `write`, or `verification-failed` without `SENT`.

`python -m neurokit manifest greeter manifest.json` imports the module `greeter` and writes its manifest. Commit the file next to the code. If a type hint has no place in the manifest, such as `Field(pattern=...)`, the command prints one line naming the parameter and writes no file.

`neurokit tools greeter.py` writes `greeter.tools.json`, the tools file an app reads, from the same module. It also needs a `title` on each command, such as `@broker.command(title="Greet someone", ...)`, and refuses a command without one.

In the broker container, `neurokit serve manifest.json` runs `python3 -m neurokit handle greeter` for each request. So `python3` must have this library installed and must be able to import `greeter`, for example from the folder `serve` starts in or through `PYTHONPATH`.

`serve` listens on `0.0.0.0:8080` by default. `neurokit serve --listen 127.0.0.1:9000 manifest.json` listens on another address. Port 0 takes a free port, which the `serve_start` log entry shows as `addr`.

`@broker.check` marks a function that `serve` runs once at start, such as reading a secret. If it raises, `serve` stops with the exception's last line as the reason.

On the caller's side, `neurokit.call(...)` sends the request from inside the caller's process; no command on `PATH` is involved. The variable that `broker_url_env` names, here `GREETER_URL`, must hold the broker's URL, as "Calling a broker" above describes.

It returns what the function returned (a `Done` for a mutating command). On an error, from the function, the broker or the client's own argument checks, it raises `Fail`. An argument passed `None` is left out, as if not given.

A `Fail` whose `code` is not in `neurokit.SHARED_CODES` came from the command's `errors=[...]`. If no usable reply arrives, `call` raises `Fail` with `broker-unavailable`. A mutating command that loses its reply after connecting gets `change-unknown` instead, with `write` set to `unknown`, as [Calling a broker](#calling-a-broker) explains.

```python
import neurokit

result = neurokit.call(
    "/opt/greeter/manifest.json",
    "greet",
    name="Ann",
)
```

A tool's own tests can run its real broker with `neurokit.testing.serve_broker`. It starts the broker as a Python child process on a free local port and yields the URL, which the test puts in the `broker_url_env` variable:

```python
from neurokit.testing import serve_broker

with serve_broker("manifest.json") as url:
    monkeypatch.setenv("GREETER_URL", url)
```

## App provider mode

App provider mode runs an app on the Hermes agent for people who reach it through a chat app, such as Discord. `init` writes the app's setup, `check` reads it, and `start` runs the app inside the Hermes container. None of them installs Hermes.

You need Python 3.12 or later and neurokit installed from a clone of this repository, as [Set up and check an app](docs/how-to/check-an-app.md) shows; the v1.0.0 release has no `app-provider` command.

`neurokit app-provider init <app folder> --chat-app <name> --token-env <VAR> --admin-id <id>` writes `app.toml` and `install.toml`, plus `people.toml` only if the host has none, then checks them. `neurokit app-provider check <app folder>` reads the same three files and prints one line per problem. [Set up and check an app](docs/how-to/check-an-app.md) runs init and fixes what the check reports, step by step.

`neurokit app-provider start <app folder>` checks the app the same way, writes Hermes's settings and runs Hermes's gateway, which connects the chat app's bot to Hermes. [Start an app in Discord](docs/how-to/start-an-app-in-discord.md) takes the sample app from a new Discord bot to a running app.

`neurokit app-provider write-people <people file> --chat-app <name> --ids-env <VAR>` writes `people.toml` from a variable's comma-separated IDs, the first as admin, and `channels_env` in `install.toml` takes the channels from a variable. `docker/gateway/Dockerfile` builds a gateway-only image on the hermes-agent image you name. [Run an app with Docker Compose](docs/how-to/run-an-app-with-compose.md) uses all three.

`neurokit --help` lists every subcommand with one line on what it does.

## Serving tools to NeuroKit's plugin

`neurokit mcp` serves tool files over HTTP from the tool's own container, so the tool's secret stays out of the app's container. It checks a token on every call and runs each call in its own process, which it kills at the call's deadline. It needs the `mcp` extra, which a clone installs until the next release.

Its caller is the NeuroKit plugin in the gateway: `neurokit app-provider start` runs an app that lists such a tool, and the plugin calls its server as the asking person. [Serve a tool over MCP](docs/how-to/serve-a-tool-over-mcp.md) writes such a tool and starts its server.

## Layout

The distribution is `neurokit-broker`, and its command is `neurokit`. Each part owns one concern:

- `python/neurokit`: the library: writes a tool's manifest, answers broker requests for a tool module through `python -m neurokit handle`, and calls a broker in process with `neurokit.call`.
- `python/neurokit/cli`: the `neurokit` command: `app-provider`, `auth`, `serve`, `run`, `call`, `help`, `health`, `tools` and `mcp`.
- `python/neurokit/server`: the broker: routes and HTTP statuses, body and reply caps, handler slots and locks, one handler process, and the JSON log lines.
- `python/neurokit/testing.py`: runs a real broker for a tool's own tests.
- `python/neurokit/app/app_provider.py`: app provider mode: `neurokit app-provider check`, `init`, `start` and `write-people`.
- `python/neurokit/app/auth_commands.py`: `neurokit auth place`, `grant` and `admin`, which register a bot's places, and add each person who posts a one-time code.
- `python/neurokit/app/app_runtime.py`: what `start` does after the check: writes the Hermes profile and runs the gateway.
- `python/neurokit/app/config.py`: reads `app.toml`, `install.toml` and `people.toml`.
- `python/neurokit/gateway`: the gateway to chat apps, which runs on Hermes: `CHAT_APPS` and `CHAT_APP_BLOCKS`, the two tables that name a chat app, the profile writer, and the plugin Hermes loads to offer an app's tools.
- `python/tests`: the tests; `python/tests/parity/golden/` holds each spec 1 case's saved reply and log entries. `python/tests/sample-app/` is the app the check, start and plugin tests run on.
- `docker/gateway`: the Dockerfile of a gateway-only image, which runs one app with `start`.
- `test/container`: runs `serve` in a tool-shaped Docker image.
- `.github/scripts/tag-version.sh`: tags a new version on `main`; `test/tag-version` tests it.

Modules import in one direction only. `python/tests/test_imports.py` lists what each module may import, and fails when a module imports outside its row or has no row at all.

## Moving from v0.1.0

`v1.0.0` replaces the Go binary with the Python package. Install it with uv, as the Install section of `docs/how-to/write-a-python-tool.md` shows, and the `neurokit` command arrives with the library. Never install by the bare name `neurokit`, which an unrelated PyPI project uses.

A caller that only runs the `neurokit` command may use `uv tool install`, which keeps the library in an environment of its own. A broker container must instead install the library inside the `python3` that runs its handlers, because a handler built with the library runs as `python3 -m neurokit handle`.

In the image, run `uv init --bare` and `uv add` the library, then put the environment's `bin` folder first on `PATH`. `test/container/Dockerfile` does this.

Manifests and handler programs do not change. Scripts that call `run` or `serve` need two dashes on each flag, so `-listen` becomes `--listen`. A flag value that starts with `-` goes after an equals sign, as in `--name=-x`.

To go back, run the Install commands of `docs/how-to/write-a-python-tool.md` at tag `v0.1.0`; nothing else moves back.

## Agent skills

The [skills](skills/README.md) folder holds skills that help a coding agent build an app on neurokit: wrap a tool, keep its secret, start a Discord bot, host the app and find out why it won't start. Its README says which skill to load for each task and how an app's repository installs them.

## Development

Run lint, the format check and the tests, all with uv. CI's python job runs these commands too, but it runs the tests twice, once without the `mcp` extra:

```sh
uvx ruff@0.14.14 check python
uvx ruff@0.14.14 format --check python
uv run --python 3.12 \
  --with-editable "./python[mcp]" \
  --with pytest==9.1.1 \
  python -m pytest python/tests
```

The pytest and ruff pins follow the python job in `.github/workflows/ci.yml`, so a new release cannot change the checks. That job also pins fastmcp and pydantic; install its versions too when a test here disagrees with CI. CI runs the checks on every pull request and every push to `main`.

After the checks pass on a push to `main`, the `tag` job tags `v<version>` from `python/pyproject.toml` when that tag does not exist yet. It never moves a tag. Its test needs Python 3.11 or later and runs with `sh test/tag-version/run.sh`.

The container test needs Docker on Linux: `sh test/container/run.sh`. It runs `serve` in a Python image with a real handler, and checks that `serve` refuses to start without an init process, leaves no processes behind and stops quickly on `docker stop`. It prints each request's time; CI runs it as the `container` job.

## License

neurokit is licensed under the MIT license. See [LICENSE](LICENSE).
