---
name: host-neurokit-app
description: Makes a NeuroKit app folder and its setup files, then writes the Docker Compose files that run the app's Discord or Matrix bot on a host machine, in a gateway container built from NeuroKit's Dockerfile, next to any tool server that holds a secret. Use when a NeuroKit app needs an app folder, a Discord or Matrix bot or a compose.yaml, or when deploying one. To write a tool, use wrap-neurokit-tool; to keep a tool's login away from the model, use keep-neurokit-secret.
metadata:
  scope: extra
---

# Host a NeuroKit app

A NeuroKit app is a folder with an `app.toml`, run by Hermes, the
agent that answers chat messages, with the app's tools. The gateway
container runs Hermes. NeuroKit's Dockerfile builds it, and the bot
token comes from a variable in a `.env` file. The admin picks the
channels and registers each person with `neurokit auth`, where the
person posts a code in Discord. So the admin who runs the app writes
only settings, never code.
This skill makes the app folder, then writes those files for one app.

The exact commands live in the how-to pages this skill links. Open
each page before the step that uses it.

Not for: writing a tool, which `wrap-neurokit-tool` covers, or a
tool's login, which `keep-neurokit-secret` covers.

## Inputs

- The app's name, which becomes its folder's name.
- The tools, from `wrap-neurokit-tool`. The app folder may come
  first, with tools added later.
- Each tool server's folder and token file, from
  `keep-neurokit-secret`, when a tool holds a secret.
- Each existing MCP server the app imports, from
  `import-an-existing-mcp-server`. It is another project's MCP
  server, which the app calls with no tool code of its own. It comes
  with its image and the names of its URL and token variables.
- From the user: whether the bot is on Discord or Matrix, whether
  its bot account exists, and the model to use. Ask for these, since
  a wrong guess makes a bot that cannot start.
  Do not ask for Discord IDs; `neurokit auth` finds the channels and
  people once the app runs.
- The NeuroKit release tag to build from. Use the newest release tag
  in neurokit's repository, or the one the user names.

## Make the app folder

1. When the user has no Discord bot, give them "Make the Discord bot"
   in [Start an app in Discord][start-an-app-in-discord]. That step
   needs a person in a browser; go on with step 2 meanwhile. For a
   Matrix bot, ask for the homeserver's URL and the bot's Matrix ID,
   which init needs, and give the user "Get an access token" in
   [Run an app on Matrix][run-an-app-on-matrix].
2. Make the folder and its files by following "Run init once" in
   [Set up and check an app][check-an-app]. Use the variable names
   the Compose page uses, such as `--token-env DISCORD_TOKEN`, so
   one set of names serves both.
3. Edit `app.toml` by following "Edit app.toml" on the same page.
   Replace the placeholder `instructions`, and add each tool's
   `[[tools]]` entry.
4. Add `model` to `install.toml` by following "Edit install.toml" on
   the same page, with `model_key_env` for a hosted model's key or
   `model_url_env` for a local model's URL. init writes neither, and
   `start` refuses a file without `model`. For a free model on the
   user's own computer, with no account, follow "Run the model on
   your own computer" in [Look after a running app][look-after-an-app].
5. Do not run `neurokit gateway start` here to check the app. It
   refuses a new app until `neurokit auth place` and
   `neurokit auth admin` have run, and once the app has an admin, a
   clean check starts Hermes. The Compose
   steps below save the app and register people before the first
   start. To try the bot before Compose, the user can follow
   [Start an app in Discord][start-an-app-in-discord].

## Write the Compose files

The exact files live in
[Run an app with Docker Compose][run-an-app-with-compose].

1. Follow the page from "Get NeuroKit's Dockerfile" to "Write
   compose.yaml", but skip "Write .env", which step 2 covers. The
   page's example app is `tv-app`, whose tool reads `TV_KEY`; put
   the app's own names in their place.
   - The page's `install.toml` replaces init's, since its paths point
     inside the container. Keep init's `model` and variable names in
     it.
   - Use one set of variable names in `install.toml`, the gateway's
     `environment`, `.env` and `.env.example`, or `start` finds the
     variable unset.
   - A tool with a folder of login files mounts it only in its
     server's service, as `keep-neurokit-secret` says.
   - Give each imported MCP server its own service from its image,
     with no `ports:`. Its URL and token variables go in the
     gateway's `environment`, since the gateway makes each call, as
     [How to import an existing MCP server][import-an-existing-mcp-server]
     says.
   - For a Matrix bot, change the files as
     [Run an app on Matrix][run-an-app-on-matrix] shows.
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
5. Give the admin "Save the app", "Register people with a one-time
   code" and "Start it" from the page, in that order. The
   `neurokit auth` commands need the saved app, and the app starts
   only once it has places and an admin. "Start it" names the line a
   refusal leaves. Then give the admin
   [Look after a running app][look-after-an-app] for the commands
   they use each day.

## Guardrails

- Never write the bot token, the model key or a tool's secret into a
  file, a command line or your reply. The user types each one with
  `read -rs`, or fills `.env` themselves, so the value stays out of
  the chat and the shell history.
- Keep secrets and people out of `app.toml`, which goes into the
  app's Git repository. Keep `people.toml` out of Git too, since it
  lists people's IDs.
- Keep each tool's secret only in its server's service, as
  `keep-neurokit-secret` says. So pass the gateway each variable by
  name, as the Compose page shows.
- Keep `setpriv` in the gateway's command. The page gives the reason:
  `start` run as root writes a profile the gateway cannot read.

## Final checks

- Your report gives the admin "Save the app", "Register people with
  a one-time code" and "Start it", since `gateway start` refuses the
  app until `neurokit auth place` and `neurokit auth admin` have run.
- `instructions` in `app.toml` is no longer init's placeholder, and
  `install.toml` has `model`.
- `docker compose config --quiet` exits 0.
- `.gitignore` names `.env`, and `.env.example` is committed.
- Your report says what you could not try, such as the bot answering
  in Discord.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[import-an-existing-mcp-server]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/import-an-existing-mcp-server.md
[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[look-after-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/look-after-an-app.md
[run-an-app-on-matrix]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/run-an-app-on-matrix.md
[run-an-app-with-compose]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/run-an-app-with-compose.md
[start-an-app-in-discord]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/start-an-app-in-discord.md
