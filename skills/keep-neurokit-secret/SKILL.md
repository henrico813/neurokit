---
name: keep-neurokit-secret
description: Keeps a NeuroKit tool's login, API key or folder of login files, such as a saved session file and a client certificate, away from the app's chat model by running the tool behind an MCP server in its own container. Use when a NeuroKit tool needs a secret. To write the tool itself, use wrap-neurokit-tool; for the bot token and model key, use host-neurokit-app.
metadata:
  scope: extra
---

# Keep a NeuroKit secret

A NeuroKit app's chat model runs in the gateway container, which
runs Hermes, the agent that answers chat messages. The model can read
anything in that container, so a secret there is a secret the model
can leak. A tool that needs a login therefore runs in its own
container behind `neurokit mcp`, an MCP server. Only that container
holds the login, and the app reaches the server over HTTP with a
token.

The exact commands live in
[Serve a tool over MCP][serve-a-tool-over-mcp]. Open it before step
1.

Not for: the bot token and the model key, which the gateway needs,
and which `host-neurokit-app` handles.

## Inputs

- The tool module, from `wrap-neurokit-tool`.
- The kind of secret: one value, such as an API key, or a folder of
  files, such as a saved session file and a client certificate.

## Steps

1. Check the tool against the last paragraph of "Write the tool" on
   the page. It lists what the server refuses to start, such as a
   tool that keeps state or a command with `approval=True`. When the
   tool uses one of those, change it with `wrap-neurokit-tool` first.
   A command that deletes, replaces or reaches other people goes
   under `app.toml`'s `approve` list instead of `approval=True`.
2. Make the tool read its secret inside the command function, when a
   call runs. Top-level code runs inside the server at start, where
   the server's own token is readable.
   - One value: read it from a variable, as `tv.py` on the page reads
     `TV_KEY`.
   - A folder of files: read them from the folder a variable names,
     such as `SITE_LOGIN_DIR`. The name is yours to pick.
3. Build the server's image and start it in its own container, by
   following "Build the server's image" and "Start it in its own
   container" on the page.
4. For a folder of files, follow "Give the server a folder of login
   files" on the page. Its `sudo` lines need root, so give them to
   the user to run.
5. When step 2 changed the module, write its tools file again, as
   `wrap-neurokit-tool` says.
6. List the tool in `app.toml` by following "List it in app.toml" on
   the page.

## Guardrails

- Give the secret, or mount its folder, only in the server's
  service. This skill owns that rule for the other skills.
- Keep the `setpriv` part of the server's command. The page gives the
  reason: without it, a call's process can read the server's token
  file.
- Never write a secret's value into a file you commit, a test, a log
  line or your reply. Name the variable or the file instead. A test
  uses a made-up value.

## Final checks

- In `compose.yaml`, the secret's variable name, or the login folder,
  appears only under the server's service. Read the file itself, not
  `docker compose config`, which prints the values from `.env`.
- After the app starts, `neurokit logs` shows no line naming an
  unset `server_url_env` or `server_token_env` variable.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
