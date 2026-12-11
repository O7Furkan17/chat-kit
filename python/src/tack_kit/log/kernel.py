"""Decides what one command writes to a conversation.

`step` is a pure function: it reads the conversation as the store loaded it
under the conversation's lock and returns a `Plan` the store commits whole.
Every decision the contract orders (CONTRACT.md §5.2 to §5.4, §7.4) is taken
here, on the log as it stands, so no two writers can decide differently.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from pydantic import JsonValue, ValidationError

from tack_kit.contract import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    ActivitySnapshot,
    AnsweredCard,
    CardAction,
    CardContent,
    CardSource,
    ChatEvent,
    Custom,
    ExpiredCard,
    IntentSource,
    OpenCard,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunInfo,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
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
    TurnSentNowValue,
    TurnStatus,
)
from tack_kit.contract.wire import MAX_SAFE_INTEGER, JsonObject, WireModel
from tack_kit.errors import RUN_ERRORS
from tack_kit.log import guard
from tack_kit.log.guard import LogViolationError
from tack_kit.log.serialize import compact_size, event_json, record_json
from tack_kit.log.state import CardRow, ConversationState, QueueEntry, TurnRow
from tack_kit.settings import Settings

MAX_RECORD_BYTES: Final = 65_536
"""The most bytes one serialized record may take (§2.7)."""

APP_VALUE_MAX_BYTES: Final = 16_384
"""The most bytes the value of an app CUSTOM event may take (§2.7)."""

# The longest summary an answer may carry (the `summary` limit of
# `AnsweredCard`).
_SUMMARY_MAX_CHARS: Final = 500


@dataclass(frozen=True)
class Accept:
    """A new text turn, intent or card answer (§5.2, §7.4).

    Attributes:
        caller_id: Who sent the request.
        info: What starts the turn, as its `RUN_STARTED` will carry it, with
            the duration the turn runs with: at most `turn_max_seconds`.
        meaning_hash: The hash of the request's meaning fields.
        text: The typed text of a text turn.
        args: The arguments of an intent or a card answer.
        page_context: The page context for the turn's handler.
        refusal: The app's verdict on the intent or the arguments, taken
            before the lock; None when it accepts them.
        summary: The app's one-line summary of a card answer.
        requested_seconds: The duration the request names, or None when it
            names none. The app may shorten it but never lengthen it.
    """

    caller_id: str
    info: TextSource | IntentSource | CardSource
    meaning_hash: str
    text: str | None = None
    args: JsonObject | None = None
    page_context: JsonObject | None = None
    refusal: Literal["intent_unknown", "invalid_args"] | None = None
    summary: str | None = None
    requested_seconds: int | None = None


@dataclass(frozen=True)
class MessageStart:
    """Open an assistant message. Mints its id."""


@dataclass(frozen=True)
class Delta:
    """Append text to the open assistant message.

    Attributes:
        text: The text, already sanitized and small enough for one record.
    """

    text: str


@dataclass(frozen=True)
class MessageEnd:
    """Close the open assistant message."""


@dataclass(frozen=True)
class ToolStart:
    """Start a tool call that has a status label. Mints its id.

    Attributes:
        label: The status label.
        in_message: Whether the call names the open message as its parent.
    """

    label: str
    in_message: bool = False


@dataclass(frozen=True)
class ToolEnd:
    """End a tool call.

    Attributes:
        tool_call_id: The id its `ToolStart` minted.
    """

    tool_call_id: str


@dataclass(frozen=True)
class CardOpen:
    """Open a card, expiring the open card of its kind. Mints its id.

    Attributes:
        kind: The card kind.
        actions: The card's actions.
        data: The card's data, small enough that the card's final snapshot
            fits one record.
    """

    kind: str
    actions: tuple[CardAction, ...]
    data: JsonObject


@dataclass(frozen=True)
class AppEvent:
    """Write an app CUSTOM event.

    Attributes:
        name: The event name.
        value: The event value, already sanitized and at most
            `APP_VALUE_MAX_BYTES` as JSON.
    """

    name: str
    value: JsonValue


EmitOp = MessageStart | Delta | MessageEnd | ToolStart | ToolEnd | CardOpen | AppEvent
"""One thing a handler writes."""


@dataclass(frozen=True)
class Emit:
    """A handler writes output, in one append.

    Attributes:
        turn_id: The handler's turn.
        ops: What it writes, in order.
    """

    turn_id: str
    ops: tuple[EmitOp, ...]


@dataclass(frozen=True)
class Steer:
    """A handler takes queued text turns into its run (§5.2).

    It takes them from the head of the queue, oldest first, and stops at the
    first turn that is not a text turn, so a held server run or a queued
    intent at the head leaves nothing to take. Each turn taken is in the log
    as its `turn_dequeued{steered}` and its text as a user message.

    Attributes:
        turn_id: The handler's turn.
    """

    turn_id: str


@dataclass(frozen=True)
class Finish:
    """A handler completes its turn.

    Attributes:
        turn_id: The handler's turn.
    """

    turn_id: str


@dataclass(frozen=True)
class AppError:
    """An error an app ends its turn with (§9.3).

    Attributes:
        code: The app's code.
        message: A message that is safe to show users.
        retryable: Whether a new turn with the same input may succeed.
    """

    code: str
    message: str
    retryable: bool | None = None


@dataclass(frozen=True)
class Fail:
    """A handler fails its turn.

    Attributes:
        turn_id: The handler's turn.
        error: The app's error, or None when the handler crashed.
    """

    turn_id: str
    error: AppError | None = None


@dataclass(frozen=True)
class Renew:
    """A handler's heartbeat.

    Attributes:
        turn_id: The handler's turn.
    """

    turn_id: str


@dataclass(frozen=True)
class Cancel:
    """A request to cancel a turn (§5.4 rule 12).

    Attributes:
        turn_id: The turn to cancel.
    """

    turn_id: str


@dataclass(frozen=True)
class SendNow:
    """A request that a queued turn go out now (§7.5).

    Attributes:
        turn_id: The turn.
        steers: Whether the open run's handler takes queued text turns. The
            server knows which handlers do (§5.2); the log does not say.
    """

    turn_id: str
    steers: bool = False


@dataclass(frozen=True)
class Archive:
    """A request to archive the conversation (§5.4 rule 13)."""


@dataclass(frozen=True)
class Recover:
    """Write the recovery that is due and nothing else.

    A read and the periodic recovery sweep send it.
    """


@dataclass(frozen=True)
class StartServerRun:
    """The server asks for a run of its own (§5.1 rule 8).

    Attributes:
        job: The name of the job the run's handler does.
        args: The job's arguments.
        max_seconds: The run's duration, at most `turn_max_seconds`. `None`
            means `turn_seconds_default`.
        key: The merge key. While a run of the same job and key is held,
            this request joins it: the held run keeps its place and takes
            these arguments and this duration, and the answer is that run's
            `Accepted` with `created=False`. `None` never merges.
    """

    job: str
    args: JsonObject | None = None
    max_seconds: int | None = None
    key: str | None = None


@dataclass(frozen=True)
class WithdrawServerRun:
    """The server withdraws a held run of its own (§5.1 rule 8).

    The held run of this job and key leaves the queue and never starts,
    nothing of its own is written, and the answer is `Cancelled`. When none
    is held, the answer is `Done`: a run that has started is not held.

    Attributes:
        job: The job of the held run.
        key: The merge key of the held run.
    """

    job: str
    key: str


Command = (
    Accept
    | Emit
    | Steer
    | Finish
    | Fail
    | Renew
    | Cancel
    | SendNow
    | Archive
    | Recover
    | StartServerRun
    | WithdrawServerRun
)
"""Everything that can happen to a conversation."""


@dataclass(frozen=True)
class Accepted:
    """A turn was accepted, now or by an earlier request.

    A user turn is in the log. A server run that waits has no record yet
    (§5.1 rule 8).

    Attributes:
        turn_id: The turn.
        status: The status its acceptance gave it, or its current status for
            a replay or a merged server run.
        created: False for a replay, and for a server run request merged
            into a held run of the same job and key.
    """

    turn_id: str
    status: TurnStatus
    created: bool = True


@dataclass(frozen=True)
class Refused:
    """The command wrote nothing of its own.

    Attributes:
        code: A code of §9.2, or `server_runs_full` for a server run beyond
            `server_runs_max`.
    """

    code: str


@dataclass(frozen=True)
class Fenced:
    """The handler's turn is no longer the open run; the handler must stop."""


@dataclass(frozen=True)
class Emitted:
    """A handler's output is in the log.

    Attributes:
        ids: The ids the operations minted, in their order.
    """

    ids: tuple[str, ...]


@dataclass(frozen=True)
class Cancelled:
    """The answer to a cancel or a withdrawal.

    Attributes:
        status: The turn's status after the cancel.
    """

    status: TurnStatus


@dataclass(frozen=True)
class SteeredTurn:
    """One turn a handler took into its run.

    Attributes:
        turn_id: The turn.
        text: Its typed text.
        page_context: Its page context. The handler gets it once: the turn's
            row no longer holds it (§2.9 rule 10).
    """

    turn_id: str
    text: str
    page_context: JsonObject | None


@dataclass(frozen=True)
class Steered:
    """The turns a handler took into its run.

    Attributes:
        turns: The turns taken, in queue order; empty when none could be.
    """

    turns: tuple[SteeredTurn, ...]


@dataclass(frozen=True)
class SentNow:
    """The answer to a send now.

    Attributes:
        status: The turn's status after the request.
    """

    status: TurnStatus


@dataclass(frozen=True)
class Done:
    """The command took effect and has nothing to report."""


Outcome = Accepted | Refused | Fenced | Emitted | Steered | Cancelled | SentNow | Done
"""What a command came to."""


@dataclass(frozen=True)
class View:
    """A conversation as the store loads it for one command.

    Attributes:
        conversation_id: The conversation's id.
        state: Its state.
        turns: The open run's turn, the turns steered into it, every
            waiting turn and the turn the command names, by id.
        cards: Every open card and the card the command names, by id.
        replayed: The turn that has the command's `clientTurnId`, if any.
        active_turns: The caller's running and queued user turns in every
            conversation.
    """

    conversation_id: str
    state: ConversationState
    turns: Mapping[str, TurnRow]
    cards: Mapping[str, CardRow]
    replayed: TurnRow | None = None
    active_turns: int = 0


@dataclass(frozen=True)
class StoredRecord:
    """A record ready for the log.

    Attributes:
        seq: Its position in the log.
        data: Its event, serialized once.
    """

    seq: int
    data: bytes


@dataclass(frozen=True)
class Plan:
    """What the store commits for one command, all or nothing.

    Attributes:
        append: The records to append, as one append; may be empty.
        state: The conversation's new state.
        turns: The turns to insert or replace.
        forget: The turns to delete: server runs that never started. The log
            has no record of them, so no request may find them (§5.4 rule
            12).
        cards: The cards to insert or replace.
        last_active_at: The conversation's new `lastActiveAt`, when a turn
            was accepted (§2.4).
        dispatch: The turn whose handler to start.
        joined: The turns sent now that joined the dispatched turn's run in
            the append that started it (§7.5). Its handler gets them when it
            starts; their rows no longer hold the page context.
        stop: The turn whose handler to stop.
        urge: The turn whose handler to ask to take the queued text turns
            as soon as it can (§7.5).
        result: What the command came to.
    """

    append: tuple[StoredRecord, ...]
    state: ConversationState
    turns: tuple[TurnRow, ...]
    forget: tuple[str, ...]
    cards: tuple[CardRow, ...]
    last_active_at: int | None
    dispatch: str | None
    joined: tuple[SteeredTurn, ...]
    stop: str | None
    urge: str | None
    result: Outcome


_ENDED: Final = ("succeeded", "cancelled", "failed")


def _fits(event: ChatEvent) -> bool:
    # Whether the event's record keeps to §2.7 at whatever seq it is written.
    record = record_json(MAX_SAFE_INTEGER, event_json(event))
    return len(record) <= MAX_RECORD_BYTES


def _longest_answer(card: OpenCard) -> AnsweredCard:
    # The longest final snapshot a card can get. An expired one is shorter.
    # A control character with no short escape, such as U+0001, takes the
    # most bytes in compact JSON: six (§2.5).
    return AnsweredCard(
        actions=card.actions,
        data=card.data,
        action=max((action.id for action in card.actions), key=len),
        summary=chr(1) * _SUMMARY_MAX_CHARS,
    )


class _Step:
    """One command in progress: the events so far and the rows they change."""

    def __init__(
        self, view: View, now_ms: int, ids: Callable[[], str], settings: Settings
    ) -> None:
        self._view = view
        self._now = now_ms
        self._ids = ids
        self._settings = settings
        # One clock reading stamps the whole append (§2.4).
        self._ts = max(view.state.last_ts, now_ms)
        self._state = view.state
        # The state the guard reads this step's append against.
        self._before = view.state
        self._events: list[ChatEvent] = []
        self._turns: dict[str, TurnRow] = {}
        self._forget: list[str] = []
        self._cards: Mapping[str, CardRow] = {}
        self._leases: dict[str, int] = {}
        self._last_active: int | None = None
        self._dispatch: str | None = None
        self._joined: list[SteeredTurn] = []
        self._stop: str | None = None
        self._urge: str | None = None

    def plan(self, result: Outcome) -> Plan:
        first = self._view.state.last_seq + 1
        records: list[StoredRecord] = []
        for seq, event in enumerate(self._events, start=first):
            data = event_json(event)
            if len(record_json(seq, data)) > MAX_RECORD_BYTES:
                raise LogViolationError("record_size")
            records.append(StoredRecord(seq, data))
        return Plan(
            append=tuple(records),
            state=self._state,
            turns=tuple(self._turns.values()),
            forget=tuple(self._forget),
            cards=tuple(self._cards.values()),
            last_active_at=self._last_active,
            dispatch=self._dispatch,
            joined=tuple(self._joined),
            stop=self._stop,
            urge=self._urge,
            result=result,
        )

    # Writing -----------------------------------------------------------------

    def _write(
        self, events: Sequence[ChatEvent], writer: Literal["library", "app"] = "library"
    ) -> None:
        # Everything a command writes is one append, so the guard reads it
        # whole each time more is added.
        if not events:
            return
        self._events += events
        applied = guard.apply(
            self._before, self._view.cards, self._events, writer=writer
        )
        self._cards = applied.cards
        self._state = applied.state
        run = self._state.run
        if run is not None and run.turn_id in self._leases:
            self._lease(self._leases[run.turn_id])

    def _lease(self, expires_ms: int) -> None:
        run = self._state.run
        assert run is not None
        self._leases[run.turn_id] = expires_ms
        self._state = replace(
            self._state, run=replace(run, lease_expires_ms=expires_ms)
        )

    def _take_lease(self) -> None:
        # Rule 11 sets the expiry the same way for taking the lease, a
        # heartbeat and a handler's append: this clock reading plus the TTL.
        self._lease(self._now + self._settings.lease_ttl_ms)

    def _turn(self, turn_id: str) -> TurnRow:
        return self._turns.get(turn_id) or self._view.turns[turn_id]

    def _end_turn(self, turn_id: str, status: TurnStatus) -> None:
        # The page context is deleted when its turn ends or is dequeued (§7.4).
        self._turns[turn_id] = replace(
            self._turn(turn_id), status=status, page_context=None
        )

    def _custom(self, name: str, value: WireModel) -> Custom:
        return Custom(
            timestamp=self._ts, name=name, value=value.model_dump(mode="json")
        )

    def _snapshot(self, card: CardRow, content: CardContent) -> ActivitySnapshot:
        return ActivitySnapshot(
            timestamp=self._ts,
            message_id=card.card_id,
            activity_type=card.kind,
            content=content,
        )

    def _run_finished(
        self, turn_id: str, outcome: Literal["success", "cancelled"]
    ) -> RunFinished:
        return RunFinished(
            timestamp=self._ts,
            thread_id=self._view.conversation_id,
            run_id=turn_id,
            outcome=RunOutcome(type=outcome),
        )

    def _library_error(self, code: str) -> RunError:
        return RunError(
            timestamp=self._ts,
            code=code,
            message=RUN_ERRORS[code],
            metadata=RunErrorMeta(tack_kit=RunErrorInfo(retryable=True)),
        )

    def _run_started(self, row: TurnRow) -> RunStarted:
        return RunStarted(
            timestamp=self._ts,
            thread_id=self._view.conversation_id,
            run_id=row.turn_id,
            metadata=RunStartedMeta(tack_kit=row.info),
        )

    def _begin(self, row: TurnRow) -> list[ChatEvent]:
        # The events that start a turn's run: RUN_STARTED and, for a text
        # turn, the user message (§5.2). Whoever writes them dispatches the
        # handler (rule 11).
        self._turns[row.turn_id] = replace(row, status="running")
        self._dispatch = row.turn_id
        events: list[ChatEvent] = [self._run_started(row)]
        if row.text is not None:
            message_id = self._ids()
            events += [
                TextMessageStart(
                    timestamp=self._ts, message_id=message_id, role="user"
                ),
                TextMessageContent(
                    timestamp=self._ts, message_id=message_id, delta=row.text
                ),
                TextMessageEnd(timestamp=self._ts, message_id=message_id),
            ]
        return events

    def _take(self, row: TurnRow) -> tuple[list[ChatEvent], SteeredTurn]:
        # A queued text turn joins the open run: its notice, then its text as
        # a user message (§5.2).
        assert row.text is not None
        message_id = self._ids()
        notice = TurnDequeuedValue(
            turn_id=row.turn_id, reason="steered", message_id=message_id
        )
        # The handler gets the page context once; it is deleted with the
        # turn's turn_dequeued (§2.9 rule 10).
        self._turns[row.turn_id] = replace(row, status="running", page_context=None)
        events: list[ChatEvent] = [
            self._custom(TURN_DEQUEUED, notice),
            TextMessageStart(timestamp=self._ts, message_id=message_id, role="user"),
            TextMessageContent(
                timestamp=self._ts, message_id=message_id, delta=row.text
            ),
            TextMessageEnd(timestamp=self._ts, message_id=message_id),
        ]
        return events, SteeredTurn(row.turn_id, row.text, row.page_context)

    def _end_run(
        self,
        end: Sequence[ChatEvent],
        status: TurnStatus,
        *,
        first: Sequence[ChatEvent] = (),
        stop: bool = True,
        advance: bool = True,
    ) -> None:
        # Rule 17: the open tool calls close in the order they started, then
        # the message; rule 6: the next waiting turn starts in this append.
        run = self._state.run
        assert run is not None
        events: list[ChatEvent] = [*first]
        for tool_call_id in self._state.tools:
            events += [
                ToolCallEnd(timestamp=self._ts, tool_call_id=tool_call_id),
                ToolCallResult(
                    timestamp=self._ts,
                    message_id=self._ids(),
                    tool_call_id=tool_call_id,
                    content="",
                ),
            ]
        if self._state.message is not None:
            events.append(
                TextMessageEnd(timestamp=self._ts, message_id=self._state.message)
            )
        events += end
        # A steered turn has the status of the run it joined (§5.3).
        for turn_id in (run.turn_id, *run.steered):
            self._end_turn(turn_id, status)
        if stop:
            self._stop = run.turn_id
        started = advance and bool(self._state.queue)
        if started:
            # Turns sent now start together, ahead of held server runs: the
            # first starts and the others join its run (§7.5).
            sent = [entry for entry in self._state.queue if entry.sent]
            starts = sent[0] if sent else self._state.queue[0]
            events += self._begin(self._turn(starts.turn_id))
            self._joined = []
            for entry in sent[1:]:
                joining, joined = self._take(self._turn(entry.turn_id))
                events += joining
                self._joined.append(joined)
        self._write(events)
        if started:
            self._take_lease()

    def _within_longest(self, max_seconds: int) -> None:
        # §2.7: no run is given more than turnMaxSeconds when its duration is
        # fixed. The route refuses a request that names more, so a longer one
        # is the app's mistake. A queued run is not checked again when it
        # starts: it keeps the duration it was accepted with.
        if max_seconds > self._settings.turn_max_seconds:
            raise ValueError(
                f"a run of {max_seconds} s is longer than turn_max_seconds "
                f"({self._settings.turn_max_seconds} s)"
            )

    def _recover(self) -> None:
        # Rule 11: the code names the first cause.
        run = self._state.run
        if run is None:
            return
        deadline = run.deadline_ms
        if self._now < run.lease_expires_ms and self._now <= deadline:
            return
        code = "turn_timeout" if deadline < run.lease_expires_ms else "turn_lost"
        self._end_run([self._library_error(code)], "failed")

    def _fenced(self, turn_id: str) -> bool:
        # Rule 7: recovery has ended a run whose lease or deadline is over,
        # so a run that is still open has a live lease and time left.
        self._recover()
        return self._state.run is None or self._state.run.turn_id != turn_id

    # Commands ----------------------------------------------------------------

    def accept(self, cmd: Accept) -> Outcome:
        self._within_longest(cmd.info.max_seconds)
        requested = cmd.requested_seconds
        if requested is not None and cmd.info.max_seconds > requested:
            # §2.7: the app may shorten a named duration, never lengthen it.
            raise ValueError(
                f"a run of {cmd.info.max_seconds} s is longer than the request "
                f"names ({requested} s)"
            )
        self._recover()
        info = cmd.info
        known = self._view.replayed
        if known is not None:
            if (known.info.source, known.meaning_hash) != (
                info.source,
                cmd.meaning_hash,
            ):
                return Refused("idempotency_conflict")
            status = self._turns.get(known.turn_id, known).status
            return Accepted(known.turn_id, status, created=False)
        if self._state.archived:
            return Refused("conversation_archived")
        answer: list[ChatEvent] = []
        if isinstance(info, CardSource):
            card = self._view.cards.get(info.card_id)
            if card is None:
                return Refused("card_not_found")
            if card.state != "open":
                return Refused(f"card_{card.state}")
            if all(action.id != info.action for action in card.opened.actions):
                return Refused("card_action_unknown")
            answered = AnsweredCard(
                actions=card.opened.actions,
                data=card.opened.data,
                action=info.action,
                summary=cmd.summary,
            )
            answer = [self._snapshot(card, answered)]
        if cmd.refusal is not None:
            return Refused(cmd.refusal)
        waiting = sum(entry.source != "server" for entry in self._state.queue)
        # No one waits in an idle conversation (rule 6), so this never
        # refuses a turn that would start at once.
        if waiting >= self._settings.queued_turns_max:
            return Refused("turn_queue_full")
        limit = self._settings.active_turns_max_per_caller
        if limit is not None and self._active_turns(cmd.caller_id) >= limit:
            return Refused("rate_limited")
        row = TurnRow(
            turn_id=self._ids(),
            info=info,
            status="queued",
            caller_id=cmd.caller_id,
            meaning_hash=cmd.meaning_hash,
            text=cmd.text,
            args=cmd.args,
            page_context=cmd.page_context,
        )
        if self._state.run is None:
            self._write([*self._begin(row), *answer])
            self._take_lease()
        else:
            self._turns[row.turn_id] = row
            queued = TurnQueuedValue(turn_id=row.turn_id, info=info, text=cmd.text)
            self._write([self._custom(TURN_QUEUED, queued), *answer])
        self._last_active = self._ts
        return Accepted(row.turn_id, self._turns[row.turn_id].status)

    def _active_turns(self, caller_id: str) -> int:
        # The store counted before this command; recovery may have ended one.
        ended = sum(
            row.caller_id == caller_id and row.status in _ENDED
            for row in self._turns.values()
        )
        return self._view.active_turns - ended

    def emit(self, cmd: Emit) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        events: list[ChatEvent] = []
        minted: list[str] = []
        message = self._state.message
        open_cards = dict(self._state.open_cards)
        cards = dict(self._view.cards)

        def mint() -> str:
            minted.append(self._ids())
            return minted[-1]

        def open_message() -> str:
            if message is None:
                raise LogViolationError("message_not_open")
            return message

        for op in cmd.ops:
            match op:
                case MessageStart():
                    message = mint()
                    events.append(
                        TextMessageStart(
                            timestamp=self._ts, message_id=message, role="assistant"
                        )
                    )
                case Delta():
                    events.append(
                        TextMessageContent(
                            timestamp=self._ts,
                            message_id=open_message(),
                            delta=op.text,
                        )
                    )
                case MessageEnd():
                    events.append(
                        TextMessageEnd(timestamp=self._ts, message_id=open_message())
                    )
                case ToolStart():
                    events.append(
                        ToolCallStart(
                            timestamp=self._ts,
                            tool_call_id=mint(),
                            tool_call_name=op.label,
                            parent_message_id=(
                                open_message() if op.in_message else None
                            ),
                        )
                    )
                case ToolEnd():
                    events += [
                        ToolCallEnd(timestamp=self._ts, tool_call_id=op.tool_call_id),
                        ToolCallResult(
                            timestamp=self._ts,
                            message_id=self._ids(),
                            tool_call_id=op.tool_call_id,
                            content="",
                        ),
                    ]
                case CardOpen():
                    # Rule 20: the open card of the kind expires first.
                    old = cards.get(open_cards.get(op.kind, ""))
                    if old is not None:
                        expired = ExpiredCard(
                            actions=old.opened.actions, data=old.opened.data
                        )
                        events.append(self._snapshot(old, expired))
                    content = OpenCard(actions=list(op.actions), data=op.data)
                    card = CardRow(mint(), op.kind, "open", content)
                    # An open card must stay answerable and expirable (rules
                    # 20 and 21), and its final snapshot repeats the open one
                    # and adds to it.
                    if not _fits(self._snapshot(card, _longest_answer(content))):
                        raise LogViolationError("card_size")
                    cards[card.card_id] = card
                    open_cards[op.kind] = card.card_id
                    events.append(self._snapshot(card, content))
                case AppEvent():
                    # Built first, so a value the model refuses raises the
                    # model's error.
                    event = Custom(timestamp=self._ts, name=op.name, value=op.value)
                    if compact_size(event.value) > APP_VALUE_MAX_BYTES:
                        raise LogViolationError("custom_size")
                    events.append(event)
        self._write(events, "app")
        self._take_lease()
        return Emitted(tuple(minted))

    def steer(self, cmd: Steer) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        # Rule 14: the turns' messages cannot open inside the handler's own,
        # so the handler closes it first, whether or not a turn waits.
        if self._state.message is not None:
            raise LogViolationError("steered")
        events: list[ChatEvent] = []
        taken: list[SteeredTurn] = []
        for entry in self._state.queue:
            if entry.source != "text":
                break
            joining, joined = self._take(self._turn(entry.turn_id))
            events += joining
            taken.append(joined)
        self._write(events)
        self._take_lease()
        return Steered(tuple(taken))

    def finish(self, cmd: Finish) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._end_run(
            [self._run_finished(cmd.turn_id, "success")], "succeeded", stop=False
        )
        return Done()

    def fail(self, cmd: Fail) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._end_run([self._failure(cmd.error)], "failed", stop=False)
        return Done()

    def _failure(self, error: AppError | None) -> RunError:
        # §9.3: an app never ends a run with one of the library's codes, and
        # a code or message the contract does not allow, or a message too
        # long for one record (§2.7), is not written.
        if error is not None and error.code not in RUN_ERRORS:
            meta = (
                None
                if error.retryable is None
                else RunErrorMeta(tack_kit=RunErrorInfo(retryable=error.retryable))
            )
            try:
                failure = RunError(
                    timestamp=self._ts,
                    code=error.code,
                    message=error.message,
                    metadata=meta,
                )
            except ValidationError:
                failure = None
            if failure is not None and _fits(failure):
                return failure
        return self._library_error("turn_failed")

    def renew(self, cmd: Renew) -> Outcome:
        if self._fenced(cmd.turn_id):
            return Fenced()
        self._take_lease()
        return Done()

    def cancel(self, cmd: Cancel) -> Outcome:
        # Rule 12: the cases in order, on the log as it stands; recovery that
        # is still due comes after the cancel's own records (rule 11).
        row = self._view.turns.get(cmd.turn_id)
        # A held server run has no record, so the log knows no such turn.
        if row is None or (row.info.source == "server" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_found")
        if row.status in _ENDED:
            self._recover()
            return Cancelled(row.status)
        source = row.info.source
        if source == "server" or (source == "card" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_cancellable")
        if row.status == "queued":
            dequeued = TurnDequeuedValue(turn_id=row.turn_id, reason="cancelled")
            self._end_turn(row.turn_id, "cancelled")
            self._write([self._custom(TURN_DEQUEUED, dequeued)])
            self._recover()
            return Cancelled("cancelled")
        run = self._state.run
        # A running turn is the open run or a turn steered into it.
        assert run is not None
        assert row.turn_id in (run.turn_id, *run.steered)
        # A steered turn is cancelled by cancelling the run it joined.
        if row.turn_id in run.steered and run.source == "server":
            self._recover()
            return Refused("turn_not_cancellable")
        self._end_run([self._run_finished(run.turn_id, "cancelled")], "cancelled")
        return Cancelled("cancelled")

    def send_now(self, cmd: SendNow) -> Outcome:
        # §7.5: decided on the log as it stands, like a cancel; recovery that
        # is still due comes after it (rule 11).
        row = self._view.turns.get(cmd.turn_id)
        # A held server run has no record, so the log knows no such turn.
        if row is None or (row.info.source == "server" and row.status == "queued"):
            self._recover()
            return Refused("turn_not_found")
        if row.status != "queued":
            # The answer is the status after the request, so after recovery.
            self._recover()
            return SentNow(self._turn(row.turn_id).status)
        queue = self._state.queue
        at = next(n for n, e in enumerate(queue) if e.turn_id == row.turn_id)
        users = [e for e in queue[: at + 1] if e.source != "server"]
        if any(e.source != "text" for e in users):
            # Only the text turns at the head of the queue go out together;
            # held server runs have no record and wait behind them.
            self._recover()
            return Refused("turn_not_sendable")
        run = self._state.run
        assert run is not None
        # A handler takes text turns from the head and stops at a held server
        # run (§5.2), so it can take the sent turns only when none sits
        # among them; otherwise they would not go out together.
        steers = cmd.steers and all(e.source == "text" for e in queue[: at + 1])
        if not queue[at].sent:
            notice = TurnSentNowValue(turn_id=row.turn_id)
            self._write([self._custom(TURN_SENT_NOW, notice)])
            if not steers and run.source != "server":
                self._end_run(
                    [self._run_finished(run.turn_id, "cancelled")], "cancelled"
                )
        # A turn already sent writes nothing again, so a repeated request
        # never cancels a run.
        if steers:
            self._urge = run.turn_id
        self._recover()
        if self._state.run is None or self._state.run.turn_id != self._urge:
            # Recovery ended the run whose handler was to be asked.
            self._urge = None
        return SentNow(self._turn(row.turn_id).status)

    def archive(self) -> Outcome:
        # Rule 13. A second archive writes nothing.
        if self._state.archived:
            return Done()
        notice = Custom(timestamp=self._ts, name=CONVERSATION_ARCHIVED, value={})
        run = self._state.run
        if run is None:
            # The archive's own run starts and ends in this append, so it has
            # no handler and takes no lease (rule 11).
            # Its duration is written like any run's (§4.1).
            info = ServerSource(max_seconds=self._settings.turn_seconds_default)
            row = TurnRow(self._ids(), info, "succeeded")
            self._turns[row.turn_id] = row
            finished = self._run_finished(row.turn_id, "success")
            self._write([self._run_started(row), notice, finished])
            return Done()
        dequeues: list[ChatEvent] = []
        for entry in self._state.queue:
            if entry.source == "server":
                # A held run has no record, so nothing may name it (rule 8).
                self._forget.append(entry.turn_id)
                continue
            self._end_turn(entry.turn_id, "cancelled")
            dequeued = TurnDequeuedValue(turn_id=entry.turn_id, reason="archived")
            dequeues.append(self._custom(TURN_DEQUEUED, dequeued))
        self._end_run(
            [notice, self._run_finished(run.turn_id, "cancelled")],
            "cancelled",
            first=dequeues,
            advance=False,
        )
        return Done()

    def recover(self) -> Outcome:
        self._recover()
        return Done()

    def _held_server_run(self, job: str, key: str | None) -> TurnRow | None:
        # Only the queue is searched, so a run that has started is never
        # merged into (§5.1 rule 8). No key means no merge.
        if key is None:
            return None
        for entry in self._state.queue:
            if entry.source != "server":
                continue
            row = self._turn(entry.turn_id)
            if (row.job, row.key) == (job, key):
                return row
        return None

    def start_server_run(self, cmd: StartServerRun) -> Outcome:
        max_seconds = cmd.max_seconds
        if max_seconds is None:
            max_seconds = self._settings.turn_seconds_default
        self._within_longest(max_seconds)
        self._recover()
        if self._state.archived:
            return Refused("conversation_archived")
        info: RunInfo = ServerSource(max_seconds=max_seconds)
        joined = self._held_server_run(cmd.job, cmd.key)
        if joined is not None:
            # A held run has no record in the log (rule 8), so merging
            # changes only its row and appends nothing.
            self._turns[joined.turn_id] = replace(joined, info=info, args=cmd.args)
            return Accepted(joined.turn_id, "queued", created=False)
        held = sum(entry.source == "server" for entry in self._state.queue)
        if held >= self._settings.server_runs_max:
            return Refused("server_runs_full")
        row = TurnRow(
            self._ids(), info, "queued", args=cmd.args, job=cmd.job, key=cmd.key
        )
        if self._state.run is None:
            self._write(self._begin(row))
            self._take_lease()
        else:
            # A held run waits without a record (rule 8).
            self._turns[row.turn_id] = row
            entry = QueueEntry(row.turn_id, "server")
            self._state = replace(self._state, queue=(*self._state.queue, entry))
        return Accepted(row.turn_id, self._turns[row.turn_id].status)

    def withdraw_server_run(self, cmd: WithdrawServerRun) -> Outcome:
        # Like a cancel of a queued turn, a withdrawal is decided on the log as
        # it stands, so the withdrawn run never starts; recovery that is still
        # due comes after it (§5.3 rule 11).
        held = self._held_server_run(cmd.job, cmd.key)
        if held is not None:
            # A held run has no record (§5.1 rule 8), so withdrawing it
            # appends nothing.
            queue = tuple(e for e in self._state.queue if e.turn_id != held.turn_id)
            self._state = replace(self._state, queue=queue)
            # Nothing is written before this point, and the recovery written
            # after it starts the next run that is still held.
            self._before = self._state
            self._forget.append(held.turn_id)
        self._recover()
        return Done() if held is None else Cancelled("cancelled")


def step(
    view: View,
    now_ms: int,
    cmd: Command,
    ids: Callable[[], str],
    settings: Settings,
) -> Plan:
    """Decide what a command writes.

    Except for a cancel of a waiting or running turn, a send now, an archive
    and a withdrawal, a command first writes the recovery that is due (§5.3
    rule 11) and is then decided on the log after it. Everything a command
    writes is one append.

    Args:
        view: The conversation as the store loaded it under its lock.
        now_ms: The clock reading of this transaction.
        cmd: The command.
        ids: Mints the ids the command needs.
        settings: The server's settings.

    Returns:
        What to commit and what the command came to. A refused or fenced
        command may still carry recovery's records.

    Raises:
        LogViolationError: If the command would write what the contract
            forbids: an app event that breaks §5.6 rule 23, a record over
            65 536 bytes, a card too large to get its final snapshot, an app
            CUSTOM value over 16 384 bytes, or a bug in the server.
        ValueError: If an `Accept` or a `StartServerRun` gives its run a
            duration longer than `turn_max_seconds`, or an `Accept` gives it
            a duration longer than the one its request names.
        pydantic.ValidationError: If an `Emit` operation carries a value the
            wire models refuse, such as a label that is too long.
    """
    work = _Step(view, now_ms, ids, settings)
    match cmd:
        case Accept():
            result = work.accept(cmd)
        case Emit():
            result = work.emit(cmd)
        case Steer():
            result = work.steer(cmd)
        case Finish():
            result = work.finish(cmd)
        case Fail():
            result = work.fail(cmd)
        case Renew():
            result = work.renew(cmd)
        case Cancel():
            result = work.cancel(cmd)
        case SendNow():
            result = work.send_now(cmd)
        case Archive():
            result = work.archive()
        case Recover():
            result = work.recover()
        case StartServerRun():
            result = work.start_server_run(cmd)
        case WithdrawServerRun():
            result = work.withdraw_server_run(cmd)
    return work.plan(result)
