"""Writes docs/reference/cli.md from the command table and apps.toml.

Run ``python -m neurokit.cli.reference`` from the repository root after
changing a command or an apps.toml setting. CI runs it with ``--check``.
"""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from pydantic import BaseModel

from neurokit.app.apps_file import AppsFile
from neurokit.cli.commands import COMMANDS
from neurokit.cli.transport import AppEntry

REFERENCE = Path("docs/reference/cli.md")
USAGE = "usage: python -m neurokit.cli.reference [--check]"
_HEAD = """# neurokit command reference

`python -m neurokit.cli.reference` writes this page from the command table in src/cli/commands.py. Run it from the repository root after changing a command; do not edit the page by hand.

Operator commands act on a saved app: the one `--app <name>` names, or the default app. Run `neurokit <command> --help` for the same text."""
_APPS_EXAMPLE = """default = "notes"

[apps.notes]
ssh = "myserver"
compose_project = "ai"
service = "notes-gateway"
admin_service = "notes-admin"
app_user = 10000
compose_files = ["/srv/ai/compose.yaml"]
env_file = "/srv/ai/.env"
"""


def main(
    argv: Sequence[str],
    stdout: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    """Writes the reference page, or with ``--check`` compares it.

    Args:
        argv: The words after the module name.
        stdout: Where a written page's path is printed.
        stderr: Where a stale page and usage mistakes are printed.

    Returns:
        0 when written or current, 1 when the page differs, or 2 for a
        usage mistake.
    """
    page = render_reference()
    match list(argv):
        case []:
            REFERENCE.parent.mkdir(parents=True, exist_ok=True)
            REFERENCE.write_text(page, encoding="utf-8")
            print(f"wrote {REFERENCE}", file=stdout)
            return 0
        case ["--check"]:
            try:
                current = REFERENCE.read_text(encoding="utf-8")
            except FileNotFoundError:
                current = None
            if current == page:
                return 0
            print(
                f"{REFERENCE} differs from the commands; run "
                "python -m neurokit.cli.reference",
                file=stderr,
            )
            return 1
    print(USAGE, file=stderr)
    return 2


def render_reference() -> str:
    """Returns the whole page: each command by group, then apps.toml.

    Returns:
        The page's Markdown, ending in a newline.
    """
    parts = [_HEAD]
    group = None
    for command in COMMANDS:
        if command.group != group:
            parts.append(f"## {command.group}")
            group = command.group
        summary = command.summary[0].upper() + command.summary[1:]
        parts.append(f"### {command.name}")
        parts.append(f"{summary}.")
        parts.append(_fence_code("text", command.usage))
        parts.append("Example:")
        parts.append(_fence_code("sh", command.example))
    parts.append("## Config file")
    parts.append(
        "`neurokit app` saves apps in ~/.config/neurokit/apps.toml. "
        "Edit the file or use `neurokit app`, which rewrites the file "
        "and drops its comments. Its keys:"
    )
    parts.append(_list_fields(AppsFile))
    parts.append("Each `[apps.<name>]` table has these keys:")
    parts.append(_list_fields(AppEntry))
    parts.append("For example:")
    parts.append(_fence_code("toml", _APPS_EXAMPLE.rstrip("\n")))
    return "\n\n".join(parts) + "\n"


def _fence_code(language: str, text: str) -> str:
    """Fences text as it is, so the page shows what ``--help`` prints.

    Args:
        language: The fence's language, such as ``sh``.
        text: The lines to fence.

    Returns:
        The fenced block.
    """
    return f"```{language}\n{text}\n```"


def _list_fields(model: type[BaseModel]) -> str:
    """Lists a model's keys with their descriptions, one item each.

    Args:
        model: The pydantic model of one apps.toml table.

    Returns:
        A Markdown list.
    """
    items = []
    for name, field in model.model_fields.items():
        need = "required" if field.is_required() else "optional"
        items.append(f"- `{name}` ({need}): {field.description}.")
    return "\n".join(items)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
