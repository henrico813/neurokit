---
name: use-a-foreign-mcp-server
description: Points a NeuroKit app at an MCP server someone else wrote, such as Playwright MCP, by vendoring its tool list with neurokit tools-pull, filling each command's mcp policy block and adding a kind "mcp" app.toml entry. Use when the chat model should call another project's MCP tools close to as that project made them. When your commands need their own rules, wrap the server in a Python tool with wrap-neurokit-tool, plus keep-neurokit-secret for its login.
metadata:
  scope: extra
---

# Use a foreign MCP server

A NeuroKit app usually runs tools you wrote. This skill attaches a
server someone else wrote instead: its listed tools become commands
the app's chat model calls, and the app answers the server's plain
MCP reply with the write states you declared.

The exact commands and file shapes live in [Attach a foreign MCP
server][attach]. Open it before step 1.

Not for: tools you write yourself, which `wrap-neurokit-tool`
covers, or hiding your own tool's login behind `neurokit mcp`,
which `keep-neurokit-secret` covers.

## Inputs

- The server's URL, and its token variable if it checks one.
- What the people in the chat should be able to ask the server for.

## Steps

1. Choose the shape before writing anything. If the commands need
   your own rules, such as refusing certain links, renumbering
   results, or a blank-state rule the server does not know, stop
   and wrap the server in a Python tool instead; a tools file
   carries declarations, not rules.
2. Run the pull and commit what it writes. Read every command's
   title and description first: they are what your model sees, and
   a server that lists twenty tools gives your model twenty ways to
   act. Leave out the commands the people never need.
3. Fill each kept command's `mcp` block per the page. Decide, for
   each, whether an answer means the change landed and whether a
   refusal means nothing changed. Unknown everywhere stays honest,
   but it tells the person "a change may have happened" forever.
4. Check `readOnlyHint` on each command, and set it true for the
   ones that only read. An unmarked read tool writes an audit row
   per call.
5. Add the `kind = "mcp"` entry to app.toml, with URL and token
   variables. When the server has no auth of its own, keep its port
   off the open network; the token then satisfies app.toml, not the
   server.
6. Start the app and ask for one command in chat. A mutating
   command's answer should carry the write state you declared, not
   the default unknown.

## Drift

The vendored file never changes by itself. When the server ships a
rename or a schema change, run the pull again, read the diff, and
refill the `mcp` blocks for added commands. Commit the pull as its
own change so the schema move is visible apart from your edits.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[attach]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/attach-a-foreign-mcp-server.md
