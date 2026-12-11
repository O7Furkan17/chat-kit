"""Request and response bodies of the HTTP routes."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator
from typing_extensions import TypeAliasType

from tack_kit.contract.events import EventRecord
from tack_kit.contract.wire import (
    MAX_SAFE_INTEGER,
    ActionId,
    ClientTurnId,
    Code,
    Id,
    JsonObject,
    Ms,
    Name,
    Opt,
    Scope,
    TurnSeconds,
    TurnText,
    Version,
    WholeNumber,
    WireModel,
)

Seq = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER), WholeNumber]
"""A log position; 0 means the log is empty."""

RecordSeq = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
"""The `seq` of a record, which starts at 1."""

Limit = Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
"""A positive limit value published by the server."""

TurnStatus = TypeAliasType(
    "TurnStatus",
    Annotated[
        Literal["queued", "running", "succeeded", "cancelled", "failed"],
        Field(description="A turn's status, derived from the event log."),
    ],
)
"""A turn's status, derived from the event log."""


class EmptyBody(WireModel):
    """The body of routes that take no input: exactly `{}`."""


class CreateConversation(WireModel):
    """Request body to create, or get or create, a conversation.

    Attributes:
        scope: The chat surface the conversation belongs to.
        context: App data handed to handlers; used only on creation.
    """

    scope: Scope
    context: Opt[JsonObject] = None


class Conversation(WireModel):
    """A conversation.

    Attributes:
        id: The conversation id.
        scope: The chat surface the conversation belongs to.
        title: A title set by the server or the app.
        context: App data fixed at creation.
        archived: Whether the conversation is archived and read-only.
        last_seq: The `seq` of the last record, 0 for an empty log.
        open_run_seq: The `seq` of the open run's `RUN_STARTED`. Absent when
            no run is open.
        created_at: When the conversation was created.
        last_active_at: The timestamp of the acceptance append of the user's
            most recently accepted turn, or `created_at`.
    """

    id: Id
    scope: Scope
    title: Opt[Annotated[str, Field(min_length=1, max_length=200)]] = None
    context: Opt[JsonObject] = None
    archived: bool
    last_seq: Seq
    open_run_seq: Opt[RecordSeq] = None
    created_at: Ms
    last_active_at: Ms

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        # The schema cannot compare two fields; both rules follow from how the
        # server derives these values (CONTRACT.md §7.1).
        if self.open_run_seq is not None and self.open_run_seq > self.last_seq:
            raise ValueError("openRunSeq is after lastSeq")
        if self.last_active_at < self.created_at:
            raise ValueError("lastActiveAt is before createdAt")
        return self


class ConversationList(WireModel):
    """One page of conversations, most recently active first.

    Attributes:
        conversations: The conversations on this page.
        next_cursor: The cursor of the next page. Absent on the last page.
    """

    conversations: list[Conversation]
    next_cursor: Opt[Annotated[str, Field(min_length=1, max_length=512)]] = None


class SubmitTurn(WireModel):
    """Request body of a typed turn.

    Attributes:
        client_turn_id: The idempotency key, created once per user action.
        text: The typed text; must not be only whitespace.
        max_seconds: The duration the client asks for, in seconds. The
            server refuses it while requests may name none (CONTRACT.md
            §7.3).
        page_context: Page data handed to the turn's handler, never logged.
    """

    client_turn_id: ClientTurnId
    text: TurnText
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class SubmitIntent(WireModel):
    """Request body of an intent turn.

    Attributes:
        client_turn_id: The idempotency key, created once per user action.
        intent: The intent name.
        args: Intent arguments, validated by the intent.
        max_seconds: The duration the client asks for, in seconds. The
            server refuses it while requests may name none (CONTRACT.md
            §7.3).
        page_context: Page data handed to the turn's handler, never logged.
    """

    client_turn_id: ClientTurnId
    intent: Name
    args: Opt[JsonObject] = None
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class AnswerCard(WireModel):
    """Request body of a card answer.

    Attributes:
        client_turn_id: The idempotency key, created once per user action.
        action: The id of the chosen action.
        args: Answer arguments, validated by the card kind.
        max_seconds: The duration the client asks for, in seconds. The
            server refuses it while requests may name none (CONTRACT.md
            §7.3).
        page_context: Page data handed to the turn's handler, never logged.
    """

    client_turn_id: ClientTurnId
    action: ActionId
    args: Opt[JsonObject] = None
    max_seconds: Opt[TurnSeconds] = None
    page_context: Opt[JsonObject] = None


class TurnAccepted(WireModel):
    """Response of the three turn routes.

    Attributes:
        turn_id: The accepted turn.
        status: For a new turn, the status its acceptance append gave it; on
            a replay, its current status.
        created: False when the request replayed a known `clientTurnId`.
    """

    turn_id: Id
    status: TurnStatus
    created: bool


class CancelResult(WireModel):
    """Response of the cancel route.

    Attributes:
        turn_id: The turn.
        status: The turn's status after the cancel request.
    """

    turn_id: Id
    status: TurnStatus


class SendNowResult(WireModel):
    """Response of the send-now route (CONTRACT.md §7.5).

    Attributes:
        turn_id: The turn.
        status: The turn's status after the request.
    """

    turn_id: Id
    status: TurnStatus


class EventsPage(WireModel):
    """One page of the event log.

    Attributes:
        events: Records after the cursor, in `seq` order.
        has_more: Whether the log holds records after the last one returned.
        last_seq: The `seq` of the last record in the log.
        archived: Whether the conversation is archived.
    """

    events: list[EventRecord]
    has_more: bool
    last_seq: Seq
    archived: bool


class Capability(WireModel):
    """An entry the UI offers, for example in a menu, that starts an intent.

    Attributes:
        id: The capability id.
        label: The text shown to the user.
        intent: The intent to post when the user picks the entry.
        args: The arguments to post with the intent, unchanged.
        description: A longer description.
        icon: An icon name the UI maps through its own registry.
    """

    id: Name
    label: Annotated[str, Field(min_length=1, max_length=80)]
    intent: Name
    args: Opt[JsonObject] = None
    description: Opt[Annotated[str, Field(min_length=1, max_length=200)]] = None
    icon: Opt[Annotated[str, Field(min_length=1, max_length=64)]] = None


class CapabilityList(WireModel):
    """Response of the capabilities route, already filtered for the caller.

    Attributes:
        capabilities: The entries, in display order.
    """

    capabilities: list[Capability]


class Limits(WireModel):
    """The limits the server enforces, as published by `GET /health`.

    Attributes:
        body_max_bytes: Largest request body, in bytes.
        text_max_chars: Longest turn text, in code points.
        json_max_bytes: Largest `pageContext`, `context` or `args`, in bytes.
        json_max_depth: Deepest nesting of a request body.
        queued_turns_max: Most queued user turns per conversation.
        active_turns_max_per_caller: Most running plus queued user turns per
            caller, across conversations. Absent while the limit is off, as
            it is by default.
        conversations_create_per_minute: Most conversations a caller may
            create in any 60 seconds. Absent while the limit is off, as it
            is by default.
        streams_max_per_caller: Most open streams per caller. Absent while
            the limit is off, as it is by default.
        events_page_max: Largest `limit` on the events route.
        conversations_page_max: Largest `limit` on the conversation list.
        turn_max_seconds: Longest duration a run may have, in seconds.
        turn_default_seconds: Duration of a run when neither its request nor
            the app names one.
        turn_request_max_seconds: Longest duration a request may name. Absent
            while requests may name none, as by default.
        stream_max_seconds: Longest stream lifetime, in seconds.
    """

    body_max_bytes: Limit
    text_max_chars: Limit
    json_max_bytes: Limit
    json_max_depth: Limit
    queued_turns_max: Limit
    active_turns_max_per_caller: Opt[Limit] = None
    conversations_create_per_minute: Opt[Limit] = None
    streams_max_per_caller: Opt[Limit] = None
    events_page_max: Limit
    conversations_page_max: Limit
    turn_max_seconds: TurnSeconds
    turn_default_seconds: TurnSeconds
    turn_request_max_seconds: Opt[TurnSeconds] = None
    stream_max_seconds: Limit


class ServerInfo(WireModel):
    """The server implementation, sent only when the host opts in.

    Attributes:
        name: The implementation name.
        version: The implementation version.
    """

    name: Annotated[str, Field(min_length=1)]
    version: Annotated[str, Field(min_length=1)]


class Health(WireModel):
    """Response of `GET /health`.

    Attributes:
        status: Always `"ok"`; an unhealthy server answers 503 instead.
        contract: The contract version the server speaks by default.
        contracts: Every contract version the server serves.
        server: The server implementation.
        limits: The limits the server enforces.
    """

    status: Literal["ok"]
    contract: Version
    contracts: Opt[Annotated[list[Version], Field(min_length=1)]] = None
    server: Opt[ServerInfo] = None
    limits: Limits


class ErrorBody(WireModel):
    """The body of every non-2xx response.

    Attributes:
        code: A stable, machine-readable error code.
        message: A message that is safe to show users.
        retryable: Whether retrying may succeed. When absent, the code's
            default applies.
    """

    code: Code
    message: Annotated[str, Field(min_length=1)]
    retryable: Opt[bool] = None
