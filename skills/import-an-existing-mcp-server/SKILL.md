---
name: import-an-existing-mcp-server
description: Imports an MCP server someone else wrote, such as Playwright MCP, into a NeuroKit app by copying its tool list with neurokit mcp import, filling each mutating command's mcp block and adding a kind "mcp" app.toml entry. Use when the chat model should call another project's MCP tools nearly as that project made them. Not for commands that need their own rules, which wrap-neurokit-tool covers, or a tool's login, which keep-neurokit-secret covers.
metadata:
  scope: extra
---

# Import an existing MCP server

A NeuroKit app usually runs tools you wrote. This skill imports a
server someone else wrote instead. Its listed tools become commands
the app's chat model calls.

The commands, file shapes and rules live in [How to import an
existing MCP server][import]. Open it before step 1. The link points
at GitHub, since an installed skill has no copy of the repository's
docs.

Not for tools you write yourself, which `wrap-neurokit-tool` covers,
or hiding your own tool's login behind `neurokit mcp`, which
`keep-neurokit-secret` covers.

## Inputs

- The URL the import can reach from the app folder, such as
  `http://127.0.0.1:8931/mcp`.
- The URL the gateway will reach the server at. In a container it
  differs from the first one, as the page's "Point app.toml at the
  server" says.
- The token, if the server checks one. Without one, the token
  variable still needs a value, as the page's "Point app.toml at
  the server" says.
- The server's image, which `host-neurokit-app` runs as its own
  compose service.
- What the people in the chat should be able to ask the server for.

## Steps

1. Decide whether the server fits, as the page's "Overview" says. If
   any command needs a rule of your own, stop and write a Python tool
   with `wrap-neurokit-tool` instead.
2. Run the import, as "Import the tool list" says. Read every
   command's title and description, as "Check what reaches the
   model" says, and delete the commands the people never need.
3. Check each kept command's `readOnlyHint` and fill each kept
   mutating command's `mcp` block, as "Declare what a refusal means"
   says.
4. Add the `kind = "mcp"` entry, as "Point app.toml at the server"
   says. Hand `host-neurokit-app` the server's image and the names
   of the URL and token variables. It writes the server's service in
   `compose.yaml`, with no `ports:`, as the page's "Point app.toml at
   the server" says.
5. Once the app's admin has started the app, as `host-neurokit-app`
   says, ask the admin to request one read command in chat. The
   answer should be the server's own text. When no one can try it, your
   report says so. Do not try a mutating command unless the user
   agrees to the change it makes.

## Drift

When the server ships a rename or a schema change, run the import
again as "Import the tool list" says. That section also says how to
keep your edits. Then repeat steps 2 and 3 for each command the
import added or brought back.

## References

- [references/evaluation.md](references/evaluation.md) is for
  testing or revising this skill. Read it only then.

[import]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/import-an-existing-mcp-server.md
