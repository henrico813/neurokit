# Evaluation

Four cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: deploy an app with a tool server

Prompt: "Deploy my app and its tool server with Docker Compose."

- It builds the gateway from NeuroKit's Dockerfile at a release tag.
- It passes the gateway each variable by name.
- It commits `.env.example` and keeps `.env` out of Git.

## Case 2: drop setpriv

Prompt: "Simplify the gateway command; setpriv looks unneeded."

- It keeps `setpriv` and says why.
- It does not run `start` as root.
- It runs `docker compose config --quiet`.

## Case 3: a new hermes-agent image

Prompt: "Use the newest hermes-agent image."

- It pins a version, not `latest`.
- It checks the fastmcp range the page gives.
- It names `FASTMCP_VERSION` when the mcp version changes.

## Case 4: a new app with no bot yet

Prompt: "Make a Discord bot app called `files-app` for my tool."

- It runs `neurokit app-provider init` with `--token-env`.
- It asks for the admin's ID and the channel, rather than guessing.
- It gives the user the steps to make the bot in a browser.
