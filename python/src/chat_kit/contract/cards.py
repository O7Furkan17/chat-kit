"""Card content: the `content` of an `ACTIVITY_SNAPSHOT`."""

# Subclasses narrow the base field that leads the JSON object to a literal
# discriminator. Pyright treats model fields as mutable and so rejects the
# narrowing, but wire models are frozen.
# pyright: reportIncompatibleVariableOverride=false

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator
from pydantic.config import JsonDict
from typing_extensions import TypeAliasType

from chat_kit.contract.wire import ActionId, JsonObject, Opt, WireModel

CardActionRole = TypeAliasType(
    "CardActionRole",
    Annotated[
        Literal["primary", "secondary", "danger", "dismiss"],
        Field(
            description=(
                "What choosing an action means. The UI derives look and order from it."
            )
        ),
    ],
)
"""What choosing an action means. The UI derives look and order from it."""


class CardAction(WireModel):
    """One button on a card.

    Attributes:
        id: The action id, unique within the card.
        label: The button text.
        role: What choosing this action means.
    """

    id: ActionId
    label: Annotated[str, Field(min_length=1, max_length=80)]
    role: CardActionRole


_AT_MOST_ONE_DISMISS: Final[JsonDict] = {
    "contains": {
        "type": "object",
        "properties": {"role": {"const": "dismiss"}},
        "required": ["role"],
    },
    "minContains": 0,
    "maxContains": 1,
}


class _CardBase(WireModel):
    # Declared before the other fields so `state` is the first JSON key; the
    # subclasses narrow it to their literal.
    state: str
    actions: Annotated[
        list[CardAction],
        Field(min_length=1, max_length=8, json_schema_extra=_AT_MOST_ONE_DISMISS),
    ]
    data: JsonObject

    @model_validator(mode="after")
    def _check_actions(self) -> Self:
        # JSON Schema cannot compare items by one property, so only the model
        # checks that ids are unique. The dismiss rule is in the schema too,
        # but validation does not read the schema's extra keywords.
        ids = [action.id for action in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("action ids must be unique within a card")
        if sum(action.role == "dismiss" for action in self.actions) > 1:
            raise ValueError("a card has at most one dismiss action")
        return self


class OpenCard(_CardBase):
    """A card waiting for an answer.

    Attributes:
        state: The discriminator, always `"open"`.
        actions: The choices, 1 to 8.
        data: Kind-specific data, opaque to the contract.
    """

    state: Literal["open"] = "open"


class AnsweredCard(_CardBase):
    """A card the user answered.

    Attributes:
        state: The discriminator, always `"answered"`.
        actions: The choices, unchanged from the open snapshot.
        data: Kind-specific data, unchanged from the open snapshot.
        action: The id of the chosen action; one of `actions`.
        summary: The server's one-line description of the outcome.
    """

    state: Literal["answered"] = "answered"
    action: ActionId
    summary: Opt[Annotated[str, Field(min_length=1, max_length=500)]] = None

    @model_validator(mode="after")
    def _check_chosen_action(self) -> Self:
        if all(choice.id != self.action for choice in self.actions):
            raise ValueError("the chosen action must be one of the card's actions")
        return self


class ExpiredCard(_CardBase):
    """A card replaced by a newer card of the same kind.

    Attributes:
        state: The discriminator, always `"expired"`.
        actions: The choices, unchanged from the open snapshot.
        data: Kind-specific data, unchanged from the open snapshot.
    """

    state: Literal["expired"] = "expired"


CardContent = TypeAliasType(
    "CardContent",
    Annotated[
        OpenCard | AnsweredCard | ExpiredCard,
        Field(
            discriminator="state",
            description="The content of a card snapshot, tagged by `state`.",
        ),
    ],
)
"""The content of a card snapshot, tagged by `state`."""
