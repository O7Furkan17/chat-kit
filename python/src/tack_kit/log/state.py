"""What the server keeps about one conversation besides its log.

`ConversationState` is the small state every append reads and rewrites. Its
size follows the queue, the open items and the turns steered into the open
run, never the length of the log.
Turns and cards are rows of their own, loaded by id.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import TypeAdapter

from tack_kit.contract import OpenCard, RunInfo, TurnStatus
from tack_kit.contract.wire import JsonObject

Source = Literal["text", "intent", "card", "server"]
"""What started a turn (CONTRACT.md §4.1)."""


@dataclass(frozen=True)
class OpenRun:
    """The run that is open.

    Attributes:
        turn_id: The turn the run belongs to.
        source: What started the turn.
        started_ms: The timestamp of its `RUN_STARTED`, where its duration
            starts (§2.4).
        deadline_ms: Its `RUN_STARTED` timestamp plus its `maxSeconds`; the
            deadline has passed once the clock is past it (§5.3 rule 11).
        lease_expires_ms: When its lease expires (§5.3 rule 11). The log does
            not record leases, so a state rebuilt from the log has 0 here.
        steered: The turns its handler took into it, in the order taken.
            They end with it and take its status (§5.3).
    """

    turn_id: str
    source: Source
    started_ms: int
    deadline_ms: int
    lease_expires_ms: int = 0
    steered: tuple[str, ...] = ()


@dataclass(frozen=True)
class QueueEntry:
    """A turn waiting behind the open run.

    Attributes:
        turn_id: The waiting turn.
        source: What started it. A server run waits without a record
            (§5.1 rule 8), so a state rebuilt from the log has none.
        sent: Whether a send now named it, directly or as a turn ahead of
            the one named (§7.5). Sent turns start together, ahead of held
            server runs.
    """

    turn_id: str
    source: Source
    sent: bool = False


@dataclass(frozen=True)
class ConversationState:
    """The state of one conversation between two appends.

    Attributes:
        last_ts: The timestamp of the last append, or the conversation's
            `createdAt` while the log is empty (§2.4).
        last_seq: The `seq` of the last record, 0 while the log is empty.
        archived: Whether the conversation is archived.
        run: The open run, if any.
        message: The id of the open assistant message, if any.
        tools: The ids of the open tool calls, in the order they started.
        open_cards: The id of the open card, by kind.
        queue: The waiting turns, oldest first.
    """

    last_ts: int
    last_seq: int = 0
    archived: bool = False
    run: OpenRun | None = None
    message: str | None = None
    tools: tuple[str, ...] = ()
    open_cards: Mapping[str, str] = field(default_factory=dict[str, str])
    queue: tuple[QueueEntry, ...] = ()


@dataclass(frozen=True)
class TurnRow:
    """One accepted turn.

    Attributes:
        turn_id: The turn's id.
        info: What started it, as its `RUN_STARTED` carries it.
        status: Its status, the one the log gives it (§5.3).
        caller_id: Who sent it; None for a server run.
        meaning_hash: The hash of its meaning fields (§7.4); None for a
            server run.
        text: The typed text of a text turn.
        args: The arguments of an intent, a card answer or a server run.
        page_context: The page context for its handler, kept until the turn
            ends or is dequeued (§7.4).
        job: The name of a server run's job.
        key: A server run's merge key. A later request for the same job and
            key joins the run while it is held (§5.1 rule 8). `None` means
            the run never merges.
    """

    turn_id: str
    info: RunInfo
    status: TurnStatus
    caller_id: str | None = None
    meaning_hash: str | None = None
    text: str | None = None
    args: JsonObject | None = None
    page_context: JsonObject | None = None
    job: str | None = None
    key: str | None = None


@dataclass(frozen=True)
class CardRow:
    """One card.

    Attributes:
        card_id: The card's id.
        kind: Its kind, which never changes (§5.6 rule 21).
        state: Its state after its last snapshot.
        opened: The content of its first snapshot. Later snapshots repeat
            its actions and data.
    """

    card_id: str
    kind: str
    state: Literal["open", "answered", "expired"]
    opened: OpenCard


_STATE: Final = TypeAdapter(ConversationState)


def dump_state(state: ConversationState) -> bytes:
    """Serialize a conversation's state for its store.

    Args:
        state: The state to store.

    Returns:
        The state as JSON.
    """
    return _STATE.dump_json(state)


def load_state(raw: bytes) -> ConversationState:
    """Read a conversation's state back from its store.

    Args:
        raw: The bytes `dump_state` wrote.

    Returns:
        The state.

    Raises:
        pydantic.ValidationError: If the bytes are not a stored state.
    """
    return _STATE.validate_json(raw)
