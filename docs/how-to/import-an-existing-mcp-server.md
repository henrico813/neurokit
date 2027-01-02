# How to import an existing MCP server

## Overview

This page shows how to import an MCP server that someone else wrote into a NeuroKit app, such as Playwright MCP or a community server for a home automation hub. The server's tools become commands your chat model can call, with no tool code of your own.

The server answers in plain MCP. It sends text for a result and an error flag for a refusal, but no write state and no error code. So you keep a copy of its tool list in your app and declare what a refusal means.

NeuroKit never discovers tools on its own. The file you commit is the file the app offers.

Import a server when its tools should reach the model nearly as they are. A tools file can hold declarations, but only code can hold rules.

When a command needs your own rules, such as refusing certain links or renumbering results, write a Python tool that calls the server itself, as [Write a Python tool](write-a-python-tool.md) shows. Then give the model only your commands.

The server cannot return files. When a command should give a screenshot or a saved page, it must return a link to the file. Otherwise write the tool yourself and serve it as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows.

## Procedure

### Import the tool list

Start the server somewhere you can reach. Then run the import from your app's folder.

```sh
neurokit mcp import \
  http://127.0.0.1:8931/mcp \
  --out playwright.tools.json
```

When the server checks a bearer token, put the token in a variable and name it with `--token-env`, such as `--token-env BROWSER_MCP_TOKEN`.

The import makes one `tools/list` call and writes every tool with an empty `mcp` block. It prints each command whose block is still empty, because an empty block is a decision you have not made.

Review the file before you commit it. A rename or a changed schema reaches your app only when you run the import again and read the diff.

Running the import again writes the whole file from scratch. Every `mcp` block comes back empty, every `readOnlyHint` comes back as the server gives it, and every command you removed comes back.

Commit your edited file first, then run the import, and restore your edits from the diff. A renamed command comes back under its new name, so copy the old name's edits to it.

### Declare what a refusal means

Each mutating command's `mcp` block answers the questions the server cannot. This block is for Playwright MCP's `browser_navigate`.

```json
"mcp": {
  "failure_code": "browser-refused",
  "failure_write": "unknown"
}
```

The block says `unknown` because Playwright refuses a bad link only after the browser has tried to open it.

- `failure_code` is the code your app shows when the server refuses. Name it for the reason the person should see.
- `failure_write` is the write state after a refusal. Say `not-sent` only when the server checks its arguments before it changes anything. When you cannot tell, say `unknown`.

Callers retry a `not-sent` change, so a wrong `not-sent` can repeat the change, such as a second delete.

Either key may stay out. Without `failure_code`, a refusal's code is `unexpected`. Without `failure_write`, its write state is `unknown`.

A mutating command that succeeds is always `unknown`, which tells the person the change may or may not have happened. The server does not read its change back, so NeuroKit never calls its answer `verified`.

Each mutating call writes one audit row, even when the call is lost. A lost call also says the change may or may not have happened.

The tools file also carries `readOnlyHint` for each command. A read-only command writes no audit row and has no write state, so mark a command read-only only when it changes nothing. A mutating command marked read-only loses its audit row.

### Point app.toml at the server

Add an entry with `kind = "mcp"` to `app.toml`.

```toml
[[tools]]
kind = "mcp"
server_url_env = "BROWSER_MCP_URL"
server_token_env = "BROWSER_MCP_TOKEN"
tools_file = "playwright.tools.json"
```

Set the two variables where the gateway runs, such as the gateway service's `environment:` in `compose.yaml`, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows. The URL must be one the gateway can reach.

Inside a container, `127.0.0.1` is the container itself. So run the server as its own compose service and use its service name, such as `http://browser-mcp:8931/mcp`.

The gateway sends the token as a bearer token on every call. It refuses to load a tool whose token variable is unset or empty. When the server has no auth of its own, set the variable to any value, such as `none`.

A server with no auth trusts anyone who reaches it, so the network is its only boundary. Leave out `ports:` in its service, so only containers on the same compose network reach it.

The server is not told how much time the call has left. NeuroKit waits up to three seconds past the call's deadline before it gives up. The deadline is 120 seconds, unless `[tool_call_seconds]` in `install.toml` names the tool, as [How a call travels](serve-a-tool-over-mcp.md#how-a-call-travels) shows.

To ask a person yes or no before the app calls an imported command, list its name under `approve` in `app.toml`. The gateway asks the person and refuses the call without reaching the server on no, timeout or `/yolo`, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows.

### Check what reaches the model

The model gets these as the server wrote them.

- Each command's title, description and input schema, from the tools file
- Each reply's text, cut at 64 KiB
- Each refusal's text, as the failure's message

A server that reads web pages can return text that the page's author wrote, including instructions aimed at the model. A refusal's text can also hold anything the server put in it. Import only servers whose output you are willing to show the model, and read the descriptions in the tools file before you commit it.

A server that fetches pages the model picks makes open web requests, so keep it out of an app that holds private data, as [Where a tool runs](write-a-python-tool.md#where-a-tool-runs) says.

## Conclusion

The app now offers the server's commands to the model, as your committed tools file declares them. When the server ships a rename or a schema change, run the import again as "Import the tool list" says.
