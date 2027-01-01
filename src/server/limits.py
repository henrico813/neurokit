"""How many handlers run at once, and how much a request may send.

Read ``HandlerSlots`` first. Slots are taken in arrival order, so a
command with lock write, which takes every slot, is not starved by
reads that arrive after it.
"""

import threading
import time
from collections import deque
from collections.abc import Callable
from enum import Enum

# A slot wait rechecks the deadline and the caller at least this often.
_SLOT_POLL_SECONDS = 0.05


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
        check comes before the take test, so a cancelled call never takes
        slots.
        A hang-up is checked only once the request must wait, because
        Python reads the socket here while Go's read loop notices the
        close on another goroutine, usually after the slots were taken.

        Args:
            count: The number of slots the request needs.
            deadline: The time.monotonic() value at which the wait gives up.
            is_stopped: Returns True once the call is cancelled.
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
        max_handlers: The number of handlers the tool allows.

    Returns:
        The number of slots the command must take.
    """
    if lock == "write":
        return max_handlers
    return 1
