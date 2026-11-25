import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from pydantic import ValidationError

from chat_kit.contract import SubmitTurn

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[3] / "contract/schema/contract.schema.json"
    ).read_text(encoding="utf-8")
)
SUBMIT_TURN: Validator = Draft202012Validator(
    {
        "$schema": _SCHEMA["$schema"],
        "$id": _SCHEMA["$id"],
        "$defs": _SCHEMA["$defs"],
        "$ref": "#/$defs/SubmitTurn",
    }
)

# CONTRACT.md §2.7 lists the whitespace set. Regex engines disagree on `\s`, so
# these cover each listed code point and a few that one engine or another also
# counts as whitespace.
WHITESPACE = [
    0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x20, 0x85, 0xA0, 0x1680, *range(0x2000, 0x200B),
    0x2028, 0x2029, 0x202F, 0x205F, 0x3000, 0xFEFF,
]  # fmt: skip
NOT_WHITESPACE = [0x1C, 0x1D, 0x1E, 0x1F, 0x180E, 0x200B]


@pytest.mark.parametrize(
    ("code_point", "accepted"),
    [
        *((code_point, False) for code_point in WHITESPACE),
        *((code_point, True) for code_point in NOT_WHITESPACE),
    ],
    ids=lambda value: hex(value) if isinstance(value, int) else str(value),
)
def test_models_and_schema_agree_on_whitespace_only_text(
    code_point: int, accepted: bool
) -> None:
    body = {"clientTurnId": "k1", "text": chr(code_point) * 2}

    try:
        SubmitTurn.model_validate_json(json.dumps(body))
        model_accepts = True
    except ValidationError:
        model_accepts = False

    assert model_accepts is accepted
    assert SUBMIT_TURN.is_valid(body) is accepted
