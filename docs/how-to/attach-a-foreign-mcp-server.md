# Attach a Foreign MCP Server

This page points a NeuroKit app at an MCP server that someone else wrote, such as Playwright MCP or a community server for a home automation hub. The server's tools become commands your chat model can call, with no tool code of your own.

A foreign server answers in plain MCP: text for a result, and an error flag for a refusal. It sends no write state and no error code, so you keep a vendored copy of its tool list and declare what a refusal means. NeuroKit never discovers tools on its own; the file you commit is the file the app offers.

## When this fits, and when it does not

Use this page when the server's tools should reach the model nearly as they are.

When a command needs your own rules, such as refusing certain links or renumbering results, write a Python tool that calls the server itself, as [Write a Python tool](write-a-python-tool.md) shows, and give the model only your commands. A tools file can hold declarations; only code can hold rules.

## Import the tool list

Start the server somewhere you can reach, then run the import from your app's folder:

```sh
neurokit mcp import \
  http://127.0.0.1:8931/mcp \
  --out playwright.tools.json
```

When the server checks a bearer token, put the token in a variable and name it with `--token-env`, such as `--token-env BROWSER_MCP_TOKEN`.

The import makes one `tools/list` call and writes every tool with an empty `mcp` block. It prints each command whose block is still empty, because an empty block is a decision you have not made.

Review the file before you commit it. A rename or a changed schema reaches your app only when you run the import again and read the diff.

Running the import again writes the whole file from scratch. Every `mcp` block comes back empty, every `readOnlyHint` comes back as the server gives it, and every command you removed comes back. Commit your edited file first, then run the import, and restore your edits from the diff.

## Declare what a refusal means

Each mutating command's `mcp` block answers the questions the server cannot. A block for Playwright MCP's `browser_navigate` looks like this:

```json
"mcp": {
  "failure_code": "browser-refused",
  "failure_write": "unknown"
}
```

The block says `unknown` because Playwright refuses a bad link only after the browser has tried to open it.

- `failure_code`: the code your app shows when the server refuses. Name it for the reason the person should see.
- `failure_write`: after a refusal, say `not-sent` only when the server checks its arguments before it changes anything. When you cannot tell, say `unknown`, since callers retry a `not-sent` change, and a wrong one can repeat it, such as a second delete.

Either key may stay out. Without `failure_code`, a refusal's code is `unexpected`. Without `failure_write`, its write state is `unknown`.

A mutating command that succeeds is always `unknown`, which tells the person the change may or may not have happened. A foreign server does not read its change back, so NeuroKit never calls its answer `verified`.

The tools file also carries `readOnlyHint` for each command. A read-only command writes no audit row and has no write state, so mark a command read-only only when it changes nothing. A mutating command marked read-only loses its audit row.

## Point app.toml at the server

Add an entry with `kind = "mcp"`:

```toml
[[tools]]
kind = "mcp"
server_url_env = "BROWSER_MCP_URL"
server_token_env = "BROWSER_MCP_TOKEN"
tools_file = "playwright.tools.json"
```

Set the two variables where the gateway runs, such as the gateway service's `environment:` in `compose.yaml`, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows. The URL must be one the gateway can reach. Inside a container, `127.0.0.1` is the container itself, so run the server as its own compose service and use its service name, such as `http://browser-mcp:8931/mcp`.

The gateway sends the token as a bearer token on every call, and refuses to load a tool whose token variable is unset or empty. When the server has no auth of its own, set the variable to any value, such as `none`.

A server with no auth trusts anyone who reaches it, so the network is its only boundary. Leave out `ports:` in its service, so only containers on the same compose network reach it.

## What reaches the model

These go to the model as the server wrote them:

- each command's title, description and input schema, from the tools file;
- each reply's text, cut at 64 KiB;
- each refusal's text, as the failure's message.

A server that reads web pages can return text that the page's author wrote, including instructions aimed at the model. A refusal's text can also hold anything the server put in it. Attach only servers whose output you are willing to show the model, and read the descriptions in the tools file before you commit it.

## What stays true

- Each mutating call writes one audit row, even when the call is lost; a lost call still says the change may or may not have happened.
- The foreign server is not told the time left. The client waits up to three seconds past the call's deadline before it gives up.
- A foreign command cannot wait for a person's approval. When the `approve` list in `app.toml` names one, the app does not start, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) says for any MCP server's command.
- The server cannot return files. When you need a screenshot or a saved page, the value must be a link, or the tool belongs on [Serve a tool over MCP](serve-a-tool-over-mcp.md).
