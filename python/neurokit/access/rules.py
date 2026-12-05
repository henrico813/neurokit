"""Pure decisions on the messages that may prove an account.

``judge_proofs`` waits for nothing and reads no clock; ``register.py``
owns the waiting and the ten-minute limit. Each refusal names an access
rule, such as ``proof-one-author``.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from neurokit.access.facts import AccountKind, Bot, Place, Proof

_AGAIN = "; run neurokit auth grant again"


@dataclass(frozen=True)
class Refusal:
    """An access rule that failed, and the operator's next step.

    A command prints it as ``<program>: [<rule>] <line>``.
    """

    rule: str
    line: str


def judge_proofs(
    proofs: Sequence[Proof],
    code: str,
    bot: Bot,
    places: Sequence[Place],
) -> Proof | Refusal | None:
    """Returns the valid proof, a refusal, or None when no proof arrived.

    Only messages from a registered place count. When two accounts post
    the code, the refusal is ``proof-one-author``. The other rules judge
    the first message that holds the code. Matching ignores letter case,
    hyphens and outer spaces.

    Args:
        proofs: Messages that mention the bot, oldest first.
        code: The code shown to the operator, such as ``K7QF-2MXD``.
        bot: The bot the messages mention.
        places: The registered places.

    Returns:
        The proof to confirm, the first refusal, or None when no
        registered place has a message that holds the code.
    """
    wanted = _normalize_code(code)
    place_ids = {place.id for place in places}
    holding = [
        proof
        for proof in proofs
        if proof.place_id in place_ids
        and wanted in _normalize_code(proof.text)
    ]
    if not holding:
        return None
    first = holding[0]
    if len({proof.account.id for proof in holding}) > 1:
        return Refusal(
            "proof-one-author", "two accounts posted the code" + _AGAIN
        )
    if first.ordinary is not True:
        return Refusal(
            "proof-ordinary",
            "the code came edited, as a reply or in a system message" + _AGAIN,
        )
    if first.account.kind is not AccountKind.PERSON:
        return Refusal(
            "proof-from-person", "a bot or webhook posted the code" + _AGAIN
        )
    if _normalize_code(first.text) != wanted:
        return Refusal(
            "proof-code-alone",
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
