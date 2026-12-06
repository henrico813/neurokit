"""The handler slots case from the Go broker's ``broker_test.go``."""

import threading
import time

from neurokit.server.limits import HandlerSlots, SlotWait


class TestHandlerSlots:
    """Slots go to waiting requests in the order they asked."""

    def test_waiting_write_keeps_its_place(self):
        """A later read cannot take a slot that a waiting write needs.

        Without the queue order, a steady stream of reads would keep one
        slot busy, and a write that needs every slot would never run.
        """

        def return_false() -> bool:
            """Stands for a stop or a hang-up that never comes."""
            return False

        write_waits = threading.Event()
        write_result = []

        def mark_write_waiting() -> bool:
            """Tells the test the write is queued; its client stays."""
            write_waits.set()
            return False

        def wait_for_both_slots() -> None:
            """Asks for both slots, as a write lock does."""
            write_result.append(
                slots.acquire_slots(
                    2, time.monotonic() + 5, return_false, mark_write_waiting
                )
            )

        # A first read holds one of the two slots.
        slots = HandlerSlots(2)
        first = slots.acquire_slots(
            1, time.monotonic() + 5, return_false, return_false
        )
        assert first == SlotWait.TAKEN
        # A write needing both slots queues behind it.
        write = threading.Thread(target=wait_for_both_slots)
        write.start()
        assert write_waits.wait(5)
        # A later read must wait behind the write, though one slot is free.
        later = slots.acquire_slots(
            1, time.monotonic() + 0.2, return_false, return_false
        )
        # Freeing the first read's slot lets the write take both.
        slots.release_slots(1)
        write.join(5)

        assert later == SlotWait.DEADLINE_PASSED
        assert write_result == [SlotWait.TAKEN]
