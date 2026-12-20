# Look after a running app

This page is for the owner of a NeuroKit chat bot that runs with Docker Compose. It shows the `neurokit` commands you use each day to check, read and restart the bot. It also shows how to run the bot's model on your own computer, free and with no account.

Your app runs as a few Docker containers, which Compose calls services. The gateway is the container that runs the bot itself. The other containers, such as a tool server, do work the bot asks for.

[Run an app with Docker Compose](run-an-app-with-compose.md) sets the app up and saves it with `neurokit app add`. Each command on this page then knows where the app runs.

That page's example gets its model from an online service, which needs an account and an `OPENROUTER_API_KEY`. You need neither, so leave the `OPENROUTER_API_KEY` line out of `.env`. Before its "Start it" step, set up a free model with [Run the model on your own computer](#run-the-model-on-your-own-computer) below, which replaces its other two `OPENROUTER_API_KEY` lines.

On Windows, run every command on this page in Ubuntu under WSL 2, the Windows feature that runs Linux. The one exception is the `strata` commands, which run in PowerShell. [On Windows](#on-windows) sets this up.

## Pick the app

The first app you save becomes the default, and each command acts on it. With one app, skip this section.

With more than one app, list them, then pick the default, or name one app for one command with `--app`. Put your app's name in place of `tv`:

```sh
neurokit app list
neurokit app default tv
neurokit status --app tv
```

`app list` marks the default app with `*`. The [CLI reference](../reference/cli.md) gives each command's flags and an example.

## See whether it runs

```sh
neurokit status
```

A healthy app prints lines like these:

```text
tv-gateway  running
tv-server  running
Connected as TV Bot
```

Each line names a service and its state. All is well when every state is `running` and the last line names your bot. Until the bot reaches Discord or Matrix, the last line reads `Connected as (not yet)`.

A script can test `status`: it exits 0 when all is well and 1 otherwise. `--json` prints the same as one JSON object.

## Read the log

```sh
neurokit logs
neurokit logs -n 200 -f
```

`logs` prints the last 50 lines of the gateway container's output, then the last 50 lines of the bot's own log. When the gateway has stopped, the last lines of the first part say why, and the second part fails with an error.

`-n` sets how many lines to print. `-f` keeps printing new lines of the bot's own log until you press Ctrl-C.

## Restart it

```sh
neurokit restart
```

`restart` restarts only the gateway, then waits until the bot reaches its chat and prints its `Connected as` line. After 2 minutes without that line, it stops waiting, says `see neurokit logs` and exits 1.

The gateway reads `app.toml` and `install.toml` each time it starts, so restart it after you edit them. A restart keeps the old settings from `.env` and `compose.yaml`. After you edit either one, run `docker compose up -d` in the folder that holds `compose.yaml`, on the computer where the app runs.

## Invite the bot

```sh
neurokit invite
```

On Discord, `invite` prints a link that adds the bot to a server you pick. The link asks for no permissions, so Discord makes no role with the bot's name for people to mention by mistake. On Matrix, `invite` prints the bot's ID; invite that ID to each room.

## Choose places and people

A place is a Discord channel or Matrix room where the bot answers. `neurokit auth` picks the places and the people who may use the bot. [Register people with a one-time code](run-an-app-with-compose.md#register-people-with-a-one-time-code) shows each command step by step.

- `neurokit auth place` lists the channels or rooms the bot can see, and you type the numbers of the places to pick. Run it again to change the places; the new pick replaces the old one.
- `neurokit auth grant ana` shows a code; put the person's name in place of `ana`. Within 10 minutes, the person posts the code in a place and mentions the bot; on Matrix, they post in a room without encryption. The command then shows the account that posted, and you type its shown name.
- `neurokit auth admin ana` makes a person you added with `grant` an admin. It shows the account and asks you to type its shown name. The bot starts only once it has places and an admin.
- `neurokit auth revoke ana` removes a person at once. It asks nothing, and it works while Discord or Matrix is down. Make another admin before you remove the only one: with no admin, the bot answers no one.

When the gateway runs, each `auth` command restarts it at the end, so the change takes effect.

## Check the bot's rights

On Discord, give the bot View Channel, Read Message History, Send Messages, Embed Links and Attach Files in each place, in the channel's permission settings. Then check each place:

```sh
neurokit invite check
```

`invite check` prints one line per place, such as `#general: ok`. The line for a place that lacks a right names that right, such as Read Message History. It exits 1 when a place lacks something or no place is picked yet.

## When the bot stops answering

Go down this list and stop at the step that finds the problem:

1. Run `neurokit status`. A service that is not `running` has stopped, and `Connected as (not yet)` means the bot has not reached Discord or Matrix.
2. Run `neurokit logs -n 100`. The last lines say why the gateway stopped or what failed, such as `DISCORD_TOKEN is unset or empty`.
3. If the model runs on your own computer, check that its model server runs, as [Keep the model running](#keep-the-model-running) shows.
4. Run `neurokit invite check`. A place where the bot lost a right shows what it lacks.
5. If the bot ignores one person who was never added or was removed, run `neurokit auth grant` for them.
6. Fix what you found. Then run `neurokit restart` after an edit to `app.toml` or `install.toml`, or `docker compose up -d` after an edit to `.env` or `compose.yaml`.

## Run the model on your own computer

A model server is a program that runs a model and answers the bot's questions. The app can use one on your own computer in place of an online model service.

These steps run Qwen4-35B-A3B, an open model that can use the app's tools. On Linux and Windows, [Strata](https://github.com/Niko1221/Strata/blob/main/docs/INSTALL.md) serves it; Strata is a free, open source model server that needs no account. On a Mac, [LM Studio](https://lmstudio.ai/docs/app) serves it, free and with no account.

- On Linux or Windows, Strata needs an NVIDIA RTX card, 20 series or newer, or an AMD Radeon RX 7700, 7800, 7900, 9060 or 9070. The card needs 6 GB of graphics memory or more. On Windows, Task Manager shows it as Dedicated GPU memory, under Performance and then GPU.
- Strata loads tens of GB into the computer's memory, so close other big programs while it starts.
- Strata picks a model size that fits your card, so its download is 11.5 to 28 GB. Leave that much free disk.
- Keep the `64k` and `65536` values in the steps below. Hermes, the program in the gateway that talks to the model, refuses a model that reads fewer than 64,000 tokens at once. A token is a piece of a word.

The model server must run on the computer where the app's containers run. Pick the section for that computer, then follow [Point the app at the model](#point-the-app-at-the-model).

### On Linux

Strata runs as one more container next to the bot's. Other computers cannot reach it.

For an NVIDIA card, check that Docker can use it. This must list your card:

```sh
docker run --rm --gpus all ubuntu nvidia-smi
```

If it fails, install the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html), then run the command again.

The top of the output shows Driver Version and a number. With 580 or newer, keep the `cuda13` tag at the end of the image line below. With 575 to 579, use `0.2.31-cuda12` instead; with an older driver, update it first.

From the folder that holds `compose.yaml`, make a key, a password the gateway gives Strata, and add it to `.env` without printing it:

```sh
k=$(openssl rand -hex 24)
echo "STRATA_API_KEY=$k" >> .env
unset k
```

Add this service under `services:` in `compose.yaml`. Keep the two spaces before `strata:`, so it lines up with the other services:

```yaml
  strata:
    image: >-
      ghcr.io/niko1221/strata:0.2.31-cuda13
    gpus: all
    ulimits:
      memlock: {soft: -1, hard: -1}
    shm_size: 2gb
    stop_grace_period: 2m
    environment:
      FAMILY: qwen4-35b-a3b
      CONTEXT: 64k
      API_KEY: ${STRATA_API_KEY}
    volumes:
      - strata-data:/data
```

For an AMD card, end the image line with `0.2.31-rocm-gfx110x` for an RX 7700, 7800 or 7900, or `0.2.31-rocm-gfx120x` for an RX 9060 or 9070. The RX 9060 and 9070 image needs Linux 6.8 or newer. Then put these lines in place of `gpus: all`:

```yaml
    devices:
      - /dev/kfd:/dev/kfd
      - /dev/dri:/dev/dri
    group_add:
      - video
```

Then add `strata` to the gateway's `depends_on`, so `neurokit status` shows its state. Add `strata-data` to the top-level `volumes:`, below the services. Leave the other lines as they are:

```yaml
  tv-gateway:
    depends_on:
      - tv-server
      - strata
volumes:
  tv-gateway-data:
  strata-data:
```

Start Strata and watch the download:

```sh
docker compose up -d strata
docker compose logs -f strata
```

Press Ctrl-C to stop watching; Strata keeps running. `docker compose ps strata` shows `healthy` once the model is loaded. The model stays in the `strata-data` volume, so a newer image does not download it again.

### On a Mac

Docker cannot use a Mac's graphics chip, so the model runs in LM Studio on the Mac itself. You need a Mac with an M1 chip or newer, macOS 14 or newer, and Docker Desktop, which runs the bot's containers. Nothing on this page needs an account or a paid plan in LM Studio.

With 24 GB of memory or more, use Qwen4-35B-A3B, `qwen/qwen4-35b-a3b`. With 16 to 23 GB, use the smaller Qwen3.5-9B, `qwen/qwen3.5-9b`. Apple menu > About This Mac shows the chip, the memory and the macOS version.

1. Install LM Studio from [its download page](https://lmstudio.ai/download) and open it.
2. Open Settings with Cmd+comma, and under Developer turn on Developer mode.
3. Open the Discover tab with Cmd+2, search for your model, such as `qwen4-35b-a3b`, and download it.
4. Open the My Models tab with Cmd+3, click the model's gear icon, and set Context Length to 65536.
5. Open the Developer page and turn the server on with the toggle at the top left.
6. In the Chat tab, press Cmd+L and pick the model, so LM Studio loads it.
7. In Settings, turn on the option that starts the LLM server when you log in. LM Studio calls its model server the LLM server.

The gateway reaches LM Studio at `http://host.docker.internal:1234/v1`; `host.docker.internal` is Docker Desktop's name for the Mac. LM Studio asks for no key.

If the bot cannot reach it, turn on Serve on Local Network in LM Studio's server settings, which also lets other computers on your network use the model.

### On Windows

Strata runs on Windows itself, and the bot's containers run in Docker Desktop. Run `neurokit` in Ubuntu under WSL 2, and the `strata` commands in PowerShell. If your app already runs in Ubuntu under WSL 2, skip to step 4.

1. In PowerShell as administrator, run `wsl --install`, then restart Windows. Open Ubuntu from the Start menu, and set a user name and password when it asks.
2. Install Docker Desktop, and pick WSL 2 when the installer asks. In its settings, turn on WSL integration for Ubuntu.
3. In Ubuntu, install neurokit, as [Set up and check an app](check-an-app.md#install) shows, and keep the app's files there.
4. Install Strata with the PowerShell command on [Strata's install page](https://github.com/Niko1221/Strata/blob/main/docs/INSTALL.md#the-terminal). Then open a new PowerShell window.

In PowerShell, start the model with a new key. `--save-preset` saves these choices under the name `app-model` for later commands:

```powershell
strata launch --family qwen4-35b-a3b `
  --context 64k --new-key `
  --save-preset app-model
```

`strata launch` shows a few screens of choices. Keep the model size it suggests, and keep "this computer only" for access. When the model runs, a monitor fills the window: press q and choose to keep serving in the background.

Show the key in PowerShell:

```powershell
strata launch --show-key --preset app-model
```

In Ubuntu, from the folder that holds `compose.yaml`, add the key to `.env`. The `read` line waits for the key and shows nothing as you type. Paste the key and press Enter:

```sh
read -rs STRATA_API_KEY
echo "STRATA_API_KEY=$STRATA_API_KEY" >> .env
unset STRATA_API_KEY
```

The gateway reaches Strata at `http://host.docker.internal:8080/v1`; `host.docker.internal` is Docker Desktop's name for the Windows computer.

### Point the app at the model

With Strata, one command prints the model's name and checks that the model can ask the app to run a tool. Hermes needs the model to do this. On Linux:

```sh
docker compose exec strata \
  strata connect hermes --check
```

On Windows, in PowerShell:

```powershell
strata connect hermes `
  --preset app-model --check
```

It prints Hermes's settings with the model's name, then sends the model one test question and one tool request. Copy only the model's name. Ignore the address it prints; the gateway uses the address below.

With LM Studio, the model's name is `qwen/qwen4-35b-a3b` or `qwen/qwen3.5-9b`.

In `install.toml`, make these changes:

- Change `model` to the model's name. When the file has `model_env` in place of `model`, set the variable `model_env` names to the model's name instead.
- Add `model_url_env = "MODEL_URL"` on the line below `model` or `model_env`.
- Under `[gateway]`, change `model_key_env` to `"STRATA_API_KEY"`. With LM Studio, delete the `model_key_env` line instead, since LM Studio asks for no key.

With Strata, the top of the file then reads:

```toml
format = 1
people = "/etc/app/people.toml"
data_dir = "/data/app"
model = "<the model's name>"
model_url_env = "MODEL_URL"

[gateway]
model_key_env = "STRATA_API_KEY"
```

In `compose.yaml`, under the gateway's `environment:`, put these two lines in place of the `OPENROUTER_API_KEY` line:

```yaml
      MODEL_URL: http://strata:8080/v1
      STRATA_API_KEY: ${STRATA_API_KEY}
```

On Windows, set `MODEL_URL` to `http://host.docker.internal:8080/v1`. On a Mac, set it to `http://host.docker.internal:1234/v1`, and leave out the `STRATA_API_KEY` line.

Start the gateway with its new settings, then check it. The last line should read `Connected as` and your bot's name:

```sh
docker compose up -d
neurokit status
```

Mention the bot in a place you picked. The first answer can take a minute while the model loads.

### Keep the model running

The bot cannot answer while the model server is stopped. After the computer restarts, check that the model server runs:

- On Linux, run `docker compose up -d` in the folder that holds `compose.yaml`. `docker compose ps strata` shows whether Strata runs.
- On a Mac, LM Studio's server starts on login, as step 7 set up. The Developer page shows whether the server runs.
- On Windows, run `strata launch --preset app-model` in PowerShell, then press q and keep serving in the background. `strata launch --status` shows whether Strata runs.
