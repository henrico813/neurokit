"""The NeuroKit plugin that Hermes loads from its plugins folder.

``neurokit app-provider start`` copies this file into the profile,
beside the settings.json that names the app.
"""

import logging
from pathlib import Path

_SKILL_READERS = frozenset({"skills_list", "skill_view"})
_NOT_LOADED = "The app did not load; ask the admin."


def register(ctx: object) -> None:
    """Registers the app's tools, hooks and skills with Hermes's ctx.

    When the app does not load, it registers a hook that blocks every tool
    but the skill readers, since Hermes would run on with no guard.

    Args:
        ctx: The Hermes plugin context that receives each registration.
    """
    try:
        # Imported here, so start can copy this package without fastmcp.
        from neurokit.gateway.plugin import register_app

        register_app(ctx, Path(__file__).with_name("settings.json"))
    except Exception as error:
        logging.getLogger(__name__).error("the app did not load: %s", error)
        ctx.register_hook("pre_tool_call", _refuse_all_but_readers)


def _refuse_all_but_readers(*, tool_name: str, **_: object) -> dict | None:
    """Blocks every tool but skills_list and skill_view.

    register installs it only when the app fails to load.

    Args:
        tool_name: The name of the tool that Hermes is about to call.

    Returns:
        None to let the call run, or a dict that blocks it with a message.
    """
    if tool_name in _SKILL_READERS:
        return None
    return {"action": "block", "message": _NOT_LOADED}
