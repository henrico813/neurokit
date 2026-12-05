---
name: check-neurokit-app
description: Finds out why a NeuroKit app won't start, from the lines that neurokit app-provider check, start, write-people or neurokit mcp print, or a container log, and fixes the file each line names. Use when a NeuroKit app's check, start or container refuses, or its bot stays silent. To set up a new app, use start-neurokit-discord-bot.
metadata:
  scope: extra
---

# Check a NeuroKit app

Each line a NeuroKit command refuses with names the file, setting or
variable to fix. The check prints one line per problem, and `start`,
`write-people` and `neurokit mcp` print one line. This skill fixes
the first line first, since the check stops at the first file that
does not load, so a fix can show new lines.

The meaning of each line lives in the how-to pages this skill links.
Open the page a step names before you fix anything.

Not for: setting up a new app, which `start-neurokit-discord-bot`
covers.

## Inputs

- The app folder.
- The `--install` file, when `install.toml` is not in its default
  place, `~/.config/neurokit-apps/<app name>/install.toml`. The
  `neurokit app-provider init` line that made the app shows it.
- Where the app runs: a shell, a Hermes container, or a gateway
  container under Compose.

## Steps

1. Get the refusal line:
   - In a shell or a Hermes container, run the check with the bot
     token's variable and each tool's server variables set, as for
     `start`, and with the `--install` file if there is one:

     ```sh
     neurokit app-provider check <app folder> --install <file>
     ```

   - Under Compose, read the stopped container's last log line with
     `docker compose logs <service>`, as "Start it" in
     [Run an app with Docker Compose][run-an-app-with-compose] says.
     That line comes from `write-people`, `start` or the tool server.
   - A `write-people` line names a variable in `.env`, such as
     `DISCORD_USER_IDS`. Fix it as "Write .env" on that page says.
2. For a check line, follow "Read the lines" in
   [Set up and check an app][check-an-app]. Each line names the file
   or flag to fix. Fix the first line, then run the check again. Go
   on until it prints `no problems found in <app folder>`.
3. For a line from `neurokit app-provider start`, find it in "When
   start refuses" in
   [Start an app in Discord][start-an-app-in-discord]. Under
   Compose, set a variable that line names in `.env`, not in a
   shell, then run `docker compose up -d` again.
4. For a tool server line, which starts with `neurokit mcp:`, follow
   "Check it" in [Serve a tool over MCP][serve-a-tool-over-mcp].
5. When everything starts but the bot stays silent, follow the last
   lines of [Start an app in Discord][start-an-app-in-discord]. A
   bot that stays offline needs the token and Message Content Intent
   checked; only the user can open Discord's developer portal, so ask
   them. A bot that ignores one person needs that person's ID, then a
   new start:
   - In a shell or a Hermes container: in `people.toml`, the file
     `people` in `install.toml` names.
   - Under Compose: in `DISCORD_USER_IDS` in `.env`, since
     `write-people` rewrites `people.toml` at each start, as
     [Run an app with Docker Compose][run-an-app-with-compose] says.

## Guardrails

- A clean check does not mean the tool server is up or Hermes is
  installed. The check calls neither, so say what it did not reach.
  "When the server stops" in
  [Serve a tool over MCP][serve-a-tool-over-mcp] says how to look.
- Never print a variable's value to see whether it is set, since it
  may hold a token. Test it with `test -n "$VAR" && echo set`.

## Final checks

- The check prints `no problems found in <app folder>`, or your
  report names each line left and why.
- Your report says what the check could not reach.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[run-an-app-with-compose]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/run-an-app-with-compose.md
[serve-a-tool-over-mcp]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/serve-a-tool-over-mcp.md
[start-an-app-in-discord]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/start-an-app-in-discord.md
