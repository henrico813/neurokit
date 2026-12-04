"""Answers the in-process server's ask from Hermes's approval message.

Hermes shows its approval message before the tool body runs, so when the
server asks, the person's choice is already in the call's record.
"""

from neurokit.app.approvals import ApprovalUnavailable, Ask, Outcome
from neurokit.gateway.hooks import CallRecord


class HermesAsker:
    """An Asker that reads one call's recorded choice and asks no one."""

    def __init__(self, record: CallRecord) -> None:
        """Keeps the record of the call the body runs."""
        self._record = record

    async def ask(self, question: Ask) -> Outcome:
        """Returns YES after an Allow button was pressed, and NO after Deny.

        Raises ApprovalUnavailable when no choice was recorded, such as
        after a timeout or under /yolo, which shows no approval message.
        """
        if self._record.choice == "approved":
            return Outcome.YES
        if self._record.choice == "denied":
            return Outcome.NO
        raise ApprovalUnavailable("no choice was recorded for this call")
