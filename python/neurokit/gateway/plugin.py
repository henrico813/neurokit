"""The NeuroKit plugin inside Hermes: one Hermes tool per app command.

The plugin's ``register`` calls ``register_app`` once, when Hermes
loads the plugin. Each tool body runs its command through the in-process
server, on the plugin's own event loop thread. Read ``register_app``
first, then ``make_tool_handler``.
"""

import asyncio
import json
import re
import threading
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from neurokit.answer import NOT_SENT, Done, Fail
from neurokit.app.app_runtime import load_app_brokers
from neurokit.app.approvals import AskStore
from neurokit.app.calls import Request, call_command
from neurokit.app.config import load_app_config, load_install_config
from neurokit.app.mcp_server import ToolSet, build_server
from neurokit.app.state import StateStore
from neurokit.gateway.asker import HermesAsker
from neurokit.gateway.hooks import (
    ServedApp,
    TurnStore,
    check_tool_call,
    digest_call_args,
    record_human_choice,
    remember_sender,
)

if TYPE_CHECKING:
    from fastmcp import FastMCP

_UNCHECKED = {
    "error": "This call was not checked by the app, so it was not run.",
    "code": "approval-unavailable",
    "write": NOT_SENT,
}
_DESCRIPTION = re.compile(r"^description:(.*)$", re.MULTILINE)


def register_app(ctx: object, settings_path: Path) -> None:
    """Registers the app that settings.json names with Hermes's ctx.

    It registers each skill, each command as a tool, then the three hooks.
    A config error raises, and the plugin's ``register`` then blocks tools.

    Args:
        ctx: The Hermes plugin context that receives each registration.
        settings_path: The settings.json file that names the app folder
            and the install config.
    """
    settings = json.loads(settings_path.read_text())
    app_dir = Path(settings["app_dir"])
    app = load_app_config(app_dir / "app.toml")
    install = load_install_config(Path(settings["install"]))
    tools = ToolSet(load_app_brokers(app_dir, app))
    loop = _start_loop_thread()
    server = asyncio.run_coroutine_threadsafe(
        _build_app_server(tools, install.data_dir / "kit.db"), loop
    ).result()
    names = sorted(tools._commands)
    skills = _find_skills(app_dir / app.skills)
    served = ServedApp(
        app_name=app.name,
        instructions=app.instructions,
        people_path=install.people,
        titles={name: tools._find_definition(name)["title"] for name in names},
        marked=frozenset(
            name for name in names if tools._requires_approval(name)
        ),
        skill_names=tuple(name for name, _, _ in skills),
        turns=TurnStore(),
    )
    for name, path, description in skills:
        ctx.register_skill(name, path, description)
    for name in names:
        definition = tools._find_definition(name)
        ctx.register_tool(
            name=name,
            toolset=f"neurokit-{app.name}",
            schema={
                "name": name,
                "description": definition["description"],
                "parameters": definition["inputSchema"],
            },
            handler=make_tool_handler(served, name, server=server, loop=loop),
            description=definition["description"],
        )
    # Hooks go last, so after a failed load the plugin's fallback hook is
    # the only one.
    ctx.register_hook("pre_llm_call", partial(remember_sender, served))
    ctx.register_hook("pre_tool_call", partial(check_tool_call, served))
    ctx.register_hook(
        "post_approval_response", partial(record_human_choice, served)
    )


def make_tool_handler(
    served: ServedApp,
    command: str,
    *,
    server: "FastMCP",
    loop: asyncio.AbstractEventLoop,
) -> Callable[..., str]:
    """Returns the Hermes tool body that runs command for the turn's person.

    The body runs only a call that check_tool_call stored. It returns the
    result or the refusal as JSON text, since Hermes wants a string.

    Args:
        served: The app's ServedApp, which holds the stored turns.
        command: The name of the command that this tool body runs.
        server: The in-process FastMCP server that runs the command.
        loop: The event loop, on its own thread, that runs the command.

    Returns:
        The tool body. Hermes calls it with the arguments and gets JSON
        text back.
    """

    def run_command(args: dict, *, session_id: str = "", **_: object) -> str:
        """Runs the stored call on the plugin's loop and waits for it.

        Hermes calls it for each tool call. It runs only a call that
        check_tool_call stored, so an unchecked call gets the refusal in
        _UNCHECKED.

        Args:
            args: The tool arguments that Hermes passed for this call.
            session_id: The Hermes session that holds the stored call.

        Returns:
            The reply as JSON text: the result, or the error with its code
            and write outcome.
        """
        record = served.turns.take_call(
            session_id, command, digest_call_args(args)
        )
        if record is None:
            return json.dumps(_UNCHECKED)
        request = Request(
            person=record.turn.person,
            app=served.app_name,
            platform=record.turn.platform,
            conversation=record.turn.conversation,
            way_in="chat",
        )
        running = call_command(
            command, args, request, HermesAsker(record), server=server
        )
        try:
            result = asyncio.run_coroutine_threadsafe(running, loop).result()
        except Fail as failure:
            content = {
                "error": failure.message,
                "code": failure.code,
                "write": failure.write,
            }
        else:
            if isinstance(result, Done):
                content = {"result": result.result, "write": result.write}
            else:
                content = {"result": result}
        return json.dumps(content, ensure_ascii=False)

    return run_command


def _start_loop_thread() -> asyncio.AbstractEventLoop:
    """Runs a new event loop on a daemon thread and returns the loop.

    kit.db's connections refuse other threads, so every call runs here.

    Returns:
        The event loop, already running on its daemon thread.
    """
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=loop.run_forever, name="neurokit-calls", daemon=True
    )
    thread.start()
    return loop


async def _build_app_server(tools: ToolSet, db_path: Path) -> "FastMCP":
    """Opens kit.db on the loop's thread and returns the server.

    register_app runs it on the calls thread, so kit.db's connections
    open on the thread that later uses them.

    Args:
        tools: The app's tools, which the server exposes.
        db_path: The kit.db file. Its folder is created when missing.

    Returns:
        The FastMCP server, with the state and ask stores attached.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return build_server(
        tools, state=StateStore(db_path), asks=AskStore(db_path)
    )


def _find_skills(skills_dir: Path) -> list[tuple[str, Path, str]]:
    """Returns each skill's folder name, SKILL.md path and description.

    register_app calls it once when the app loads, so a skill added
    later waits for the next load. A file that cannot be read raises,
    which stops the app from loading.

    Args:
        skills_dir: The folder whose subfolders each hold a SKILL.md.

    Returns:
        One tuple per skill, in path order. The description is empty when
        the file has no description line.
    """
    skills = []
    for path in sorted(skills_dir.glob("*/SKILL.md")):
        found = _DESCRIPTION.search(path.read_text())
        description = found.group(1).strip() if found else ""
        skills.append((path.parent.name, path, description))
    return skills
