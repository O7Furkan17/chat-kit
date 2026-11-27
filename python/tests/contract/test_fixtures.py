import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from contract_schema import CONTRACT_DIR, schema_validator
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from chat_kit.contract import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    ActivitySnapshot,
    AnsweredCard,
    CardSource,
    Custom,
    EventRecord,
    ExpiredCard,
    OpenCard,
    RunError,
    RunFinished,
    RunInfo,
    RunStarted,
    ServerSource,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    TextSource,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
    TurnDequeuedValue,
    TurnQueuedValue,
)
from chat_kit.contract.fixtures import INVALID_SUFFIX, VALID_SUFFIX

FIXTURES_DIR = CONTRACT_DIR / "fixtures"
VALID_FILES = sorted((FIXTURES_DIR / "valid").glob(f"*{VALID_SUFFIX}"))
INVALID_FILES = sorted((FIXTURES_DIR / "invalid").glob(f"*{INVALID_SUFFIX}"))


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _by_name(paths: list[Path]) -> list[Any]:
    return [pytest.param(path, id=path.name) for path in paths]


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


# Typed as the protocol, whose methods the jsonschema stubs annotate fully.
AG_UI_EVENT: Validator = Draft202012Validator(
    _load(CONTRACT_DIR / "vendor/ag-ui/schema.json")
)

CONTRACT_RECORD = schema_validator("EventRecord")


@pytest.mark.parametrize("path", _by_name(VALID_FILES))
def test_valid_fixture_round_trips_byte_for_byte(path: Path) -> None:
    lines = _lines(path)
    records = [EventRecord.model_validate_json(line) for line in lines]

    assert [record.model_dump_json() for record in records] == lines
    assert [record.seq for record in records] == list(range(1, len(lines) + 1))


@pytest.mark.parametrize("path", _by_name(VALID_FILES))
def test_valid_fixture_events_are_ag_ui_events(path: Path) -> None:
    for line in _lines(path):
        AG_UI_EVENT.validate(json.loads(line)["event"])


@pytest.mark.parametrize("path", _by_name(VALID_FILES))
def test_valid_fixture_records_match_the_contract_schema(path: Path) -> None:
    for line in _lines(path):
        CONTRACT_RECORD.validate(json.loads(line))


@pytest.mark.parametrize("path", _by_name(VALID_FILES))
def test_valid_fixture_is_one_well_ordered_stream(path: Path) -> None:
    records = [EventRecord.model_validate_json(line) for line in _lines(path)]

    _check_stream(records)


_Log = list[dict[str, Any]]


def _swap_dequeues(log: _Log) -> None:
    log[19]["event"], log[20]["event"] = log[20]["event"], log[19]["event"]


def _dequeue_in_own_append(log: _Log) -> None:
    log[19]["event"]["timestamp"] -= 50


def _dequeue_cancelled(log: _Log) -> None:
    log[19]["event"]["value"]["reason"] = "cancelled"


def _close_before_dequeue(log: _Log) -> None:
    events = [record["event"] for record in log[19:23]]
    for record, event in zip(log[19:23], events[2:] + events[:2], strict=True):
        record["event"] = event


def _finish_with(outcome: str) -> Callable[[_Log], None]:
    def edit(log: _Log) -> None:
        log[-1]["event"]["outcome"]["type"] = outcome

    return edit


# Each breaks one rule-13 check of the walker in a valid archive log, so the
# check is shown to fail; the valid logs only show that it passes.
_BROKEN_ARCHIVES = {
    "dequeue-out-of-order": (
        "archive-while-busy",
        _swap_dequeues,
        "archive dequeues out of queue order",
    ),
    "dequeue-in-its-own-append": (
        "archive-while-busy",
        _dequeue_in_own_append,
        "an archived dequeue without conversation_archived in its append",
    ),
    "dequeue-for-another-reason": (
        "archive-while-busy",
        _dequeue_cancelled,
        "the archive append dequeues a turn for another reason",
    ),
    "close-before-dequeue": (
        "archive-while-busy",
        _close_before_dequeue,
        "the archive append closes an item before it dequeues a turn",
    ),
    "busy-archive-succeeds": (
        "archive-while-busy",
        _finish_with("success"),
        "an idle archive succeeds and a busy archive is cancelled",
    ),
    "idle-archive-cancelled": (
        "archive-while-idle",
        _finish_with("cancelled"),
        "an idle archive succeeds and a busy archive is cancelled",
    ),
}


@pytest.mark.parametrize("case", _BROKEN_ARCHIVES)
def test_stream_check_refuses_a_broken_archive(case: str) -> None:
    name, edit, message = _BROKEN_ARCHIVES[case]
    log = [
        json.loads(line)
        for line in _lines(FIXTURES_DIR / "valid" / f"{name}{VALID_SUFFIX}")
    ]
    edit(log)
    records = [EventRecord.model_validate_json(json.dumps(record)) for record in log]

    with pytest.raises(pytest.fail.Exception, match=re.escape(message)):
        _check_stream(records)


@pytest.mark.parametrize("path", _by_name(INVALID_FILES))
def test_invalid_fixture_is_rejected(path: Path) -> None:
    fixture = _load(path)
    record = fixture["record"]

    with pytest.raises(ValidationError):
        EventRecord.model_validate_json(json.dumps(record))
    # A record the schema accepts must break only the validator-only rule it
    # names, so the schema verdict is checked in both directions.
    assert CONTRACT_RECORD.is_valid(record) is not fixture["rejectedBySchema"]


def test_spec_example_is_the_text_turn_fixture() -> None:
    spec = (CONTRACT_DIR / "CONTRACT.md").read_text(encoding="utf-8")
    examples = spec.split("\n## 13. Examples\n", 1)[1]
    block = re.search(r"```jsonl\n(.*?)```", examples, re.DOTALL)

    assert block is not None
    assert block[1] == (FIXTURES_DIR / f"valid/text-turn{VALID_SUFFIX}").read_text(
        encoding="utf-8"
    )


# Stream rules ----------------------------------------------------------------
#
# The AG-UI schema checks single events and leaves ordering to the consumer, so
# this walker checks the grammar and the numbered rules of CONTRACT.md §5 that
# a log shows on its own. The fixtures stamp every record of one append with
# the same timestamp, which is how it tells appends apart.


@dataclass
class _Card:
    kind: str
    state: str


@dataclass
class _Stream:
    records: list[EventRecord]
    thread_id: str | None = None
    open_run: str | None = None
    started: set[str] = field(default_factory=set[str])
    dequeued: set[str] = field(default_factory=set[str])
    queue: list[TurnQueuedValue] = field(default_factory=list[TurnQueuedValue])
    open_message: TextMessageStart | None = None
    open_tools: set[str] = field(default_factory=set[str])
    tool_ids: set[str] = field(default_factory=set[str])
    # Text messages, tool results and cards share one id space (§2.3).
    message_ids: set[str] = field(default_factory=set[str])
    cards: dict[str, _Card] = field(default_factory=dict[str, _Card])

    def at(self, index: int) -> EventRecord | None:
        return self.records[index] if 0 <= index < len(self.records) else None


def _require(condition: bool, record: EventRecord, message: str) -> None:
    if not condition:
        pytest.fail(f"seq {record.seq}: {message}")


def _queued(event: Custom) -> TurnQueuedValue:
    return TurnQueuedValue.model_validate_json(json.dumps(event.value))


def _dequeued(event: Custom) -> TurnDequeuedValue:
    return TurnDequeuedValue.model_validate_json(json.dumps(event.value))


def _same_append(first: EventRecord, second: EventRecord | None) -> bool:
    return second is not None and second.event.timestamp == first.event.timestamp


def _start_of_append(stream: _Stream, index: int) -> list[EventRecord]:
    # The records written before `index` in the same append, in log order.
    start = index
    while start > 0 and _same_append(stream.records[index], stream.records[start - 1]):
        start -= 1
    return stream.records[start:index]


def _rest_of_append(stream: _Stream, index: int) -> list[EventRecord]:
    # The records written after `index` in the same append.
    end = index + 1
    while end < len(stream.records) and _same_append(
        stream.records[index], stream.records[end]
    ):
        end += 1
    return stream.records[index + 1 : end]


def _check_stream(records: list[EventRecord]) -> None:
    stream = _Stream(records)
    for index, record in enumerate(records):
        previous = stream.at(index - 1)
        if previous is not None:
            _require(
                record.event.timestamp >= previous.event.timestamp,
                record,
                "timestamp decreases",
            )
            if isinstance(previous.event, ToolCallEnd):
                # Rule 15: the result immediately follows the end.
                _require(
                    isinstance(record.event, ToolCallResult)
                    and record.event.tool_call_id == previous.event.tool_call_id,
                    record,
                    "TOOL_CALL_RESULT must follow TOOL_CALL_END",
                )
        if not isinstance(record.event, RunStarted):
            # Rule 4: every event lies inside a run.
            _require(stream.open_run is not None, record, "event outside a run")
        _check_event(stream, index)
    assert stream.open_run is not None or not stream.queue, "queued turns left"


def _check_event(stream: _Stream, index: int) -> None:
    record = stream.records[index]
    event = record.event
    match event:
        case RunStarted():
            _check_run_started(stream, index, event)
        case RunFinished() | RunError():
            _check_terminal(stream, index, event)
        case TextMessageStart():
            # Rule 14: text messages never overlap one another.
            _require(stream.open_message is None, record, "messages overlap")
            _require(event.message_id not in stream.message_ids, record, "id reused")
            if event.role == "user":
                _check_user_text(stream, index)
            stream.message_ids.add(event.message_id)
            stream.open_message = event
        case TextMessageContent() | TextMessageEnd():
            open_id = stream.open_message and stream.open_message.message_id
            _require(open_id == event.message_id, record, "message is not open")
            if isinstance(event, TextMessageEnd):
                stream.open_message = None
        case ToolCallStart():
            _require(event.tool_call_id not in stream.tool_ids, record, "id reused")
            if event.parent_message_id is not None:
                # Rule 16: the parent is the assistant message it overlaps.
                _require(
                    stream.open_message is not None
                    and stream.open_message.message_id == event.parent_message_id
                    and stream.open_message.role == "assistant",
                    record,
                    "parentMessageId names no open assistant message",
                )
            stream.tool_ids.add(event.tool_call_id)
            stream.open_tools.add(event.tool_call_id)
        case ToolCallEnd():
            _require(
                event.tool_call_id in stream.open_tools, record, "call is not open"
            )
            stream.open_tools.remove(event.tool_call_id)
        case ToolCallResult():
            # Rule 15, from the result's side: it never stands alone.
            previous = stream.at(index - 1)
            _require(
                previous is not None
                and isinstance(previous.event, ToolCallEnd)
                and previous.event.tool_call_id == event.tool_call_id,
                record,
                "TOOL_CALL_RESULT without its TOOL_CALL_END",
            )
            _require(event.message_id not in stream.message_ids, record, "id reused")
            stream.message_ids.add(event.message_id)
        case ActivitySnapshot():
            _check_card(stream, index, event)
        case Custom():
            _check_custom(stream, index, event)


def _check_run_started(stream: _Stream, index: int, event: RunStarted) -> None:
    record = stream.records[index]
    info = event.metadata.chat_kit
    # Rule 5: runs never nest or overlap.
    _require(stream.open_run is None, record, "a run is already open")
    _require(
        event.run_id not in stream.started | stream.dequeued,
        record,
        f"turn {event.run_id} cannot start",
    )
    if stream.thread_id is None:
        stream.thread_id = event.thread_id
    _require(event.thread_id == stream.thread_id, record, "another thread")
    queued = [value.turn_id for value in stream.queue]
    head: TurnQueuedValue | None = None
    if event.run_id in queued:
        # Rule 6: queued turns start first in, first out, as announced.
        head = stream.queue.pop(0)
        _require(head.turn_id == event.run_id, record, "queue order broken")
        _require(head.info == info, record, "RunInfo differs from turn_queued")
    else:
        # Rule 8: only server runs wait without a notice. A user turn accepted
        # while turns were queued would have been queued itself.
        _require(
            info.source == "server" or not queued,
            record,
            "an unannounced user turn starts while turns are queued",
        )
        if isinstance(info, CardSource):
            # §5.2: a card turn accepted while no run was open has the
            # answered snapshot as its input.
            following = stream.at(index + 1)
            _require(
                following is not None
                and _same_append(record, following)
                and isinstance(following.event, ActivitySnapshot)
                and following.event.message_id == info.card_id
                and isinstance(following.event.content, AnsweredCard),
                record,
                "a card turn's input is its answered snapshot",
            )
    if isinstance(info, TextSource):
        _check_user_text(stream, index + 1, None if head is None else head.text)
    stream.started.add(event.run_id)
    stream.open_run = event.run_id


def _check_user_text(stream: _Stream, index: int, text: str | None = None) -> None:
    # A user message is the input of a text turn: START, one CONTENT and END in
    # the RUN_STARTED append, right after it.
    run_started = stream.records[index - 1]
    _require(
        isinstance(run_started.event, RunStarted)
        and isinstance(run_started.event.metadata.chat_kit, TextSource),
        run_started,
        "user text is only the input of a text turn",
    )
    events = [
        record.event
        for record in stream.records[index : index + 3]
        if _same_append(run_started, record)
    ]
    match events:
        case [
            TextMessageStart(role="user") as start,
            TextMessageContent() as content,
            TextMessageEnd() as end,
        ] if content.message_id == start.message_id == end.message_id:
            _require(
                text is None or content.delta == text,
                run_started,
                "the user message is not the queued text",
            )
        case _:
            pytest.fail(
                f"seq {run_started.seq}: a text turn's input is START, one "
                "CONTENT and END of a user message in the same append"
            )


def _check_terminal(stream: _Stream, index: int, event: RunFinished | RunError) -> None:
    record = stream.records[index]
    if isinstance(event, RunFinished):
        _require(event.run_id == stream.open_run, record, "ends another run")
        _require(event.thread_id == stream.thread_id, record, "another thread")
    # Rule 17: every item is closed before the terminal event.
    _require(stream.open_message is None, record, "message left open")
    _require(not stream.open_tools, record, "tool call left open")
    # Rule 7: exactly one terminal event; the run is closed from here on.
    stream.open_run = None
    if stream.queue:
        # Rule 6: the next queued turn starts in the terminal event's append.
        following = stream.at(index + 1)
        _require(
            following is not None
            and _same_append(record, following)
            and isinstance(following.event, RunStarted),
            record,
            "the next queued turn does not start in the terminal append",
        )


def _check_card(stream: _Stream, index: int, event: ActivitySnapshot) -> None:
    record = stream.records[index]
    content = event.content
    card = stream.cards.get(event.message_id)
    if isinstance(content, OpenCard):
        # Rules 19-21: a card opens once, with its first snapshot.
        _require(
            event.message_id not in stream.message_ids,
            record,
            "an open snapshot must be the card's first",
        )
        # Rule 20: one open card per kind.
        _require(
            all(
                other.kind != event.activity_type or other.state != "open"
                for other in stream.cards.values()
            ),
            record,
            f"another {event.activity_type} card is open",
        )
        _require(stream.open_message is None, record, "card inside a message")
        stream.message_ids.add(event.message_id)
        stream.cards[event.message_id] = _Card(event.activity_type, "open")
        return
    # Rule 21: a final state follows exactly one open snapshot.
    if card is None or card.state != "open":
        pytest.fail(f"seq {record.seq}: snapshot for a card that is not open")
    _require(card.kind == event.activity_type, record, "card kind changed")
    card.state = content.state
    if isinstance(content, ExpiredCard):
        # Rule 20: a card expires only when a newer card of its kind opens, in
        # the same append.
        following = stream.at(index + 1)
        _require(
            following is not None
            and _same_append(record, following)
            and isinstance(following.event, ActivitySnapshot)
            and isinstance(following.event.content, OpenCard)
            and following.event.activity_type == event.activity_type,
            record,
            "expiry without a newer card of the same kind",
        )
        return
    # §5.2: an answered snapshot is written only at acceptance, right after
    # the RUN_STARTED or the turn_queued of the answer.
    previous = stream.records[index - 1]
    info: RunInfo | None = None
    if isinstance(previous.event, RunStarted):
        info = previous.event.metadata.chat_kit
    elif isinstance(previous.event, Custom) and previous.event.name == TURN_QUEUED:
        info = _queued(previous.event).info
    _require(
        _same_append(previous, record)
        and isinstance(info, CardSource)
        and info.card_id == event.message_id
        and info.action == content.action,
        record,
        "an answered snapshot is written only with its answer's acceptance",
    )


def _check_custom(stream: _Stream, index: int, event: Custom) -> None:
    record = stream.records[index]
    if event.name == TURN_QUEUED:
        value = _queued(event)
        _require(
            value.turn_id not in stream.started | stream.dequeued
            and value.turn_id not in [other.turn_id for other in stream.queue],
            record,
            f"turn {value.turn_id} cannot be queued",
        )
        stream.queue.append(value)
        if isinstance(value.info, CardSource):
            following = stream.at(index + 1)
            _require(
                following is not None
                and isinstance(following.event, ActivitySnapshot)
                and isinstance(following.event.content, AnsweredCard),
                record,
                "a queued card answer is followed by its answered snapshot",
            )
        return
    if event.name == TURN_DEQUEUED:
        value = _dequeued(event)
        if value.reason == "archived":
            # Rule 13: an archive dequeues every queued turn, oldest first, in
            # the append that writes conversation_archived.
            _require(
                bool(stream.queue) and stream.queue[0].turn_id == value.turn_id,
                record,
                "archive dequeues out of queue order",
            )
            _require(
                any(
                    isinstance(later.event, Custom)
                    and later.event.name == CONVERSATION_ARCHIVED
                    for later in _rest_of_append(stream, index)
                ),
                record,
                "an archived dequeue without conversation_archived in its append",
            )
        remaining = [other for other in stream.queue if other.turn_id != value.turn_id]
        _require(
            len(remaining) < len(stream.queue),
            record,
            f"turn {value.turn_id} is not queued",
        )
        stream.queue = remaining
        stream.dequeued.add(value.turn_id)
        return
    # Rule 22: inside a text message only the queue notices may appear.
    _require(stream.open_message is None, record, "CUSTOM inside a message")
    if event.name == CONVERSATION_ARCHIVED:
        # Rule 13: the queue is empty, the items are closed, and only the
        # RUN_FINISHED of the same append follows.
        _require(not stream.queue, record, "turns still queued at archive")
        _require(not stream.open_tools, record, "tool call open at archive")
        following = stream.at(index + 1)
        _require(
            following is not None
            and _same_append(record, following)
            and isinstance(following.event, RunFinished)
            and index + 2 == len(stream.records),
            record,
            "conversation_archived must be the log's last item",
        )
        _require(
            all(
                _dequeued(earlier.event).reason == "archived"
                for earlier in _start_of_append(stream, index)
                if isinstance(earlier.event, Custom)
                and earlier.event.name == TURN_DEQUEUED
            ),
            record,
            "the archive append dequeues a turn for another reason",
        )
        # Rule 13: (1) the dequeues, then (2) the closing records.
        kinds = [
            isinstance(earlier.event, Custom) and earlier.event.name == TURN_DEQUEUED
            for earlier in _start_of_append(stream, index)
        ]
        _require(
            kinds == sorted(kinds, reverse=True),
            record,
            "the archive append closes an item before it dequeues a turn",
        )
        # Rule 13: with no run open, the archive writes its own server run,
        # which succeeds; an archive that closes a running turn cancels it.
        previous = stream.at(index - 1)
        idle = (
            previous is not None
            and _same_append(previous, record)
            and isinstance(previous.event, RunStarted)
            and isinstance(previous.event.metadata.chat_kit, ServerSource)
        )
        assert following is not None
        assert isinstance(following.event, RunFinished)
        _require(
            following.event.outcome.type == ("success" if idle else "cancelled"),
            following,
            "an idle archive succeeds and a busy archive is cancelled",
        )
