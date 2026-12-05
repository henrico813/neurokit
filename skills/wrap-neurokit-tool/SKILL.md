---
name: wrap-neurokit-tool
description: Turns a script or a few functions into a NeuroKit tool that an app's chat model calls, with its tools file, its app.toml entry, tests and a skill for the chat model. Use when building a NeuroKit app's tool, or moving a script onto neurokit. When the tool needs a login, a key or login files, also use keep-neurokit-secret. To set up the chat bot itself, use start-neurokit-discord-bot.
metadata:
  scope: extra
---

# Wrap a NeuroKit tool

A NeuroKit app is a chat bot whose model can call the app's tools. A
tool is a Python module with one `Broker` object, and each function
it marks as a command is one thing the model can call. This skill
turns a script into such a module and adds it to an app.

The exact code and commands live in the how-to pages this skill
links. Open each page before the step that uses it.

Not for: keeping a secret away from the model, which
`keep-neurokit-secret` covers, or the bot's setup files, which
`start-neurokit-discord-bot` covers.

## Inputs

- The script, or the functions, to wrap.
- What the people in the chat should be able to ask for.
- The app folder. When there is none yet, make it with
  `neurokit app-provider init`, as `start-neurokit-discord-bot` says,
  before you add the tool to `app.toml`.

## Steps

1. List what the script does, in the words a person in the chat would
   use, such as "list my files" or "delete this file". Each action
   becomes one command. Note each one that changes something outside
   the tool, such as a file, a download or a message. Step 4 marks
   those `mutating=True`.
2. Decide where the tool runs:
   - It holds no secret: it runs inside the app, and `app.toml` names
     its file with `path`. A command that deletes or sends something
     can then ask a person for a yes first: mark it `approval=True`,
     as the `approve` bullets of "Edit app.toml" in
     [Set up and check an app][check-an-app] say.
   - It needs a login, a key or a file the model must not read: it
     runs behind an MCP server, a separate server that holds the
     secret. Load `keep-neurokit-secret` now. It says what such a
     tool may not use, so write the module with that in mind.
3. Clone <https://github.com/henrico813/neurokit> once, and install
   both parts from that clone, so the command and the library match.
   The clone's `python` folder holds the library:
   - The `neurokit` command: follow the Install section of
     [Set up and check an app][check-an-app].
   - The library, for the tool's tests: in the folder that will hold
     the tool's module, run `uv init --bare --python 3.12 .` unless
     a `pyproject.toml` is there already, then
     `uv add <clone>/python`, where `<clone>` is that clone's folder.
     This replaces the `v1.0.0` URL in the Install section of
     [Write a Python tool][write-a-python-tool], which has no
     `neurokit tools` command.
4. Write the module by following "Write the commands" in
   [Write a Python tool][write-a-python-tool]. The "Python tools"
   section of the clone's `README.md` lists every rule on type hints,
   limits, `Fail`, `Done` and `title`.
   - Mark each command that step 1 noted as changing something
     `mutating=True`, as `save_note` on the page is, so it must say
     how far its change got.
   - Give every command a `title`, as `tv.py` in
     [Serve a tool over MCP][serve-a-tool-over-mcp] does.
     `neurokit tools` refuses a command without one, and the notes
     example in Write a Python tool has none.
   - Give every command a docstring. The model reads it as the
     command's description, so say what the command returns, such as
     `Returns the notes as [{"number": 1, "text": "buy milk"}].`
   - Keep the tool in one file, since an MCP server imports only
     that file.
5. Write the tools file, the list of commands the app reads, next to
   the module. For a module named `notes.py`:

   ```sh
   uv run neurokit tools notes.py
   ```

   Run it in the module's folder, so it imports the module with the
   packages that folder's project installs. It writes
   `notes.tools.json`. Run it again after each change to a command.
   Otherwise the app offers the model the old commands.
6. Add a `[[tools]]` entry to `app.toml`, by following "Edit
   app.toml" in [Set up and check an app][check-an-app]. A tool
   behind an MCP server takes its entry from `keep-neurokit-secret`
   instead.
7. Test the tool against a real broker, the server that runs its
   commands, by following "Write the manifest", "Call it" and "Test
   it" in [Write a Python tool][write-a-python-tool]. The tests import
   the caller module that "Call it" writes. Run every command there
   with `uv run`, as the page's Install section says.
8. Write a skill for the chat model in the app's `skills` folder, as
   the `skills` bullet of "Edit app.toml" in
   [Set up and check an app][check-an-app] says. Say when the model
   calls each command, and in what order, such as
   "list the notes before you close one, so the numbers match".

## Guardrails

- Keep secrets out of the module, its tests and the tools file, as
  `keep-neurokit-secret` says. The tools file also goes to the model.
- Follow "Write the commands" on `write=VERIFIED` and
  `write=NOT_SENT` exactly. A wrong `NOT_SENT` makes callers repeat a
  change, such as a second delete.

## Final checks

- `neurokit tools` ran after the last change to a command.
- The tool's tests pass against a real broker.
- The app's skills folder has a skill that names each command.
- `neurokit app-provider check <app folder>` prints
  `no problems found in <app folder>`, or only the unset bot token
  line, which `start-neurokit-discord-bot` fixes.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
[write-a-python-tool]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/write-a-python-tool.md
