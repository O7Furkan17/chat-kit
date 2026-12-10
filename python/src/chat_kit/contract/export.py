"""Generate `contract/schema/contract.schema.json` from the wire models.

Run `python -m chat_kit.contract.export` to write the schema, or add `--check`
to fail when the committed file is out of date.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final, cast

from pydantic import TypeAdapter
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue
from pydantic_core import core_schema

from chat_kit.contract import (
    CONTRACT_VERSION,
    ActivitySnapshot,
    AnswerCard,
    AnsweredCard,
    CancelResult,
    Capability,
    CapabilityList,
    CardAction,
    CardActionRole,
    CardContent,
    CardSource,
    ChatEvent,
    Conversation,
    ConversationArchivedValue,
    ConversationList,
    CreateConversation,
    Custom,
    EmptyBody,
    ErrorBody,
    EventRecord,
    EventsPage,
    ExpiredCard,
    Health,
    IntentSource,
    Limits,
    MessageRole,
    OpenCard,
    RunError,
    RunErrorInfo,
    RunErrorMeta,
    RunFinished,
    RunInfo,
    RunOutcome,
    RunStarted,
    RunStartedMeta,
    SendNowResult,
    ServerInfo,
    ServerSource,
    SubmitIntent,
    SubmitTurn,
    TextMessageContent,
    TextMessageEnd,
    TextMessageStart,
    TextSource,
    ToolCallEnd,
    ToolCallResult,
    ToolCallStart,
    TurnAccepted,
    TurnDequeuedValue,
    TurnQueuedValue,
    TurnSentNowValue,
    TurnStatus,
)
from chat_kit.contract.wire import MAX_SAFE_INTEGER

# Listed explicitly, not discovered, so a type that nothing references (a
# request body, a CUSTOM value) still gets its own definition and TS name.
_ROOTS: Final[Sequence[Any]] = (
    # Events and the record.
    EventRecord,
    ChatEvent,
    RunStarted,
    RunFinished,
    RunError,
    TextMessageStart,
    TextMessageContent,
    TextMessageEnd,
    ToolCallStart,
    ToolCallEnd,
    ToolCallResult,
    ActivitySnapshot,
    Custom,
    RunStartedMeta,
    RunErrorMeta,
    RunErrorInfo,
    RunOutcome,
    MessageRole,
    # What started a run.
    RunInfo,
    TextSource,
    IntentSource,
    CardSource,
    ServerSource,
    # Cards.
    CardContent,
    OpenCard,
    AnsweredCard,
    ExpiredCard,
    CardAction,
    CardActionRole,
    # Library CUSTOM values.
    TurnQueuedValue,
    TurnDequeuedValue,
    TurnSentNowValue,
    ConversationArchivedValue,
    # Routes.
    EmptyBody,
    CreateConversation,
    Conversation,
    ConversationList,
    SubmitTurn,
    SubmitIntent,
    AnswerCard,
    TurnAccepted,
    CancelResult,
    SendNowResult,
    TurnStatus,
    EventsPage,
    Capability,
    CapabilityList,
    Health,
    Limits,
    ServerInfo,
    ErrorBody,
)

_REF_PREFIX: Final = "#/$defs/"

# Pydantic describes JsonValue as `{}`, which TS code generators turn into
# `unknown`. This recursive schema gives TS a real JSON value type.
_JSON_VALUE_SCHEMA: Final[JsonSchemaValue] = {
    "title": "JsonValue",
    "description": (
        "Any JSON value. Numbers are finite; whole numbers lie between"
        " -(2^53 - 1) and 2^53 - 1."
    ),
    "anyOf": [
        {"type": "string"},
        # Mirrors the models' number check (`WireJson`). JSON has no NaN, but
        # `1e400` is valid JSON that parsers read as infinity, and JSON Schema
        # counts infinity as a number; only the largest double bounds it.
        {
            "type": "number",
            "minimum": -sys.float_info.max,
            "maximum": sys.float_info.max,
            "not": {
                "type": "integer",
                "not": {"minimum": -MAX_SAFE_INTEGER, "maximum": MAX_SAFE_INTEGER},
            },
        },
        {"type": "boolean"},
        {"type": "null"},
        {"type": "array", "items": {"$ref": f"{_REF_PREFIX}JsonValue"}},
        {"type": "object", "additionalProperties": {"$ref": f"{_REF_PREFIX}JsonValue"}},
    ],
}

DEFAULT_OUTPUT: Final = (
    Path(__file__).resolve().parents[4] / "contract" / "schema" / "contract.schema.json"
)
"""Where the schema lives in a repository checkout."""


class ContractJsonSchema(GenerateJsonSchema):
    """Schema generator that describes the wire as producers write it.

    Optional fields appear as their plain type (never nullable, no default),
    discriminators are required, and field titles are left out, so TS code
    generators emit clean, closed types.
    """

    def field_title_should_be_set(self, schema: object) -> bool:
        """Leave out field titles; they only repeat the field name.

        Args:
            schema: The field's core schema.

        Returns:
            Always False.
        """
        return False

    def field_is_required(
        self,
        field: core_schema.ModelField
        | core_schema.DataclassField
        | core_schema.TypedDictField,
        total: bool,
    ) -> bool:
        """Mark discriminators required although they have a default.

        Args:
            field: The field's core schema.
            total: Whether the enclosing typed dict is total.

        Returns:
            Whether the field is listed in `required`.
        """
        inner = _core(field["schema"])
        if inner["type"] == "default" and _core(inner["schema"])["type"] == "literal":
            return True
        return super().field_is_required(field, total)

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        """Describe optional fields as their plain type, and drop literal defaults.

        Args:
            schema: The core schema of a field with a default.

        Returns:
            The field's JSON schema.
        """
        inner = _core(schema["schema"])
        nullable = inner
        # `Opt` wraps the nullable schema in a validator that refuses JSON null.
        while nullable["type"] == "function-before":
            nullable = _core(nullable["schema"])
        if schema.get("default", ...) is None and nullable["type"] == "nullable":
            # An optional field is left out when empty, so null never appears.
            return self.generate_inner(nullable["schema"])
        json_schema = super().default_schema(schema)
        if inner["type"] == "literal":
            json_schema.pop("default", None)
        return json_schema

    def model_schema(self, schema: core_schema.ModelSchema) -> JsonSchemaValue:
        """Describe a model by the summary of its docstring.

        Args:
            schema: The core schema of a model.

        Returns:
            The model's JSON schema.
        """
        json_schema = super().model_schema(schema)
        description = json_schema.get("description")
        if isinstance(description, str):
            # The Attributes section names Python fields, not wire keys, so it
            # would mislead readers of the schema and the generated TS.
            json_schema["description"] = description.split("\n\nAttributes:")[0]
        return json_schema

    def tagged_union_schema(
        self, schema: core_schema.TaggedUnionSchema
    ) -> JsonSchemaValue:
        """Emit a discriminator that strict JSON Schema validators accept.

        Args:
            schema: The core schema of a discriminated union.

        Returns:
            The union's JSON schema.
        """
        json_schema = super().tagged_union_schema(schema)
        if "discriminator" in json_schema:
            # Ajv supports `discriminator` only without `mapping`, and wants
            # the union marked as an object.
            json_schema["discriminator"].pop("mapping", None)
            json_schema = {"type": "object", **json_schema}
        return json_schema


def _core(schema: object) -> dict[str, Any]:
    # Core schemas are a large TypedDict union; the generator only reads the
    # `type` and `schema` keys, which are present on the shapes it inspects.
    return cast("dict[str, Any]", schema)


def _adapter(root: Any) -> TypeAdapter[Any]:
    return TypeAdapter(root)


def _root_name(root: Any) -> str:
    name = getattr(root, "__name__", None)
    if not isinstance(name, str):
        raise TypeError(f"contract root has no name: {root!r}")
    return name


def build_schema() -> dict[str, Any]:
    """Build the contract's JSON Schema bundle.

    Returns:
        A JSON Schema 2020-12 bundle whose `$defs` hold every wire type.

    Raises:
        RuntimeError: If the models produce a definition the contract cannot
            publish, such as one that differs between validation and
            serialization.
    """
    inputs: list[tuple[str, Any, TypeAdapter[Any]]] = [
        (_root_name(root), "serialization", _adapter(root)) for root in _ROOTS
    ]
    key_map, top = TypeAdapter.json_schemas(
        inputs,
        ref_template=f"{_REF_PREFIX}{{model}}",
        schema_generator=ContractJsonSchema,
    )
    defs: dict[str, Any] = dict(top.get("$defs", {}))
    for (name, _), json_schema in key_map.items():
        ref = json_schema.get("$ref")
        if ref is None:
            defs[name] = {"title": name, **json_schema}
        elif ref != f"{_REF_PREFIX}{name}":
            raise RuntimeError(f"{name} is published as {ref}")
    defs["JsonValue"] = _JSON_VALUE_SCHEMA
    split = sorted(name for name in defs if name.endswith(("-Input", "-Output")))
    if split:
        raise RuntimeError(f"definitions differ between modes: {split}")
    return {
        "$schema": ContractJsonSchema.schema_dialect,
        "$id": f"urn:chat-kit:contract:{CONTRACT_VERSION}",
        "title": "ChatKitContract",
        "description": (
            "A container for the contract's definitions; it describes no wire "
            "value itself. Validate a record or body against the definition of "
            f"its type, for example {_REF_PREFIX}EventRecord resolved against $id."
        ),
        "type": "object",
        "additionalProperties": False,
        "$defs": dict(sorted(defs.items())),
    }


def render_schema() -> str:
    """Render the contract's JSON Schema exactly as it is committed.

    Returns:
        The schema as indented JSON with a trailing newline.
    """
    return json.dumps(build_schema(), indent=2, ensure_ascii=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """Write the schema file, or check that it is up to date.

    Args:
        argv: Command-line arguments without the program name. Defaults to
            `sys.argv[1:]`.

    Returns:
        The process exit code: 0 on success, 1 when `--check` finds a stale
        or missing file.
    """
    parser = argparse.ArgumentParser(
        prog="python -m chat_kit.contract.export",
        description="Generate the chat-kit contract JSON Schema.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="schema file to write or check (default: %(default)s)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit with status 1 if the file differs from the models",
    )
    args = parser.parse_args(argv)
    output: Path = args.output
    rendered = render_schema()
    if args.check:
        try:
            current = output.read_text(encoding="utf-8")
        except FileNotFoundError:
            current = None
        if current != rendered:
            print(
                f"{output} is out of date; run python -m chat_kit.contract.export",
                file=sys.stderr,
            )
            return 1
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(rendered, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
