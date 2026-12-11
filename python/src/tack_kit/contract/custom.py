"""Library notices: the `tack-kit.*` CUSTOM names and their typed values."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal, Self

from pydantic import model_validator

from tack_kit.contract.runs import RunInfo
from tack_kit.contract.wire import Id, Opt, TurnText, WireModel

RESERVED_CUSTOM_PREFIX: Final = "tack-kit."
"""The CUSTOM name and card kind prefix reserved for this contract."""

TURN_QUEUED: Final = "tack-kit.turn_queued"
"""A user turn was accepted while another run was open."""

TURN_DEQUEUED: Final = "tack-kit.turn_dequeued"
"""A queued turn was removed before it started."""

TURN_SENT_NOW: Final = "tack-kit.turn_sent_now"
"""A send now named the queued text turns that go out now, together."""

CONVERSATION_ARCHIVED: Final = "tack-kit.conversation_archived"
"""The conversation was archived; only its run's terminal event follows."""


class TurnQueuedValue(WireModel):
    """The value of `tack-kit.turn_queued`.

    Attributes:
        turn_id: The queued turn.
        info: What started the turn, as its `RUN_STARTED` will carry it. Never
            a server source: server-initiated turns are queued without a
            notice.
        text: The full typed text. Present exactly when `info.source` is
            `"text"`.
    """

    turn_id: Id
    info: RunInfo
    text: Opt[TurnText] = None

    @model_validator(mode="after")
    def _check_source(self) -> Self:
        # The schema describes a CUSTOM value as any JSON, so checking a record
        # against it never reaches these rules; only this model enforces them.
        if self.info.source == "server":
            raise ValueError("server-initiated turns are never announced")
        if (self.text is not None) != (self.info.source == "text"):
            raise ValueError("text is present exactly when info.source is 'text'")
        return self


class TurnDequeuedValue(WireModel):
    """The value of `tack-kit.turn_dequeued`.

    Attributes:
        turn_id: The removed turn. It never gets a `RUN_STARTED`.
        reason: Why the turn was removed. `steered` means the open run took
            the turn's text (CONTRACT.md §5.2).
        message_id: The user message that carries a steered turn's text.
            Present exactly when `reason` is `steered`.
    """

    turn_id: Id
    reason: Literal["cancelled", "archived", "steered"]
    message_id: Opt[Id] = None

    @model_validator(mode="after")
    def _check_message(self) -> Self:
        # Like the turn_queued rules, the schema never reaches a CUSTOM value,
        # so only this model enforces this one.
        if (self.message_id is not None) != (self.reason == "steered"):
            raise ValueError("messageId is present exactly when reason is 'steered'")
        return self


class TurnSentNowValue(WireModel):
    """The value of `tack-kit.turn_sent_now`.

    Attributes:
        turn_id: The last of the queued turns sent now: it and every queued
            text turn before it go out together (CONTRACT.md §7.5).
    """

    turn_id: Id


class ConversationArchivedValue(WireModel):
    """The value of `tack-kit.conversation_archived`: always an empty object."""


LIBRARY_CUSTOM_VALUES: Final[Mapping[str, type[WireModel]]] = MappingProxyType(
    {
        TURN_QUEUED: TurnQueuedValue,
        TURN_DEQUEUED: TurnDequeuedValue,
        TURN_SENT_NOW: TurnSentNowValue,
        CONVERSATION_ARCHIVED: ConversationArchivedValue,
    }
)
"""Every `tack-kit.*` CUSTOM name this contract version defines, with its value."""
