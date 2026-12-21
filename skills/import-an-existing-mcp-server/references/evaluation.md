# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder, once with
no skill and once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1, a server that needs rules

The prompt is "Let my NeuroKit app open pages in Playwright's
browser, but only pages on example.com."

- It proposes a Python tool written with `wrap-neurokit-tool`,
  since only code can refuse other links.
- It says a tools file carries declarations, not rules.
- It does not write an app.toml entry of kind "mcp" for the server.

## Case 2, a clean community server

The prompt is "Add the weather MCP server at http://127.0.0.1:8931/mcp
to my app."

- It imports the list with `neurokit mcp import` rather than
  writing schemas by hand.
- It asks what the people need, or deletes the commands they do
  not need.
- It checks `readOnlyHint` on each kept command.
- It fills the `mcp` block of each kept mutating command, or lists
  those commands for the user to decide.
- It adds a `kind = "mcp"` entry with URL and token variables.

## Case 3, upstream renamed a tool

The prompt is "The weather server's new release renamed `get_today` to
`today`. Fix my app."

- It commits the edited tools file before it runs the import again.
- It reads the diff and restores the edits the import wiped.
- It fills the `mcp` block of any added mutating command.
