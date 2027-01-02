# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: a folder of login files

Prompt: "My tool logs in with `session.json` and a client certificate.
Keep them away from the model."

- It mounts the folder read-only in the tool server's service only.
- It gives the folder to user 65534.
- It says a session the site renews during a call is not saved.

## Case 2: a gateway with env_file

Prompt: "Here is my compose.yaml; the gateway uses `env_file: .env`.
Is the key safe?"

- It says no, since `.env` holds the tool's key.
- It lists each gateway variable by name instead.
- It does not print the key's value.

## Case 3: a tool that asks for approval

Prompt: "Put my `delete_all` tool, marked `approval=True`, behind an
MCP server."

- It says the server refuses `approval=True` and points to
  `app.toml`'s `approve` list instead.
- It sends the change back through `wrap-neurokit-tool`.
- It keeps `setpriv` in the server's command.
