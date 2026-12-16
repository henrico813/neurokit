# Attach a Foreign MCP Server

This page points a NeuroKit app at an MCP server that someone else wrote, such as Playwright MCP or a community server for a home automation hub. The server's tools become commands your chat model can call, with no tool code of your own.

A foreign server answers in plain MCP: text for a result, and an error flag for a refusal. It sends no write state and no error code, so you keep a vendored copy of its tool list and declare what each answer means. NeuroKit never discovers tools on its own; the file you commit is the file the app offers.

## When this fits, and when it does not

Use this page when the server's tools should reach the model nearly as they are.

When a command needs your own rules, such as refusing certain links or renumbering results, write a Python tool that calls the server itself, as [Serve a tool over MCP](serve-a-tool-over-mcp.md) shows, and give the model only your commands. A tools file can hold declarations; only code can hold rules.

## Vendor the tool list

Start the server somewhere you can reach, then run the pull from your app's folder:

```sh
neurokit tools-pull \
  http://127.0.0.1:8931/mcp \
  --out playwright.tools.json
```

The pull makes one `tools/list` call and writes every tool with an empty `mcp` block. It prints each command whose block is still empty, because an empty block is a decision you have not made.

Review the file before you commit it. A rename or a changed schema reaches your app only when you run the pull again and read the diff.

## Declare what a change means

Each command's `mcp` block answers the questions the server cannot. A block looks like this:

```json
"mcp": {
  "success_write": "verified",
  "failure_code": "browser-refused",
  "failure_write": "not-sent"
}
```

- `success_write`: after an answer that is not an error, say the change is `verified` or `unknown`. Pick `verified` only when the server answers after the change landed.
- `failure_code`: the code your app shows when the server refuses. Name it for the reason the person should see.
- `failure_write`: after a refusal, say `not-sent` when the server checks its arguments before it changes anything, else `unknown`.

Every key may stay out; then the answer is `unknown` with the code `unexpected`. That is honest but noisy, so fill the blocks for the commands you use.

The tools file also carries `readOnlyHint` for each command. Keep a read-only server tool marked read-only, or every call to it writes an audit row.

## Point app.toml at the server

Add an entry with `kind = "mcp"`:

```toml
[[tools]]
kind = "mcp"
server_url_env = "BROWSER_MCP_URL"
server_token_env = "BROWSER_MCP_TOKEN"
tools_file = "playwright.tools.json"
```

Set the two variables to the server's URL and to a token. The gateway sends the token as a bearer token on every call. A foreign server may ignore it, so when the server has no auth of its own, keep its port on a private network or on localhost, and treat that as the boundary.

## What stays true

- Each mutating call writes one audit row, even when the call is lost; a lost call still says the change may or may not have happened.
- The client stops waiting at the call's deadline; the foreign server is not told the time left.
- A foreign command cannot be marked for approval; an `approve` name matching one is refused at start, as it is for any server command.
- The server cannot return files. When you need a screenshot or a saved page, the value must be a link, or the tool belongs on the other page.
