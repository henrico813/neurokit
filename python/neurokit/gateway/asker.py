"""Answers the in-process server's ask from Hermes's approval message.

Hermes shows its approval message before the tool body runs, so when the
server asks, the person's choice is already in the call's record.
"""

from neurokit.app.approvals import ApprovalUnavailable, Ask, Outcome
from neurokit.gateway.hooks import CallRecord


class HermesAsker:
    """An Asker that reads one call's recorded choice and asks no one.

    The plugin makes one for each call and passes in that call's record,
    so a choice never carries over to another call.
    """

    def __init__(self, record: CallRecord) -> None:
        """Keeps the record of the call the body runs.

        The record is a frozen snapshot, so the choice is the one the call
        held when plugin.py took it.

        Args:
            record: The call's record, which holds the person's choice.
        """
        self._record = record

    async def ask(self, question: Ask) -> Outcome:
        """Returns YES after an Allow button was pressed, and NO after Deny.

        Hermes shows its approval message before the body runs, so the
        choice is already recorded when this is called.

        Args:
            question: The server's question. It goes unused, since the
                recorded choice answers it.

        Returns:
            Outcome.YES after Allow, or Outcome.NO after Deny.

        Raises:
            ApprovalUnavailable: When no choice was recorded, such as after
                a timeout or under /yolo, which shows no approval message.
        """
        if self._record.choice == "approved":
            return Outcome.YES
        if self._record.choice == "denied":
            return Outcome.NO
        raise ApprovalUnavailable("no choice was recorded for this call")
