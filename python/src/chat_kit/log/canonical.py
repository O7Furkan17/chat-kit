"""The meaning of a turn request, compared when a `clientTurnId` comes back.

CONTRACT.md §7.4 compares the meaning fields as RFC 8785 canonical JSON. The
server keeps only a hash and compares it with itself, so what must match RFC
8785 is which values count as equal, not the bytes: key order is ignored, a
number is its value (`1` equals `1.0`, `-0.0` equals `0`), `true` differs
from `1`, and text is compared code point for code point. Requests reach
here validated, so no string holds a surrogate code point (§2.5), every
number is finite and every whole number is within 2^53 - 1 (§2.4). A whole
float becomes an int, so it is exact. Any other float equals another exactly
when their shortest round-trip forms are equal.
"""

import hashlib
import json
from collections.abc import Mapping

from pydantic import JsonValue


def _normalized(value: JsonValue) -> JsonValue:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _normalized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalized(item) for item in value]
    return value


def _digest(fields: list[JsonValue]) -> str:
    # Sorted keys make key order irrelevant. With no surrogate code point in
    # the input, the ASCII escapes give each string one spelling.
    text = json.dumps(
        _normalized(fields),
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def text_meaning(text: str) -> str:
    """The meaning hash of a typed turn.

    Args:
        text: The turn's text.

    Returns:
        A hash equal for two requests exactly when §7.4 calls them the same.
    """
    return _digest([text])


def intent_meaning(intent: str, args: Mapping[str, JsonValue] | None) -> str:
    """The meaning hash of an intent turn. An absent `args` counts as `{}`.

    Args:
        intent: The intent name.
        args: The intent's arguments, or `None` when the request left them out.

    Returns:
        A hash equal for two requests exactly when §7.4 calls them the same.
    """
    return _digest([intent, dict(args or {})])


def answer_meaning(
    card_id: str, action: str, args: Mapping[str, JsonValue] | None
) -> str:
    """The meaning hash of a card answer. An absent `args` counts as `{}`.

    Args:
        card_id: The answered card's id.
        action: The chosen action's id.
        args: The answer's arguments, or `None` when the request left them out.

    Returns:
        A hash equal for two requests exactly when §7.4 calls them the same.
    """
    return _digest([card_id, action, dict(args or {})])
