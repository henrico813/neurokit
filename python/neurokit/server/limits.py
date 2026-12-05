"""How many handlers run at once, and how much a request may send.

Read ``HandlerSlots`` first. Slots are taken in arrival order, so a
command with lock write, which takes every slot, is not starved by
reads that arrive after it.
"""

import re
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from enum import Enum
from typing import BinaryIO

# A slot wait rechecks the deadline and the client at least this often.
_SLOT_POLL_SECONDS = 0.05

# Go's chunked reader refuses a size line longer than this, and a trailer
# block whose blank end line lands past this many bytes from the block.
_MAX_CHUNK_LINE_BYTES = 4096

# One to sixteen hex digits, the only chunk sizes Go's reader accepts.
_CHUNK_SIZE = re.compile(rb"[0-9a-fA-F]{1,16}")


class SlotWait(Enum):
    """How a wait for slots ended.

    acquire_slots returns one of these. Only TAKEN means the caller holds
    slots, and it must then call release_slots.
    """

    TAKEN = "taken"
    DEADLINE_PASSED = "deadline-passed"
    CANCELLED = "cancelled"


class HandlerSlots:
    """At most max_handlers slots, taken first come, first served.

    It behaves as golang.org/x/sync/semaphore does: a request waiting at
    the front for many slots holds back the requests behind it.
    """

    def __init__(self, max_handlers: int) -> None:
        """Makes max_handlers free slots.

        A request for more than max_handlers slots never takes them; it
        ends only by deadline, stop or hang-up.

        Args:
            max_handlers: The number of handlers that may run at once.
        """
        self._free = max_handlers
        self._waiting: deque[object] = deque()
        self._lock = threading.Lock()
        self._woken = threading.Condition(self._lock)

    def acquire_slots(
        self,
        count: int,
        deadline: float,
        is_stopped: Callable[[], bool],
        is_client_gone: Callable[[], bool],
    ) -> SlotWait:
        """Waits until count slots are free, or a deadline, stop or hang-up.

        The caller holds count slots only after TAKEN, so it calls
        ``release_slots`` only then; any other result holds no slots.
        Only the request at the front of the line may take slots, so a
        queued write that needs them all is not jumped by reads. The stop
        check comes before the take test, as Go's done base context does.
        A hang-up is checked only once the request must wait, because
        Python reads the socket here while Go's read loop notices the
        close on another goroutine, usually after the slots were taken.

        Args:
            count: The number of slots the request needs.
            deadline: The time.monotonic() value at which the wait gives up.
            is_stopped: Returns True once serve is stopping.
            is_client_gone: Returns True when the caller has hung up.

        Returns:
            The SlotWait that says how the wait ended. Only TAKEN means
            the caller holds the slots.
        """
        ticket = object()
        with self._lock:
            self._waiting.append(ticket)
            try:
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return SlotWait.DEADLINE_PASSED
                    if is_stopped():
                        return SlotWait.CANCELLED
                    if self._waiting[0] is ticket and self._free >= count:
                        self._free -= count
                        self._waiting.popleft()
                        return SlotWait.TAKEN
                    if is_client_gone():
                        return SlotWait.CANCELLED
                    self._woken.wait(min(left, _SLOT_POLL_SECONDS))
            finally:
                if ticket in self._waiting:
                    self._waiting.remove(ticket)
                    self._woken.notify_all()

    def release_slots(self, count: int) -> None:
        """Frees count slots and wakes the requests waiting in order.

        Call it only after acquire_slots returns TAKEN.

        Args:
            count: The number of slots to give back, as acquire_slots took.
        """
        with self._lock:
            self._free += count
            self._woken.notify_all()


def count_slots_needed(lock: str, max_handlers: int) -> int:
    """Returns 1, or every slot for lock write, so that command runs alone.

    HandlerSlots serves waiters in order, so a waiting write also holds back
    reads that arrive after it.

    Args:
        lock: The command's lock setting, write or another value.
        max_handlers: The number of handlers the broker allows.

    Returns:
        The number of slots the command must take.
    """
    if lock == "write":
        return max_handlers
    return 1


def read_capped_body(
    stream: BinaryIO, headers: Mapping[str, str], max_bytes: int
) -> bytes:
    """Reads at most max_bytes + 1 bytes of a request body.

    Reads Content-Length and chunked bodies, as Go's server does. One
    byte over the cap tells the caller the body is too large. A body not
    read in full makes the routes set ``close_connection`` after the
    reply, so its rest is never read as the next request. A request
    with no Content-Length and no chunked encoding has no body, as in
    HTTP/1.1.

    Args:
        stream: The request's input stream, read for the body.
        headers: The request headers, read for Transfer-Encoding and
            Content-Length.
        max_bytes: The most body bytes the command accepts. One more byte
            is read, so an overlong body shows.

    Returns:
        The body, at most max_bytes plus one byte. A result longer than
        max_bytes means the body is too large.

    Raises:
        ValueError: The body ends before its Content-Length.
    """
    if "chunked" in str(headers.get("Transfer-Encoding", "")).lower():
        return _read_chunked(stream, max_bytes)
    want = read_content_length(headers)  # ValueError reads as a lost body
    if want == 0:
        return b""
    cap = min(want, max_bytes + 1)
    body = stream.read(cap)
    if len(body) < cap:
        # Go's io.ReadAll turns this into ErrUnexpectedEOF, which the
        # route answers invalid-request, so the command must not run.
        raise ValueError("body ended before its Content-Length")
    return body


def read_content_length(headers: Mapping[str, str]) -> int:
    """Returns the Content-Length, 0 when absent, or raises ValueError.

    Only ASCII digits pass, as in Go's server, so ``+50``, ``5_0`` and
    ``-5`` are refused where Python's int would read them.

    Args:
        headers: The request headers, read for Content-Length.

    Returns:
        The Content-Length as an int, or 0 when the header is absent.

    Raises:
        ValueError: The value has a character that is not an ASCII digit.
    """
    length = headers.get("Content-Length", "0")
    if re.fullmatch("[0-9]+", length) is None:
        raise ValueError(f"Content-Length {length!r} is not a number")
    return int(length)


def _read_chunked(stream: BinaryIO, max_bytes: int) -> bytes:
    """Reads a chunked body, stopping one byte past the cap.

    A body past the cap is left unread; the handler then closes the
    connection, so the rest is never read as the next request.

    Args:
        stream: The request's input stream, positioned at the body.
        max_bytes: The most body bytes the command accepts.

    Returns:
        The chunks joined into one body.

    Raises:
        ValueError: A chunk does not end with CRLF.
    """
    parts: list[bytes] = []
    total = 0
    while total <= max_bytes:
        size = _read_chunk_size(stream)
        if size == 0:
            _read_trailer(stream)
            return b"".join(parts)
        chunk = stream.read(min(size, max_bytes + 1 - total))
        total += len(chunk)
        parts.append(chunk)
        if total > max_bytes:
            return b"".join(parts)  # the rest of the chunk is left unread
        if stream.read(2) != b"\r\n":
            raise ValueError("bad chunk end")
    return b"".join(parts)


def _read_trailer(stream: BinaryIO) -> None:
    """Reads the trailer lines after the last chunk, checking size and endings.

    Python checks only the block's 4096-byte limit and that each line
    ends CRLF, so it accepts a trailer line Go's header reader would
    refuse, such as one with no colon. Go accepts the block only while
    its blank end line lands within 4096 bytes of the block's start;
    past that it errors and leaves the rest of the block unread.

    Args:
        stream: The request's input stream, positioned after the last
            chunk.

    Raises:
        ValueError: A line does not end in CRLF, or no blank line comes
            within 4096 bytes.
    """
    read_bytes = 0
    while read_bytes < _MAX_CHUNK_LINE_BYTES:
        line = stream.readline(_MAX_CHUNK_LINE_BYTES - read_bytes)
        if line == b"\r\n":  # the end of any trailers
            return
        if not line.endswith(b"\r\n"):
            raise ValueError(
                "trailer block has no blank line in its 4096 bytes"
            )
        read_bytes += len(line)
    raise ValueError("trailer block has no blank line in its 4096 bytes")


def _read_chunk_size(stream: BinaryIO) -> int:
    """Reads one chunk-size line and returns the size, as Go's reader does.

    Raises ValueError for a line Go refuses. That includes sizes such as
    ``-1``, ``+5`` and ``5_0``, which Python's ``int`` would accept.

    Args:
        stream: The request's input stream, positioned at a chunk size.

    Returns:
        The chunk's size in bytes, read as hex.

    Raises:
        ValueError: The line does not end in CRLF, or its size is not one
            to sixteen hex digits.
    """
    line = stream.readline(_MAX_CHUNK_LINE_BYTES)
    if not line.endswith(b"\r\n"):
        raise ValueError("bad chunk size line")
    digits = line[:-2].rstrip(b" \t").split(b";", 1)[0]
    if not _CHUNK_SIZE.fullmatch(digits):
        raise ValueError("bad chunk size")
    return int(digits, 16)
