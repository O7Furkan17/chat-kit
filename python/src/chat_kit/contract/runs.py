"""What started a run: the chat-kit metadata on `RUN_STARTED`."""

from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypeAliasType

from chat_kit.contract.wire import (
    ActionId,
    ClientTurnId,
    Id,
    Name,
    Opt,
    TurnSeconds,
    WireModel,
)


class TextSource(WireModel):
    """A run started by text the user typed.

    Attributes:
        source: The discriminator, always `"text"`.
        client_turn_id: The idempotency key of the request that started the turn.
        max_seconds: The run's duration (CONTRACT.md §4.1).
    """

    source: Literal["text"] = "text"
    client_turn_id: ClientTurnId
    max_seconds: TurnSeconds


class IntentSource(WireModel):
    """A run started by an intent, for example a menu item.

    Attributes:
        source: The discriminator, always `"intent"`.
        client_turn_id: The idempotency key of the request that started the turn.
        intent: The intent name.
        label: The capability label the server resolves at acceptance
            (CONTRACT.md §4.1). Absent when no capability names the intent.
        max_seconds: The run's duration (§4.1).
    """

    source: Literal["intent"] = "intent"
    client_turn_id: ClientTurnId
    intent: Name
    label: Opt[Annotated[str, Field(min_length=1, max_length=80)]] = None
    max_seconds: TurnSeconds


class CardSource(WireModel):
    """A run started by the answer to a card.

    Attributes:
        source: The discriminator, always `"card"`.
        client_turn_id: The idempotency key of the request that started the turn.
        card_id: The answered card.
        action: The id of the chosen action.
        max_seconds: The run's duration (CONTRACT.md §4.1).
    """

    source: Literal["card"] = "card"
    client_turn_id: ClientTurnId
    card_id: Id
    action: ActionId
    max_seconds: TurnSeconds


class ServerSource(WireModel):
    """A run the server started on its own, without a request.

    Attributes:
        source: The discriminator, always `"server"`.
        max_seconds: The run's duration (CONTRACT.md §4.1).
    """

    source: Literal["server"] = "server"
    max_seconds: TurnSeconds


RunInfo = TypeAliasType(
    "RunInfo",
    Annotated[
        TextSource | IntentSource | CardSource | ServerSource,
        Field(
            discriminator="source",
            description="What started a run, tagged by `source`.",
        ),
    ],
)
"""What started a run, tagged by `source`."""
