"""Prepares model-produced text for the log (CONTRACT.md §2.5, §2.7)."""

from typing import Final

# The most bytes one code point can take inside a JSON string: a control
# character written as `\u00XX`.
_MAX_ESCAPED_SIZE: Final = 6

# The bytes of each character a compact JSON string escapes (§2.5); every
# other character takes its UTF-8 bytes.
_ESCAPED_SIZE: Final = dict.fromkeys(map(chr, range(0x20)), _MAX_ESCAPED_SIZE) | (
    dict.fromkeys('"\\\b\f\n\r\t', 2)
)


def sanitize(text: str) -> str:
    """Make a model-produced string safe to write.

    NUL is removed and each unpaired surrogate becomes U+FFFD. A high and a
    low surrogate held as two code points become the one character they
    encode.

    Args:
        text: The text as the model produced it.

    Returns:
        The text, ready for the log.
    """
    paired = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return paired.replace("\x00", "")


def split_text(text: str, *, budget_bytes: int) -> list[str]:
    """Split text into parts that each fit the budget once written as JSON.

    The text is cut only between code points, and each part is as long as
    the budget allows. A part's size is the bytes it takes inside a JSON
    string, escapes included, without the quotes.

    Args:
        text: Sanitized text.
        budget_bytes: The most bytes one part may take.

    Returns:
        The parts in order; none for empty text.

    Raises:
        ValueError: If the budget is below 6 bytes, which one code point can
            take.
    """
    if budget_bytes < _MAX_ESCAPED_SIZE:
        raise ValueError(f"the budget must be at least {_MAX_ESCAPED_SIZE} bytes")
    if len(text) * _MAX_ESCAPED_SIZE <= budget_bytes:
        return [text] if text else []
    parts: list[str] = []
    start = 0
    size = 0
    for index, char in enumerate(text):
        char_size = _ESCAPED_SIZE.get(char) or len(char.encode())
        if size + char_size > budget_bytes:
            parts.append(text[start:index])
            start, size = index, 0
        size += char_size
    parts.append(text[start:])
    return parts
