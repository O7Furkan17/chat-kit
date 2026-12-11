"""The AG-UI events tack-kit emits, and the record that carries them."""

# Subclasses narrow the base field that leads the JSON object to a literal
# discriminator. Pyright treats model fields as mutable and so rejects the
# narrowing, but wire models are frozen.
# pyright: reportIncompatibleVariableOverride=false

import json
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator
from typing_extensions import TypeAliasType

from tack_kit.contract.cards import CardContent
from tack_kit.contract.custom import LIBRARY_CUSTOM_VALUES, RESERVED_CUSTOM_PREFIX
from tack_kit.contract.runs import RunInfo
from tack_kit.contract.wire import (
    MAX_SAFE_INTEGER,
    CardKind,
    Code,
    Id,
    Ms,
    Opt,
    WholeNumber,
    WireJson,
    WireModel,
)


class BaseEvent(WireModel):
    """Fields every event carries.

    Attributes:
        type: The event type; each event narrows it to one value.
        timestamp: When the server appended the event. Informational only:
            order comes from `seq`.
    """

    # Declared first so `type` is the first JSON key; subclasses narrow it.
    type: str
    timestamp: Ms


class RunStartedMeta(WireModel):
    """The `metadata` of `RUN_STARTED`.

    Attributes:
        tack_kit: What started the run, under the key `"tack-kit"`.
    """

    tack_kit: RunInfo = Field(
        validation_alias="tack-kit", serialization_alias="tack-kit"
    )


class RunErrorInfo(WireModel):
    """The tack-kit part of a `RUN_ERROR`'s metadata.

    Attributes:
        retryable: Whether a new turn with the same input may succeed.
    """

    retryable: bool


class RunErrorMeta(WireModel):
    """The `metadata` of `RUN_ERROR`.

    Attributes:
        tack_kit: The tack-kit error details, under the key `"tack-kit"`.
    """

    tack_kit: RunErrorInfo = Field(
        validation_alias="tack-kit", serialization_alias="tack-kit"
    )


class RunOutcome(WireModel):
    """Why a run ended without failing.

    Attributes:
        type: `"success"`, or `"cancelled"` after a cancel or an archive.
    """

    type: Literal["success", "cancelled"]


class RunStarted(BaseEvent):
    """A turn starts. The first event of every turn.

    Attributes:
        type: Always `"RUN_STARTED"`.
        thread_id: The conversation id.
        run_id: The turn id.
        metadata: What started the turn.
    """

    type: Literal["RUN_STARTED"] = "RUN_STARTED"
    thread_id: Id
    run_id: Id
    metadata: RunStartedMeta


class RunFinished(BaseEvent):
    """A turn ends normally or after a cancel.

    Attributes:
        type: Always `"RUN_FINISHED"`.
        thread_id: The conversation id.
        run_id: The turn id.
        outcome: Why the turn ended.
    """

    type: Literal["RUN_FINISHED"] = "RUN_FINISHED"
    thread_id: Id
    run_id: Id
    outcome: RunOutcome


class RunError(BaseEvent):
    """A turn fails. Closes the open run, which it does not name.

    Attributes:
        type: Always `"RUN_ERROR"`.
        code: A machine-readable error code.
        message: A message that is safe to show users.
        metadata: Whether a retry may succeed.
    """

    type: Literal["RUN_ERROR"] = "RUN_ERROR"
    code: Code
    message: Annotated[str, Field(min_length=1)]
    metadata: Opt[RunErrorMeta] = None


MessageRole = TypeAliasType(
    "MessageRole",
    Annotated[
        Literal["user", "assistant"],
        Field(description="Who a text message is from."),
    ],
)
"""Who a text message is from."""


class TextMessageStart(BaseEvent):
    """User text is recorded, or the assistant starts a reply.

    Attributes:
        type: Always `"TEXT_MESSAGE_START"`.
        message_id: The message id.
        role: Who the message is from.
    """

    type: Literal["TEXT_MESSAGE_START"] = "TEXT_MESSAGE_START"
    message_id: Id
    role: MessageRole


class TextMessageContent(BaseEvent):
    """Text to append to an open message.

    Attributes:
        type: Always `"TEXT_MESSAGE_CONTENT"`.
        message_id: The message id.
        delta: The text to append, at least one character.
    """

    type: Literal["TEXT_MESSAGE_CONTENT"] = "TEXT_MESSAGE_CONTENT"
    message_id: Id
    delta: Annotated[str, Field(min_length=1)]


class TextMessageEnd(BaseEvent):
    """A text message is closed.

    Attributes:
        type: Always `"TEXT_MESSAGE_END"`.
        message_id: The message id.
    """

    type: Literal["TEXT_MESSAGE_END"] = "TEXT_MESSAGE_END"
    message_id: Id


class ToolCallStart(BaseEvent):
    """A tool with a status label starts.

    Attributes:
        type: Always `"TOOL_CALL_START"`.
        tool_call_id: The tool call id.
        tool_call_name: The human status label, never the internal tool name.
        parent_message_id: The assistant message the call belongs to.
    """

    type: Literal["TOOL_CALL_START"] = "TOOL_CALL_START"
    tool_call_id: Id
    tool_call_name: Annotated[str, Field(min_length=1, max_length=120)]
    parent_message_id: Opt[Id] = None


class ToolCallEnd(BaseEvent):
    """A tool call finished, successfully or not.

    Attributes:
        type: Always `"TOOL_CALL_END"`.
        tool_call_id: The tool call id.
    """

    type: Literal["TOOL_CALL_END"] = "TOOL_CALL_END"
    tool_call_id: Id


class ToolCallResult(BaseEvent):
    """Closes a tool call for AG-UI consumers without revealing its result.

    Attributes:
        type: Always `"TOOL_CALL_RESULT"`.
        message_id: A fresh message id for the tool result.
        tool_call_id: The tool call id.
        content: Always the empty string.
    """

    type: Literal["TOOL_CALL_RESULT"] = "TOOL_CALL_RESULT"
    message_id: Id
    tool_call_id: Id
    content: Literal[""]


class ActivitySnapshot(BaseEvent):
    """A card opens, is answered or expires. Every change is a full snapshot.

    Attributes:
        type: Always `"ACTIVITY_SNAPSHOT"`.
        message_id: The card id.
        activity_type: The card kind.
        content: The card's state, actions and data.
    """

    type: Literal["ACTIVITY_SNAPSHOT"] = "ACTIVITY_SNAPSHOT"
    message_id: Id
    activity_type: CardKind
    content: CardContent

    @model_validator(mode="after")
    def _check_kind(self) -> Self:
        # The schema's `not` keyword is not part of validation, so the model
        # checks the reserved prefix itself.
        if self.activity_type.startswith(RESERVED_CUSTOM_PREFIX):
            raise ValueError("the tack-kit. card kind prefix is reserved")
        return self


class Custom(BaseEvent):
    """An app event, or a `tack-kit.*` library notice.

    Attributes:
        type: Always `"CUSTOM"`.
        name: A dotted, prefixed name. The `tack-kit.` prefix is reserved.
        value: Any JSON value. Library notices carry their typed value.
    """

    type: Literal["CUSTOM"] = "CUSTOM"
    name: Annotated[
        str,
        Field(
            max_length=128,
            pattern=r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)+$",
            # Refuses a reserved name this version does not define, so the
            # schema rejects what the validator below rejects. Validation does
            # not read these extra keywords.
            json_schema_extra={
                "not": {
                    "pattern": r"^tack-kit\.",
                    "not": {"enum": [*sorted(LIBRARY_CUSTOM_VALUES)]},
                }
            },
        ),
    ]
    value: WireJson

    @model_validator(mode="after")
    def _check_library_value(self) -> Self:
        # Writers are strict: a reserved name must be one this version defines
        # and its value must match the typed shape readers decode it with.
        if not self.name.startswith(RESERVED_CUSTOM_PREFIX):
            return self
        value_model = LIBRARY_CUSTOM_VALUES.get(self.name)
        if value_model is None:
            raise ValueError("unknown tack-kit CUSTOM name")
        try:
            # Validated as JSON so the value obeys the same rules as on the
            # wire: camelCase keys only and no null for optional fields.
            value_model.model_validate_json(json.dumps(self.value))
        except ValidationError:
            raise ValueError(f"value does not match {self.name}") from None
        return self


ChatEvent = TypeAliasType(
    "ChatEvent",
    Annotated[
        RunStarted
        | RunFinished
        | RunError
        | TextMessageStart
        | TextMessageContent
        | TextMessageEnd
        | ToolCallStart
        | ToolCallEnd
        | ToolCallResult
        | ActivitySnapshot
        | Custom,
        Field(
            discriminator="type",
            description="Every event type tack-kit emits, tagged by `type`.",
        ),
    ],
)
"""Every event type tack-kit emits, tagged by `type`."""


class EventRecord(WireModel):
    """One entry of a conversation's event log.

    Attributes:
        seq: The record's position in the log: starts at 1, no gaps.
        event: The AG-UI event.
    """

    seq: Annotated[int, Field(ge=1, le=MAX_SAFE_INTEGER), WholeNumber]
    event: ChatEvent
