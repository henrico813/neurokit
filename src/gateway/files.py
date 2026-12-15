"""Sends the files that tools behind MCP servers return, and deletes some.

A server writes each file into its output folder, which is mounted in the
gateway's container too. Only the files of a tool that install.toml's
``delete_files_from`` names are deleted, an hour after they come back.
Read ``deliver_files`` first, then ``sweep_files_forever``.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from neurokit.answer import Fail
from neurokit.app.calls import Request
from neurokit.app.server_calls import FilesReply, ReturnedFile
from neurokit.app.state import StateStore
from neurokit.gateway.hooks import TurnStore
from neurokit.gateway.profile import CHAT_APPS

# A returned file is deleted once it is this many seconds old.
_FILE_SECONDS = 3600
# The sweep runs this often, so a file goes at most this long past
# _FILE_SECONDS.
_SWEEP_SECONDS = 600
_MIB = 1024 * 1024
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FilesSent:
    """A command's result, and what the model may know of each file.

    Each entry of ``files`` holds the file's name and size, and either
    ``"sent": True`` or a ``"refused"`` sentence. No entry holds a path.
    """

    result: object
    files: tuple[dict, ...]


def deliver_files(
    reply: FilesReply,
    request: Request,
    *,
    session_id: str,
    output_dir: Path,
    state: StateStore,
    turns: TurnStore,
    delete_files: bool = False,
    clock: Callable[[], float] = time.time,
) -> FilesSent:
    """Queues each returned file for the session's reply, or a refusal.

    A file over NeuroKit's limit for the chat app gets a too-big line
    instead of a ``MEDIA:`` line. With delete_files, every file is
    recorded in kit.db first, so the sweep deletes it whether or not it
    was sent. Without it, no file is recorded or deleted. A file that
    _find_returned_file refuses raises Fail, with code unexpected, before
    any file is recorded or queued.

    Args:
        reply: The server's result and its returned files.
        request: Who asked, and through which chat app.
        session_id: The Hermes session whose next reply gets the lines.
        output_dir: Where the tool's output folder is mounted here.
        state: kit.db's store, which records each file.
        turns: The turn store that queues the reply lines.
        delete_files: True when install.toml deletes this tool's files.
        clock: Returns the current time in seconds, for the record.

    Returns:
        The result, with each file's name, size and outcome.
    """
    root = output_dir.resolve()
    paths = [_find_returned_file(root, returned) for returned in reply.files]
    cap = CHAT_APPS[request.platform].max_file_bytes
    chat_app = request.platform.capitalize()
    now = clock()
    seen = []
    for path, returned in zip(paths, reply.files, strict=True):
        size = returned.size
        if delete_files:
            state.record_file(
                path, request.app, request.person, size, returned.sha256, now
            )
        if size > cap:
            refusal = (
                f"{returned.name} is {_format_size(size)}, over NeuroKit's"
                f" {_format_size(cap)} limit for {chat_app}, so it was not"
                " sent."
            )
            turns.add_reply_line(session_id, refusal)
            outcome = {"refused": refusal}
        else:
            turns.add_reply_line(session_id, f"MEDIA:{path}")
            outcome = {"sent": True}
        seen.append({"name": returned.name, "size": size, **outcome})
    return FilesSent(reply.result, tuple(seen))


async def sweep_files_forever(
    state: StateStore, clock: Callable[[], float] = time.time
) -> None:
    """Sweeps old returned files at once, then every _SWEEP_SECONDS.

    It runs on the plugin's loop, which owns kit.db, until the gateway
    stops. A failed sweep is logged, and the next one tries again.

    Args:
        state: kit.db's store, which lists the returned files.
        clock: Returns the current time in seconds.
    """
    while True:
        try:
            await sweep_returned_files(state, clock())
        except Exception:
            _log.exception("the returned-file sweep failed")
        await asyncio.sleep(_SWEEP_SECONDS)


async def sweep_returned_files(state: StateStore, now: float) -> None:
    """Deletes each recorded file that is _FILE_SECONDS old, and only those.

    A file it cannot delete stays recorded for the next sweep. Its emptied
    request folder is removed too. Each file's unlink and kit.db write run
    on the loop, so the sweep yields to the loop's calls after each file.

    Args:
        state: kit.db's store, which lists the returned files.
        now: The current time, in seconds.
    """
    for path in state.find_old_files(now - _FILE_SECONDS):
        await asyncio.sleep(0)
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            _log.warning("cannot delete returned file %s: %s", path, error)
            continue
        # rmdir refuses a folder that still holds a file.
        with contextlib.suppress(OSError):
            path.parent.rmdir()
        state.mark_file_deleted(path, now)


def _find_returned_file(root: Path, returned: ReturnedFile) -> Path:
    """Returns the file's path, checked to sit in its request folder.

    The server checks this too, but the gateway trusts no server with a
    path, since a wrong one could send any file the gateway can read,
    another friend's returned file included.

    Args:
        root: The resolved output folder.
        returned: One file from the server's reply.

    Returns:
        The file's absolute path, which has no symlink in it.

    Raises:
        Fail: When the path is not a regular file directly in a request
            folder of root, passes through a symlink or ``..``, holds
            whitespace, or has a size other than the server's. Its code is
            unexpected.
    """
    path = root / returned.path
    # resolve() changes a path with a symlink or ".." in it, so an
    # unchanged path names the file in the folder the server named.
    in_request_folder = path.parent.parent == root and path.resolve() == path
    # A MEDIA line's path ends at the first whitespace.
    has_whitespace = any(char.isspace() for char in returned.path)
    if (
        in_request_folder
        and not has_whitespace
        and path.is_file()
        and path.stat().st_size == returned.size
    ):
        return path
    raise Fail(
        "unexpected",
        "The tool returned a file that the gateway cannot safely send.",
    )


def _format_size(size: int) -> str:
    """Returns size in MiB from 1 MiB up, such as "20 MiB", else in bytes.

    Args:
        size: A size in bytes.

    Returns:
        The size as a person reads it, such as "20.5 MiB" or "33 bytes".
    """
    if size < _MIB:
        return f"{size} bytes"
    return f"{size / _MIB:.1f}".removesuffix(".0") + " MiB"
