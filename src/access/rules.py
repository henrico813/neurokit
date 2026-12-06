"""Pure decisions on the messages that may prove an account.

``judge_claims`` waits for nothing and reads no clock; ``register.py``
owns the waiting and the ten-minute limit. Each refusal names an access
rule, such as ``claim-one-author``.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from neurokit.access.adapter import AccountKind, Bot, Claim, Place

_AGAIN = "; run neurokit auth grant again"


@dataclass(frozen=True)
class Refusal:
    """An access rule that failed, and the operator's next step.

    A command prints it as ``<program>: [<rule>] <line>``.
    """

    rule: str
    line: str


def judge_claims(
    claims: Sequence[Claim],
    code: str,
    bot: Bot,
    places: Sequence[Place],
) -> Claim | Refusal | None:
    """Returns the valid claim, a refusal, or None when no claim arrived.

    Only messages from a registered place count. When two accounts post
    the code, the refusal is ``claim-one-author``. The other rules judge
    the first message that holds the code. Matching ignores letter case,
    hyphens and outer spaces.

    Args:
        claims: Messages that mention the bot, oldest first.
        code: The code shown to the operator, such as ``K7QF-2MXD``.
        bot: The bot the messages mention.
        places: The registered places.

    Returns:
        The claim to confirm, the first refusal, or None when no
        registered place has a message that holds the code.
    """
    wanted = _normalize_code(code)
    place_ids = {place.id for place in places}
    holding = [
        claim
        for claim in claims
        if claim.place_id in place_ids
        and wanted in _normalize_code(claim.text)
    ]
    if not holding:
        return None
    first = holding[0]
    if len({claim.account.id for claim in holding}) > 1:
        return Refusal(
            "claim-one-author", "two accounts posted the code" + _AGAIN
        )
    if first.ordinary is not True:
        return Refusal(
            "claim-ordinary",
            "the code came edited, as a reply or in a system message" + _AGAIN,
        )
    if first.account.kind is not AccountKind.PERSON:
        return Refusal(
            "claim-from-person", "a bot or webhook posted the code" + _AGAIN
        )
    if _normalize_code(first.text) != wanted:
        return Refusal(
            "claim-code-alone",
            f"post only @{bot.name} and the code" + _AGAIN,
        )
    return first


def is_shown_name_typed(shown_name: str, typed: str) -> bool:
    """Tells whether the operator typed the shown account name.

    Spaces around the typed text are ignored; letter case is not.

    Args:
        shown_name: The account's name as the chat app shows it.
        typed: What the operator typed.

    Returns:
        True when the typed text is the shown name.
    """
    return typed.strip() == shown_name


def _normalize_code(text: str) -> str:
    """Returns text in upper case without hyphens, so codes compare loosely.

    Args:
        text: A code or a message's text.

    Returns:
        The text, stripped, upper-cased and without hyphens.
    """
    return text.replace("-", "").upper().strip()
