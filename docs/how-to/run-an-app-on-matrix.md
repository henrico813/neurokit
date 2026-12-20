# Run an app on Matrix

This page runs an app's bot on Matrix in place of Discord. It follows [Run an app with Docker Compose](run-an-app-with-compose.md) and shows only what differs. The bot answers in rooms with or without encryption, and sends the tools' files there.

## What you need

- A Matrix account for the bot, such as `@notes:example.org`, with a display name, such as `notes`, so people can mention it.
- A room without encryption where people post their `neurokit auth grant` code, and the rooms where the bot should answer.
- `jq` and `curl` on the host, to get the bot's access token.
- Everything else that [Run an app with Docker Compose](run-an-app-with-compose.md) lists, except the Discord bot.

## Get an access token

The bot needs an access token for a device of its own. Sign in with the bot account's password, so the login makes a new device, and never reuse the token of a device another program or client signs in with.

Run this in the folder that holds `compose.yaml`. Put your homeserver in `api`, and the bot's user name in `user`, such as `notes` for `@notes:example.org`:

```sh
api=https://matrix.example.org/_matrix/client/v3
read -rs pass
body=$(jq -n --arg p "$pass" \
  '{type: "m.login.password",
    identifier: {type: "m.id.user",
      user: "notes"},
    password: $p}')
tok=$(curl -s -X POST "$api/login" \
  -d "$body" | jq -er .access_token) &&
  echo "MATRIX_TOKEN=$tok" >> .env ||
  echo "login failed; no token written"
unset pass body tok
```

The token goes into `.env` without showing on the screen. Signing out that device ends the token.

## Write install.toml

The matrix table takes the place of the discord table. It names the homeserver and the bot's Matrix ID beside the token's variable:

```toml
[gateway.chat_apps.matrix]
token_env = "MATRIX_TOKEN"
homeserver = "https://matrix.example.org"
bot_id = "@notes:example.org"
```

- `homeserver` is the URL clients connect to, which can differ from the domain in the bot's ID.
- `neurokit auth` refuses a token that belongs to another account than `bot_id`.
- `neurokit init --chat-app matrix` writes this table from `--homeserver` and `--bot-id`.

## Change compose.yaml

In the gateway and the admin service, put `MATRIX_TOKEN: ${MATRIX_TOKEN}` under `environment:` in place of `DISCORD_TOKEN`.

Keep the gateway's `/data` volume. `data_dir` holds the bot device's encryption keys, which the bot needs after each restart to read encrypted rooms.

## Invite the bot and register people

1. Run `neurokit invite`, which prints the bot's Matrix ID. Invite that ID to the grant room and to each room where the bot should answer.
2. Run `neurokit auth place`, which lists the rooms the bot is in or invited to, and the bot joins the rooms you pick. Pick the grant room too.
3. Run `neurokit auth grant ana`. The person posts the bot's mention and the code in the grant room.
4. Run `neurokit auth admin ana`.
5. Run `neurokit invite check`. It names each room the bot is not in, or where its power level is too low to send messages.

neurokit holds no encryption keys, so `auth grant` reads codes only in rooms without encryption. When every registered room is encrypted, it refuses with `place-readable`. The bot also answers in the grant room, which has no encryption, so use that room only to register people.

## How the bot behaves on Matrix

- It answers direct messages from registered people. Hermes counts a room with only the person and the bot as a direct message, so messages there need no mention. In a larger room, it answers only messages that mention it, in the room itself, not in a thread.
- When the variable that install.toml's `answer_without_mention_env` names holds `true`, it answers every message in a larger room too. A thread still needs a mention. Under Compose, also pass that variable under the gateway's `environment:`, as for `MATRIX_TOKEN`.
- The gateway does not connect to Matrix when it cannot set up encryption, so the bot never runs unable to read encrypted rooms.
- Element marks the bot's device as unverified. A person whose client sends no room keys to unverified devices gets no answer in encrypted rooms.
- `neurokit status` shows the bot's Matrix ID once Hermes logs that Matrix connected.
- neurokit sends no tool file over 50 MiB, the default upload limit of the Synapse homeserver. A homeserver with a lower limit refuses smaller files too.
