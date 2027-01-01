# Skills for building NeuroKit apps

These skills help a coding agent build a NeuroKit app: a chat bot
whose model calls the app's own tools. Each skill says what to decide
and in what order, and links the how-to page that holds the exact
steps.

They are not the skills an app gives its chat model. Those live in
the app's own `skills/` folder, as the wrap-neurokit-tool skill says.

## Which skill to load

| Task | Skill | How-to page |
| --- | --- | --- |
| Plan an app's folders, commands, data, replies and replay harness before its tools | `design-neurokit-app` | [Write a Python tool](../docs/how-to/write-a-python-tool.md), [Set up and check an app](../docs/how-to/check-an-app.md), [Serve a tool over MCP](../docs/how-to/serve-a-tool-over-mcp.md) |
| Turn a script into a tool the model calls | `wrap-neurokit-tool` | [Write a Python tool](../docs/how-to/write-a-python-tool.md) |
| Keep a login, API key or folder of login files away from the model | `keep-neurokit-secret` | [Serve a tool over MCP](../docs/how-to/serve-a-tool-over-mcp.md) |
| Make the app folder, its Discord or Matrix bot and its Compose files | `host-neurokit-app` | [Set up and check an app](../docs/how-to/check-an-app.md), [Start an app in Discord](../docs/how-to/start-an-app-in-discord.md), [Run an app with Docker Compose](../docs/how-to/run-an-app-with-compose.md), [Run an app on Matrix](../docs/how-to/run-an-app-on-matrix.md) |
| Let the model call an MCP server someone else wrote | `import-an-existing-mcp-server` | [How to import an existing MCP server](../docs/how-to/import-an-existing-mcp-server.md) |

## The usual order for a new app

0. `design-neurokit-app`: the repository's layout, the commands, and
   the chats the replay harness runs.
1. `wrap-neurokit-tool`: one tool per script, with its tools file
   and tests.
2. `keep-neurokit-secret`: only when a tool needs a login or a key.
3. `host-neurokit-app`: the app folder, its setup files, and the
   Compose files that run the app for good.

## Install the skills in an app's repository

An app's repository installs these skills from neurokit with the
[skills](https://github.com/vercel-labs/skills) command, and never
keeps its own copy. A copy goes stale when neurokit changes. Run this
in the app's repository, with Node.js 22.20 or later:

```sh
npx skills add henrico813/neurokit --skill '*'
```

- The command asks which coding agents to install for, such as
  OpenCode, Claude Code or Codex, and puts the skills in each one's
  skills folder.
- Commit `skills-lock.json`, which records the neurokit commit and a
  hash of each skill.
- Add the folders the skills went to, such as `.agents/skills/`, to
  `.gitignore`. A fresh clone gets them back with
  `npx skills install`.
- `npx skills update` moves the skills to neurokit's newest commit.
