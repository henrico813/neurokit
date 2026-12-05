"""Writes a tool's manifest, and runs its commands for serve and mcp.

The manifest tells serve to run ``handle`` once per request and
``check`` once at start. ``neurokit mcp`` runs ``handle-file`` once per
call, with the tool's file path instead of a module name, and puts the
call's caller in NEUROKIT_CALL.
"""

import importlib
import json
import os
import sys
from pathlib import Path

from neurokit.answer import answer_request
from neurokit.app.state import ScopedState
from neurokit.broker import Broker
from neurokit.context import Call
from neurokit.manifest import build_manifest
from neurokit.tools import load_tool_broker

_USAGE = """usage: python -m neurokit manifest MODULE PATH
       python -m neurokit handle MODULE
       python -m neurokit handle-file PATH
       python -m neurokit check MODULE"""


def _main(argv):
    """Runs the action that argv names, as _USAGE shows.

    The ``python -m neurokit`` entry point calls it with the words after
    the program name.

    Args:
        argv: The command-line words after the program name, such as
            ``["check", "greeter"]``.
    """
    match argv:
        case ["manifest", module_name, path]:
            broker = _find_broker(module_name)
            try:
                text = json.dumps(
                    build_manifest(broker, module_name), indent=2
                )
            except ValueError as error:
                sys.exit(f"neurokit manifest: {error}")
            with open(path, "w") as out:
                out.write(text + "\n")
        case ["handle", module_name]:
            # A program the tool starts, even during import, must not
            # inherit the answer pipe. If it leaves the handler's process
            # group and keeps it open, the broker's reply waits up to 200 ms
            # for it.
            os.set_inheritable(3, False)
            answer_request(_find_broker(module_name))
        case ["handle-file", path]:
            # The answer pipe stays out of the tool's programs, as for handle.
            os.set_inheritable(3, False)
            answer_request(load_tool_broker(Path(path)), _read_call_from_env())
        case ["check", module_name]:
            check_function = _find_broker(module_name).check_function
            if check_function:
                check_function()
        case _:
            sys.exit(_USAGE)


def _read_call_from_env():
    """Returns the Call that ``neurokit mcp`` wrote to NEUROKIT_CALL.

    The Call keeps no tool state, since ``neurokit mcp`` serves no tool
    that sets state.

    Returns:
        The Call with the caller's person, app, conversation and way in,
        and the call's output folder or None.
    """
    fields = json.loads(os.environ["NEUROKIT_CALL"])
    output_dir = fields.pop("output_dir")
    return Call(
        **fields,
        state=ScopedState(None, None),
        output_dir=None if output_dir is None else Path(output_dir),
    )


def _find_broker(module_name):
    """Returns the module's one Broker, or exits naming the module.

    The module must define exactly one Broker at its top level. Otherwise
    the process exits with a message that names the module.

    Args:
        module_name: The dotted name of the module to import.

    Returns:
        The Broker that the module defines.
    """
    module = importlib.import_module(module_name)
    brokers = [
        value for value in vars(module).values() if isinstance(value, Broker)
    ]
    if len(brokers) != 1:
        sys.exit(
            f"neurokit: {module_name} must define one Broker, "
            f"not {len(brokers)}"
        )
    return brokers[0]


if __name__ == "__main__":
    _main(sys.argv[1:])
