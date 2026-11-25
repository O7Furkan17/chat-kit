"""Base model and shared field types for everything on the wire."""

from typing import Annotated, Any, Final, Self, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    ValidationInfo,
)
from pydantic.alias_generators import to_camel
from pydantic.config import ExtraValues

CONTRACT_VERSION: Final = "0.1.0"
"""The wire contract version this package implements."""

MAX_SAFE_INTEGER: Final = 2**53 - 1
"""The largest integer that survives a round trip through a JavaScript number."""

_T = TypeVar("_T")


def _is_none(value: object) -> bool:
    return value is None


def _reject_json_null(value: object, info: ValidationInfo) -> object:
    # Python callers may pass None to mean "absent", but on the wire an
    # optional field is left out, so a JSON null is a wrong type.
    if value is None and info.mode == "json":
        raise ValueError("an optional field is left out, never null")
    return value


# The `= None` default is written on each field rather than here, because type
# checkers only see defaults that are assigned in the class body.
Opt = Annotated[
    _T | None,
    BeforeValidator(_reject_json_null),
    Field(exclude_if=_is_none),
]
"""An optional wire field: left out when it has no value, never null on the wire.

Declare it with a `None` default: `label: Opt[str] = None`.
"""

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
"""A server-minted opaque id: conversation, turn, message, tool call or card."""

ClientTurnId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,100}$")]
"""The idempotency key a client creates once per user action."""

Ms = Annotated[int, Field(ge=0, le=MAX_SAFE_INTEGER)]
"""Milliseconds since the Unix epoch, UTC."""

_NAME_PATTERN: Final = r"^[a-z][a-z0-9_.-]{0,63}$"

Name = Annotated[str, Field(pattern=_NAME_PATTERN)]
"""An app-defined name: intent or capability id."""

CardKind = Annotated[
    str,
    Field(
        pattern=_NAME_PATTERN,
        json_schema_extra={"not": {"pattern": r"^chat-kit\."}},
    ),
]
"""An app-defined card kind. The `chat-kit.` prefix is reserved.

Validation does not read the schema's extra keywords, so a model that uses this
type also rejects the reserved prefix in a validator.
"""

ActionId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
"""The id of a card action, unique within its card."""

Code = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
"""A machine-readable error code."""

Scope = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
"""The app-chosen string that keeps chat surfaces apart."""

Version = Annotated[
    str,
    Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$"),
]
"""A contract version string, MAJOR.MINOR.PATCH."""

JsonObject = dict[str, JsonValue]
"""An app-owned JSON object, opaque to the contract."""


class WireModel(BaseModel):
    """Base of every wire model, in both directions.

    Models are closed (unknown fields are rejected), strict about JSON types,
    use camelCase on the wire and snake_case in Python, and are immutable.

    JSON input is wire input: `model_validate_json` accepts only the wire
    names, so it rejects a snake_case key exactly as the published schema
    does. Python code builds models with the snake_case names.
    """

    model_config = ConfigDict(
        strict=True,
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="forbid",
        frozen=True,
    )

    @classmethod
    def model_validate_json(
        cls,
        json_data: str | bytes | bytearray,
        *,
        strict: bool | None = None,
        extra: ExtraValues | None = None,
        context: Any | None = None,
        by_alias: bool | None = None,
        by_name: bool | None = None,
    ) -> Self:
        """Parse wire JSON, accepting only the camelCase wire names by default.

        Args:
            json_data: The JSON text.
            strict: Overrides the model's strict mode.
            extra: Overrides the model's handling of unknown fields.
            context: Extra context passed to validators.
            by_alias: Whether wire names are accepted. Defaults to True.
            by_name: Whether Python field names are accepted. Defaults to
                False, unless `by_alias` is False.

        Returns:
            The validated model.

        Raises:
            pydantic.ValidationError: If the JSON is not a valid instance.
        """
        # The config accepts field names so Python code can build models with
        # keyword arguments; on the wire they would break the strict-request
        # rule, so JSON parsing turns them off unless the caller asks.
        if by_name is None:
            by_name = by_alias is False
        return super().model_validate_json(
            json_data,
            strict=strict,
            extra=extra,
            context=context,
            by_alias=by_alias,
            by_name=by_name,
        )
