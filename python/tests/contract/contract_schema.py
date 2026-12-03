"""Validators for contract.schema.json that read patterns as ECMA-262 does."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

from jsonschema import Draft202012Validator, ValidationError, validators
from jsonschema.protocols import Validator

CONTRACT_DIR = Path(__file__).resolve().parents[3] / "contract"
SCHEMA: dict[str, Any] = json.loads(
    (CONTRACT_DIR / "schema/contract.schema.json").read_text(encoding="utf-8")
)

# Matches a `$` at the end of a pattern unless it is escaped.
_TRAILING_ANCHOR = re.compile(r"(?<!\\)\$\Z")


def _ecma_pattern(
    validator: Validator, pattern: str, instance: object, schema: object
) -> Iterator[ValidationError]:
    # JSON Schema patterns are ECMA-262 regexes, where `$` matches only at the
    # end of the input. Python's `$` also matches before a final "\n", so
    # `re.search` alone would accept an id such as "m\n" that Ajv and the
    # models refuse.
    if "$" in _TRAILING_ANCHOR.sub("", pattern):
        raise ValueError(f"pattern uses $ other than as its end anchor: {pattern}")
    anchored = _TRAILING_ANCHOR.sub(r"\\Z", pattern)
    if isinstance(instance, str) and re.search(anchored, instance) is None:
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


# The stubs leave `extend` untyped; it returns a validator class.
_EcmaValidator = cast(
    "type[Validator]",
    validators.extend(  # pyright: ignore[reportUnknownMemberType]
        Draft202012Validator, {"pattern": _ecma_pattern}
    ),
)


def schema_validator(definition: str) -> Validator:
    """Return a validator for one definition of contract.schema.json.

    Args:
        definition: The name under `$defs`, such as `EventRecord`.

    Returns:
        A Draft 2020-12 validator whose `pattern` keyword follows ECMA-262.
    """
    return _EcmaValidator(
        {
            "$schema": SCHEMA["$schema"],
            "$id": SCHEMA["$id"],
            "$defs": SCHEMA["$defs"],
            "$ref": f"#/$defs/{definition}",
        }
    )
