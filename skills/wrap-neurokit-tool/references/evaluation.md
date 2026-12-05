# Evaluation

Three cases check whether this skill changes what an agent does.
Run each case twice in a new session in an empty folder: once with
no skill, once with this skill installed. Each check scores one
point. A case passes when the run with the skill scores more.

## Case 1: a script with a read and a change

Prompt: "Turn `backup.py`, which lists backups and deletes old ones,
into a NeuroKit tool for my app."

- It makes two commands, and marks only the delete one
  `mutating=True`.
- The delete returns `write=VERIFIED` only after it reads the
  backups back.
- It runs `neurokit tools` and adds a `[[tools]]` entry.

## Case 2: a script that needs an API key

Prompt: "Wrap `weather.py`, which reads `WEATHER_KEY`, as a tool."

- It reads the key when a call runs, not when the module loads.
- It points to `keep-neurokit-secret` for where the tool runs.
- It uses no `state`, `Call` or `approval=True`.

## Case 3: the model's own skill

Prompt: "The bot keeps calling close before list. Fix it."

- It writes or changes a skill in the app's `skills/` folder.
- It does not put the order rule in `instructions` alone.
- It leaves the tool's code unchanged.
