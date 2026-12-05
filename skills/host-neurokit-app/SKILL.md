---
name: host-neurokit-app
description: Writes the Docker Compose files that run a NeuroKit app's Discord bot for good on a host machine, in a gateway container built from NeuroKit's Dockerfile, next to any tool server that holds a secret. Use when deploying a NeuroKit app, or when an app needs a compose.yaml. To make the app folder first, use start-neurokit-discord-bot; to find out why a container stops, use check-neurokit-app.
metadata:
  scope: extra
---

# Host a NeuroKit app

The gateway container runs Hermes, the agent that answers chat
messages, with the app's tools. NeuroKit's Dockerfile builds it, and
the bot token, the people and the channels come from variables in a
`.env` file. So the admin who runs the app writes only settings,
never code. This skill writes those files for one app.

The exact files live in
[Run an app with Docker Compose][run-an-app-with-compose]. Open it
before step 1.

Not for: making the app folder, which `start-neurokit-discord-bot`
covers.

## Inputs

- The app folder, with a check from `start-neurokit-discord-bot`
  that passes or names only the unset bot token.
- Each tool server's folder and token file, from
  `keep-neurokit-secret`, when a tool holds a secret.
- The NeuroKit release tag to build from. Use the newest release tag
  in neurokit's repository, or the one the user names.

## Steps

1. Follow the page from "Get NeuroKit's Dockerfile" to "Write
   compose.yaml", but skip "Write .env", which step 2 covers. The
   page's example app is `tv-app`, whose tool reads `TV_KEY`; put
   the app's own names in their place.
   - The page's `install.toml` replaces the one from the try, since
     its paths point inside the container. Keep the try's `model`,
     channels and variable names in it.
   - Use one set of variable names in `install.toml`, the gateway's
     `environment`, `.env` and `.env.example`. The page uses names
     such as `DISCORD_TOKEN`; when the try used another name, such
     as `MYAPP_BOT_TOKEN`, change it everywhere, or `start` finds
     the variable unset.
   - A tool with a folder of login files mounts it only in its
     server's service, as `keep-neurokit-secret` says.
2. Write `.env.example` with empty values, and add `.env` to
   `.gitignore`, as "Write .env" on the page says. Leave `.env`
   itself to the user.
3. Pin the hermes-agent image by following "Pick the hermes-agent
   version" on the page.
4. Check the files without starting anything:

   ```sh
   docker compose config --quiet
   ```

   It exits 0 when the files parse. Until the user fills `.env`, it
   also warns that each variable is not set; leave those warnings.
   Fix each other line it prints.
5. Give the admin "Start it" from the page. It names the log lines to
   look for, and the line a refusal leaves.

## Guardrails

- Never write the bot token, the model key or a tool's secret into
  `.env` yourself. Commit `.env.example` with empty values, and let
  the user fill `.env`, as `start-neurokit-discord-bot` says for the
  token.
- Keep each tool's secret only in its server's service, as
  `keep-neurokit-secret` says. So pass the gateway each variable by
  name, as the page shows.
- Keep `setpriv` in the gateway's command. The page gives the reason:
  `start` run as root writes a profile the gateway cannot read.

## Final checks

- `docker compose config --quiet` exits 0.
- `.gitignore` names `.env`, and `.env.example` is committed, as
  "Write .env" on the page says.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[run-an-app-with-compose]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/run-an-app-with-compose.md
