---
name: start-neurokit-discord-bot
description: Makes a NeuroKit app folder and its setup files so people can use the app through a Discord bot, then checks them and starts the bot for a try. Use when a NeuroKit app needs a Discord bot, or a new app folder. To run the bot for good on a host with Compose, use host-neurokit-app; to find out why a check or start refuses, use check-neurokit-app.
metadata:
  scope: extra
---

# Start a NeuroKit Discord bot

A NeuroKit app is a folder with an `app.toml`, run by Hermes, an
agent that answers chat messages. Two more setup files belong to the
admin who runs the app: `install.toml` names the bot token's
variable, the channels and the model, and `people.toml` lists who
may use the bot. This skill makes all three and starts the bot once
to try it.

The exact commands live in the how-to pages this skill links. Open
each page before the step that uses it.

Not for: running the bot for good, which `host-neurokit-app` covers.

## Inputs

- The app's name, which becomes its folder's name.
- The tools, from `wrap-neurokit-tool`. The app folder may come
  first, with tools added later.
- From the user: whether a Discord bot exists, the admin's Discord
  user ID, the channel IDs, and the model to use. Ask for these, since
  a wrong guess makes a bot that answers no one.

## Steps

1. When the user has no Discord bot, give them "Make the Discord bot"
   and "Find the Discord IDs" in
   [Start an app in Discord][start-an-app-in-discord]. Those steps
   need a person in a browser, so wait for the IDs before step 2.
2. Make the folder and the three files by following "Run init once"
   in [Set up and check an app][check-an-app]. `--token-env` takes the
   name of the variable that will hold the bot token, such as
   `MYAPP_BOT_TOKEN`.
   - Leave out `--install`, so `install.toml` goes to its default
     place in `~/.config/neurokit-apps/`. When the user names another
     place, pass that `--install` to every later `check` and `start`,
     since they do not learn it from init.
   - init writes `people.toml` to `~/.config/neurokit/` when none is
     there, since every app on the machine shares it. Keep that
     default. Move it only when the user asks to keep the try in one
     folder: then point `people` and `data_dir` in `install.toml` at
     that folder.
3. Edit `app.toml` by following "Edit app.toml" on the same page.
   Replace the placeholder `instructions`, and add each tool's
   `[[tools]]` entry.
4. Add `model` to `install.toml` by following "Edit install.toml" on
   the same page, with `model_key_env` for a hosted model's key or
   `model_url_env` for a local model's URL. init writes neither, and
   `start` refuses a file without `model`.
5. Check the app, with the `--install` from step 2 if you passed one,
   and fix each line the check prints:

   ```sh
   neurokit app-provider check <app folder>
   ```

   Leave an unset token variable when the user has no bot token yet,
   and say so in your report.
6. To try the bot, use the page's Hermes container, a running
   hermes-agent container the user already has. Follow "Copy the
   sample app", "Open a shell in the container", "Check that Hermes
   can load neurokit", "Set the secrets" and "Check, then start" on
   the Discord page.
   - Copy your app's folder, and its tools when they sit outside it,
     in place of `sample-app` and `sample_tools`.
   - Copy `install.toml` and `people.toml` into the same places in
     the container's home folder, rather than writing the page's.
   - `start` runs only where `hermes` is on `PATH`. When there is no
     such container, stop here and report that the try did not run.

## Guardrails

- Never paste the bot token or the model key into a file, a command
  line or your reply. The user types each one with `read -rs`, as
  "Set the secrets" shows, so the value stays out of the chat and the
  shell history.
- Keep secrets and people out of `app.toml`, which goes into the
  app's Git repository. Keep `people.toml` out of Git too, since it
  lists people's IDs.

## Final checks

- `neurokit app-provider check <app folder>` prints
  `no problems found in <app folder>`, or only the unset token line
  your report names.
- `instructions` in `app.toml` is no longer init's placeholder.
- `install.toml` has `model`.
- Your report says what you could not try, such as the bot answering
  in Discord.

## References

- [references/evaluation.md](references/evaluation.md): read only
  when testing or revising this skill.

[check-an-app]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/check-an-app.md
[start-an-app-in-discord]:https://github.com/henrico813/neurokit/blob/main/docs/how-to/start-an-app-in-discord.md
