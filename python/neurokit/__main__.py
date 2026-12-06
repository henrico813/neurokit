"""Runs one command of a tool file for ``neurokit mcp``.

``neurokit mcp`` runs ``handle-file`` once per call, with the tool's
file path, and puts the call's caller in NEUROKIT_CALL.
"""

import json
import os
import sys
from pathlib import Path

from neurokit.answer import answer_request
from neurokit.app.state import ScopedState
from neurokit.context import Call
from neurokit.tools import load_tool_broker

_USAGE = "usage: python -m neurokit handle-file PATH"


def _main(argv):
    """Runs the action that argv names, as _USAGE shows.

    The ``python -m neurokit`` entry point calls it with the words after
    the program name.

    Args:
        argv: The command-line words after the program name, such as
            ``["handle-file", "tools/notes.py"]``.
    """
    match argv:
        case ["handle-file", path]:
            # A program the tool starts, even during import, must not
            # inherit the answer pipe. If it leaves the handler's process
            # group and keeps it open, the reply waits up to 200 ms for it.
            os.set_inheritable(3, False)
            answer_request(load_tool_broker(Path(path)), _read_call_from_env())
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


if __name__ == "__main__":
    _main(sys.argv[1:])
