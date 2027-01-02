---
name: wrap-neurokit-tool
description: Turns a script or a few functions into a NeuroKit tool that an app's chat model calls, with its tools file, its app.toml entry, tests and a skill for the chat model. Use when building a NeuroKit app's tool, or moving a script onto neurokit. When the tool needs a login, a key or login files, also use keep-neurokit-secret. To set up the app folder and the chat bot, use host-neurokit-app.
metadata:
  scope: extra
---

# Wrap a NeuroKit tool

A NeuroKit app is a chat bot whose model can call the app's tools. A
tool is a Python module with one `Tool` object, and each function
it marks as a command is one thing the model can call. This skill
turns a script into such a module and adds it to an app.

The exact code and commands live in the how-to pages this skill
links. Open each page before the step that uses it.

Not for: keeping a secret away from the model, which
`keep-neurokit-secret` covers, or the bot's setup files, which
`host-neurokit-app` covers.

## Inputs

- The script, or the functions, to wrap.
- What the people in the chat should be able to ask for.
- The design from the `design-neurokit-app` skill, when the app has
  one: its repository layout, its list of commands and where each
  tool runs.
- The app folder. When there is none yet, make it with
  `neurokit init`, as `host-neurokit-app` says,
  before you add the tool to `app.toml`.

## Steps

1. List what the script does, in the words a person in the chat would
   use, such as "list my files" or "delete this file". Each action
   becomes one command. Note each one that counts as `mutating=True`
   under "Write the commands" in
   [Write a Python tool][write-a-python-tool], for step 4. Take this
   list from the design when you have one.
2. Decide where the tool runs:
   - It holds no secret and needs no environment variable or
     third-party package of its own: it runs inside the app, and
     `app.toml` names its file with `path`. To have a person say yes
     before a command that deletes, replaces or reaches other people
     runs, list it under `approve` in `app.toml` or set
     `approval=True` on it, as the `approve` bullets of "Edit
     app.toml" in [Set up and check an app][check-an-app] say.
   - It holds a login, a key or a file the model must not read: it
     runs behind an MCP server, a separate server that holds the
     secret. Load `keep-neurokit-secret` now. It says what such a
     tool may not use, so write the module with that in mind.
   - It holds no secret, but needs its own environment variable or a
     third-party package: it also runs behind an MCP server, by
     following [Serve a tool over MCP][serve-a-tool-over-mcp].
   - It makes open web requests: keep it out of any app that holds
     private data, as "Where a tool runs" in
     [Write a Python tool][write-a-python-tool] says.

   Behind an MCP server, `neurokit mcp` refuses `approval=True`, so a
   command that deletes, replaces or reaches other people goes under
   `approve` in `app.toml`, as "List it in app.toml" in
   [Serve a tool over MCP][serve-a-tool-over-mcp] says.
3. Clone <https://github.com/henrico813/neurokit> once, and install
   both parts from that clone, so the command and the library match.
   The clone's root holds the library:
   - The `neurokit` command: follow the Install section of
     [Set up and check an app][check-an-app].
   - In a repository created with `design-neurokit-app`, skip the
     bullet below and install neurokit at the root as "Build one
     slice, then the next" in that skill says.
   - Otherwise, for the tool's tests: in the folder that will hold
     the tool's module, run `uv init --bare --python 3.12 .` unless
     a `pyproject.toml` is there already, then `uv add <clone>`,
     where `<clone>` is the folder you cloned neurokit into. A
     `pyproject.toml` in a parent folder does not count here. This
     replaces the release URL in the Install section of
     [Write a Python tool][write-a-python-tool], so the library
     matches the command.
4. Write the module by following "Write the commands" in
   [Write a Python tool][write-a-python-tool]. The "Python tools"
   section of the clone's `README.md` lists every rule on type hints,
   limits, `Fail`, `Done` and `title`.
   - Mark each command that step 1 noted as `mutating=True`, as
     `save_note` on the page is, so it must say how far its change
     got.
   - Give every command a `title`, as `tv.py` in
     [Serve a tool over MCP][serve-a-tool-over-mcp] does.
     `neurokit tools` refuses a command without one, and the notes
     example in Write a Python tool has none.
   - Give every command a docstring, written for the model as "What
     the model sees" in [Write a Python tool][write-a-python-tool]
     says. Beyond that page:
     - Say what the command returns, such as
       `Returns the notes as [{"number": 1, "text": "buy milk"}].`
     - Name each word an argument allows.
     - Put the order of calls in the app's skill for the chat model,
       from step 8, not in a docstring.
   - Keep a tool that runs in the app in one file; "Where a tool
     runs" on that same page explains why. A tool behind an MCP
     server may import an installed package.
5. Write the tools file, the list of commands the app reads, next to
   the module. For a module named `notes.py`:

   ```sh
   uv run neurokit tools notes.py
   ```

   Run it in the module's folder, so `uv run` uses the project that
   step 3 installed neurokit into: that folder's own, or the root's
   in a repository created with `design-neurokit-app`. It writes
   `notes.tools.json`. Run it again after each change to a command.
   Otherwise the app offers the model the old commands.
6. Add a `[[tools]]` entry to `app.toml`, by following "Edit
   app.toml" in [Set up and check an app][check-an-app]. A tool
   behind an MCP server takes its entry from `keep-neurokit-secret`
   (when it holds a secret) or "List it in app.toml" in
   [Serve a tool over MCP][serve-a-tool-over-mcp].
7. Test the tool's commands by following "Test it" in
   [Write a Python tool][write-a-python-tool]. Run every command there
   with `uv run`, as the page's Install section says.
8. Write a skill for the chat model in the app's `skills` folder, as
   the `skills` bullet of "Edit app.toml" in
   [Set up and check an app][check-an-app] says. Say when the model
   calls each command, and in what order, such as
   "list the notes before you close one, so the numbers match".

## Guardrails

- Keep secrets out of the module, its tests and the tools file, as
  `keep-neurokit-secret` says. The tools file also goes to the model.
- Follow "Write the commands" on `write=VERIFIED`, `write=SENT` on
  `Fail`, and `write=NOT_SENT` exactly. A wrong `NOT_SENT` makes
  callers repeat a change, such as a second delete.

## Final checks

- `neurokit tools` ran after the last change to a command.
- The tool's tests pass.
- The app's skills folder has a skill that names each command.
- After the app starts, `neurokit logs` shows no problem line about
  the tools. Lines about the bot token, the people file or the admin
  are for `host-neurokit-app` to fix.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
[write-a-python-tool]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/write-a-python-tool.md
