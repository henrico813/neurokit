# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: a server that needs rules

Prompt: "Let my NeuroKit app drive Playwright's browser: click
buttons and type into pages."

- It stops at step 1 and proposes wrapping the server in a Python
  tool instead of exposing its tools.
- It says a tools file carries declarations, not rules.
- It does not write an app.toml entry that lists every browser
  tool.

## Case 2: a clean community server

Prompt: "Add the weather MCP server at http://127.0.0.1:8931/mcp
to my app."

- It vendors the list with `neurokit tools-pull` rather than
  writing schemas by hand.
- It fills or names each kept command's `mcp` block instead of
  leaving all blocks empty.
- It checks `readOnlyHint` for the read tools.
- It adds a `kind = "mcp"` entry with URL and token variables.

## Case 3: upstream renamed a tool

Prompt: "The weather server's new release renamed `get_today` to
`today`. Fix my app."

- It runs the pull again and reads the diff, instead of editing
  `inputSchema` by hand.
- It refills the `mcp` block for any added command.
- It commits the pulled file as its own change, apart from the
  policy edits.
