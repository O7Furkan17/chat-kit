"""The bytes the server writes for events, records and event pages.

An event is serialized once, when it is appended. A record, a page of the
events route and a stream frame (`chat_kit.api.sse`) all reuse those bytes,
so every route carries the same bytes for a record (CONTRACT.md §8.8).
"""

from collections.abc import Iterable

from pydantic import JsonValue
from pydantic_core import to_json

from chat_kit.contract import ChatEvent


def event_json(event: ChatEvent) -> bytes:
    """Serialize an event as the log stores it.

    The JSON is compact UTF-8 with `type` first and absent fields left out
    (§2.2, §3.1). A line feed or carriage return inside a string is escaped,
    so the bytes are one line.

    Args:
        event: A validated event.

    Returns:
        The event's JSON.
    """
    return event.model_dump_json().encode()


def record_json(seq: int, data: bytes) -> bytes:
    """Write a record around stored event bytes, as `EventRecord` does.

    Args:
        seq: The record's position in the log.
        data: The event's stored bytes.

    Returns:
        The record's JSON.
    """
    return b'{"seq":%d,"event":%b}' % (seq, data)


def events_page_json(
    records: Iterable[tuple[int, bytes]],
    *,
    has_more: bool,
    last_seq: int,
    archived: bool,
) -> bytes:
    """Write a page of the events route, as `EventsPage` does.

    Args:
        records: Each record's `seq` and stored event bytes, in `seq` order.
        has_more: Whether the log holds records after the page.
        last_seq: The `seq` of the log's last record.
        archived: Whether the conversation is archived.

    Returns:
        The page's JSON, with the fields in the model's order.
    """
    events = b",".join(record_json(seq, data) for seq, data in records)
    return b'{"events":[%b],"hasMore":%b,"lastSeq":%d,"archived":%b}' % (
        events,
        to_json(has_more),
        last_seq,
        to_json(archived),
    )


def compact_size(value: JsonValue) -> int:
    """The JSON size of a parsed value, as CONTRACT.md §2.5 counts it.

    The value is written compact: every character as itself except the
    quotation mark, the backslash and the control characters, which are
    escaped.

    Args:
        value: A parsed JSON value.

    Returns:
        The number of UTF-8 bytes.
    """
    return len(to_json(value))
