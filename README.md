# neurokit

neurokit is a Python package for writing an AI assistant's tools as plain functions and running them for a NeuroKit app. Each tool names its commands and their limits, and neurokit checks every call against them before the tool's code runs.

If you run a NeuroKit chat bot, [Look after a running app](docs/how-to/look-after-an-app.md) shows the commands you use each day. It also shows how to run the bot's model on your own computer, free and with no account.

A tool that holds a credential runs behind `neurokit mcp` in its own container, so the credential stays out of the container where the model works. NeuroKit 2.0.0 has no broker: a tool that a broker serves stays on NeuroKit 1.x.

[Layout](#layout) lists what each part holds.

In `2.0.0` the `neurokit` command looks after NeuroKit apps, and drops the broker commands. The [release notes](docs/release-notes/2.0.0.md) list each removed command, and the [CLI reference](docs/reference/cli.md) lists each command.

## Terms

- **Handler:** the process that `neurokit mcp` starts for one call of a command. It reads its arguments as one JSON object on stdin and writes its answer on file descriptor 3, the answer pipe.
- **Manifest:** a tool's commands, their arguments and their limits, which neurokit builds from the tool file: `max_handlers`, the most handlers that run at once, for the whole tool, and `deadline_ms`, `max_body_bytes` and `max_response_bytes` for each command.
- **Slot:** each handler uses memory, about 67 MiB for a real one, so a tool runs at most `max_handlers` handlers at once, one per slot. A command takes one slot while its handler runs and waits when none is free; a `lock: write` command takes every slot, so it runs alone.
- **`mutating` and `lock: write`** are separate settings: `mutating: true` means the command changes something outside the tool or a person's data in tool state, so its replies carry a `write` field. `lock: write` means the command runs alone, with no other handler running. A mutating command without `lock: write` runs beside reads.
- **`write`** says how far a mutating command's change got: `verified` (confirmed on the outside service or saved to tool state), `sent` (sent to the service, but not confirmed), `not-sent` (nothing went out) or `unknown`.
- **`change-unknown`** is the error code that comes with `write: unknown`: the change may or may not have happened, so read the provider's state before doing anything else.
- **`not-sent` must never be a guess.** Callers treat it as safe to retry, so neurokit sends it only when it refused a call before any handler ran, or when the handler itself reported it.

## Python tools

`src` holds the `neurokit` package, a Python library for writing a tool as plain functions; it checks each call's arguments against the type hints and writes the answer, so the tool has no code of its own for either. uv installs the library with the `neurokit` command and pydantic. The distribution is `neurokit` too, and needs Python 3.12 or later.

Install it from this repository, by a path or a URL. The name `neurokit` on PyPI belongs to another project, so a requirement that gives only the name installs the wrong package.

[Write a Python tool](docs/how-to/write-a-python-tool.md) builds a small tool from start to finish: its commands and its tests.

A tool module defines one `Tool`. Each command is a function. The command's name is the function's name with `_` changed to `-`, so `save_greeting` becomes `save-greeting`.

Every argument needs a type hint. A `str` needs `Field(max_length=...)`, an `int` needs `Field(ge=..., le=...)`, and a list needs `Field(max_length=...)`, because neurokit checks these limits before your code runs. An object argument is a `TypedDict`, and the function gets a dict.

A `Literal[...]` of strings, whole numbers or booleans needs no `Field` limit; neurokit checks each call against those choices. `Field(description=...)` and Python defaults go into the tools file for the model.

`Field(min_length=1)` on a `str` makes neurokit refuse empty text. Text of only spaces still passes, so a function that needs non-blank text checks for that itself.

A default value on the parameter makes the argument optional. It must be a JSON value, such as `10`, `"all"` or `()`, and `Field(default=...)` is refused. A parameter typed `X | None = None` accepts an omitted argument or JSON `null` and passes `None`; a `None` default on any other type, and any other union, is refused.

```python
from typing import Annotated

from neurokit import Tool
from pydantic import Field

tool = Tool(
    "greeter",
    max_handlers=1,
)


@tool.command(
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

A function returns its result, or raises `Fail(code, message)` for a failure the caller should understand. Any other exception is a crash: the caller gets `unexpected` (`change-unknown` for a mutating command), and the traceback goes only to the log of the process that ran the command.

`code` must be a shared code, one of `invalid-request`, `forbidden`, `not-found`, `unexpected`, `provider-unavailable`, `provider-rejected`, `change-unknown` and `verification-failed`, or one listed in the command's `errors=[...]`. Any other code reaches the caller as `unexpected`.

A mutating command (`mutating=True`) returns `Done(result, write=VERIFIED)` once it has confirmed the change, or `Done(result, write=NOT_SENT)` when it sent nothing, such as for a preview. A failure raises `Fail(..., write=NOT_SENT)` or `Fail(..., write=SENT)`, and `verification-failed` needs `SENT`.

Any other pairing reaches the caller as `change-unknown`: a plain return value, a `Done` with `SENT` or no `write`, a `Fail` with `VERIFIED` or no `write`, or `verification-failed` without `SENT`.

A limit that neurokit cannot check, such as `Field(pattern=...)`, is refused with one line naming the parameter when the tool is loaded.

`neurokit tools greeter.py` writes `greeter.tools.json`, the tools file an app reads, from the same module. It also needs a `title` on each command, such as `@tool.command(title="Greet someone", ...)`, and refuses a command without one.

## App provider mode

App provider mode runs an app on the Hermes agent for people who reach it through a chat app, Discord or Matrix. `neurokit init` writes the app's setup, and the app's image runs it with `neurokit gateway start`. None of them installs Hermes.

You need Python 3.12 or later and neurokit installed from a clone of this repository, as [Set up and check an app](docs/how-to/check-an-app.md) shows.

`neurokit init <app folder> --chat-app <name> --token-env <VAR>` writes `app.toml` and `install.toml`, then prints the `neurokit auth` steps the app needs before it starts. [Set up and check an app](docs/how-to/check-an-app.md) runs init and fixes what the check reports, step by step.

`neurokit gateway start <app folder>` checks the app, prints one line per problem, then writes Hermes's settings and runs Hermes's gateway, which connects the chat app's bot to Hermes. [Start an app in Discord](docs/how-to/start-an-app-in-discord.md) takes the sample app from a new Discord bot to a running app.

`neurokit app add` saves where an app runs, on this machine or over ssh. `neurokit auth` then picks the bot's channels and its people, and `status`, `logs`, `restart` and `invite` look after the running app.

`docker/gateway/Dockerfile` builds a gateway-only image on the hermes-agent image you name. [Run an app with Docker Compose](docs/how-to/run-an-app-with-compose.md) uses them all, and [Run an app on Matrix](docs/how-to/run-an-app-on-matrix.md) changes it for a Matrix bot.

`neurokit --help` lists every command, and the [CLI reference](docs/reference/cli.md) gives each one's usage and an example.

## Serving tools to NeuroKit's plugin

`neurokit mcp` serves tool files over HTTP from the tool's own container, so the tool's secret stays out of the app's container. It checks a token on every call and runs each call in its own process, which it kills at the call's deadline. It needs the `mcp` extra, which a clone installs until the next release.

Its caller is the NeuroKit plugin in the gateway: `neurokit gateway start` runs an app that lists such a tool, and the plugin calls its server as the asking person. [Serve a tool over MCP](docs/how-to/serve-a-tool-over-mcp.md) writes such a tool and starts its server.

## Layout

The distribution, its package and its command are all named `neurokit`. `src` is the `neurokit` package itself, so `src/auth/grant.py` is the module `neurokit.auth.grant`.

The layout follows the commands: each command is one module, and `app` and `auth` are folders with one file per sub-command. Each folder has one reason to exist:

- `src/tool.py`, `answer.py`, `context.py` and `manifest.py`: the library a tool author's code loads. It imports no command, app or gateway code, so a tool image needs none of them.
- `src/init.py`, `status.py`, `logs.py`, `restart.py`, `invite.py`, `mcp.py` and `tools.py`: one module per command. `status`, `logs` and `invite` each hold the half that runs on your machine and the half that runs in the app's image.
- `src/cli`: what every command shares. `main.py` picks the command, `commands.py` holds the command table and every usage text, `transport.py` runs docker compose here or over ssh, and `reference.py` writes docs/reference/cli.md.
- `src/app`: the `neurokit app` sub-commands `add.py`, `list.py`, `show.py`, `rm.py` and `default.py`, which share `apps_file.py`. The other modules run an app's commands, and `config.py` reads `app.toml`, `install.toml` and `people.toml` for them.
- `src/auth`: `place.py`, `grant.py`, `admin.py` and `revoke.py`, one per `neurokit auth` sub-command. `command.py` routes to them and holds what they share, in a half that runs on your machine and a half that runs in the app's image.
- `src/gateway`: `start.py` is `neurokit gateway start`. The other modules are what the running gateway loads on Hermes: the chat app tables, the profile writer, and the plugin that offers an app's tools.
- `src/access`: proves who owns a chat account before a bot lets them in. It imports nothing else from neurokit, so its rules can be read and tested alone.
- `src/server`: what `neurokit mcp` keeps of the broker: the manifest and reply formats, handler slots and locks, one handler process, and the JSON log lines.
- `tests`: the tests. `tests/sample-app/` is the app the check, start and plugin tests run on.
- `docker/gateway`: the Dockerfile of a gateway-only image, which runs one app with `gateway start`.
- `docs`: the pages people read: the how-to guides, the release notes, and the CLI reference that `reference.py` writes. `tests/test_docs.py` keeps them readable on a phone.
- `skills`: the skills a coding agent loads to build an app on neurokit. They sit outside `src`, so an install of neurokit does not carry them.
- `.github/scripts/tag-version.sh`: tags a new version on `main`; `tests/tag-version` tests it.

`tool.py` and `tools.py` differ by one letter. `tool.py` holds the `Tool` class, and `tools.py` is the `neurokit tools` command, which writes a tools file.

Only the `neurokit` module itself is public. Import `Tool`, `Call`, `Done`, `Fail`, `Files` and the `write` values from it, as in `from neurokit import Tool`. Every other module, such as `neurokit.tool` or `neurokit.app.config`, is internal and may move in any release.

Modules import in one direction only. `tests/test_imports.py` has a row for every module, and fails when a module imports outside its row or has no row. Import a function from `app/list.py`, never the module by its bare name, which would hide Python's `list`.

## Agent skills

The [skills](skills/README.md) folder holds skills that help a coding agent build an app on neurokit: design the app, wrap a tool, keep its secret, start a Discord bot, host the app and find out why it won't start. Its README says which skill to load for each task and how an app's repository installs them.

## Development

Run lint, the format check and the tests, all with uv. CI's python job runs these commands too, but it runs the tests twice, once without the `mcp` extra:

```sh
uvx ruff@0.14.14 check src tests
uvx ruff@0.14.14 format --check src tests
uv run --python 3.12 \
  --with-editable ".[mcp]" \
  --with pytest==9.1.1 \
  python -m pytest tests
```

The tests import the installed package, which `--with-editable` provides, since the repository root holds no folder named `neurokit`.

The pytest and ruff pins follow the python job in `.github/workflows/ci.yml`, so a new release cannot change the checks. That job also pins fastmcp and pydantic; install its versions too when a test here disagrees with CI. CI runs the checks on every pull request and every push to `main`.

After the checks pass on a push to `main`, the `tag` job tags `v<version>` from `pyproject.toml` when that tag does not exist yet. It never moves a tag. Its test needs Python 3.11 or later and runs with `sh tests/tag-version/run.sh`.

## License

neurokit is licensed under the MIT license. See [LICENSE](LICENSE).
