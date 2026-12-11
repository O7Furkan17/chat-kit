"""Checks every HTTP fixture on its own, until a server replays them.

Each file must parse with its closed format model and round-trip byte for
byte. The requests it expects a server to accept must match the route's model,
and the bodies it expects a server to refuse must break what the file claims.
The responses, the records it expects a server to append and the ids it uses
must agree with the models, the error table of CONTRACT.md §9.2, the walker of
the valid logs and the file's own seed, and with the rules for stamps, turn
statuses, replays, recovery, lists, page sizes, intent labels, lowered limits,
media types, the version header, stream headers and the order of `ids`.
"""

import base64
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl

import pytest
from contract_schema import CONTRACT_DIR, schema_validator
from pydantic import BaseModel, TypeAdapter, ValidationError
from test_fixtures import AG_UI_EVENT, CONTRACT_RECORD, check_stream

from tack_kit.contract import (
    AnswerCard,
    CancelResult,
    CapabilityList,
    Conversation,
    ConversationList,
    CreateConversation,
    EmptyBody,
    EventRecord,
    EventsPage,
    Health,
    Limits,
    RunError,
    RunFinished,
    RunStarted,
    SendNowResult,
    SubmitIntent,
    SubmitTurn,
    TurnAccepted,
)
from tack_kit.contract.custom import (
    CONVERSATION_ARCHIVED,
    TURN_DEQUEUED,
    TURN_QUEUED,
    TURN_SENT_NOW,
    TurnQueuedValue,
)
from tack_kit.contract.events import Custom
from tack_kit.contract.http_fixtures import (
    ClockStep,
    Exchange,
    ExchangeStep,
    HandlerStep,
    HttpFixture,
    Request,
    Response,
)
from tack_kit.contract.runs import (
    CardSource,
    IntentSource,
    RunInfo,
    ServerSource,
    TextSource,
)
from tack_kit.contract.wire import CONTRACT_VERSION, Id

FIXTURES_DIR = CONTRACT_DIR / "fixtures"
HTTP_FILES = sorted((FIXTURES_DIR / "http").glob("*.json"))
VERSION = re.compile(
    r"^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$"
)

DEFAULT_LIMITS: dict[str, int] = {
    "bodyMaxBytes": 65536,
    "textMaxChars": 4000,
    "jsonMaxBytes": 16384,
    "jsonMaxDepth": 32,
    "queuedTurnsMax": 5,
    "eventsPageMax": 500,
    "conversationsPageMax": 100,
    "turnMaxSeconds": 7200,
    "turnDefaultSeconds": 600,
    "streamMaxSeconds": 300,
}

# §2.7: the run durations may be set up to 86 400 s, and none above
# turnMaxSeconds.
TURN_SECONDS_MAX = 86_400

# CONTRACT.md §9.2, copied by hand: every HTTP error code and its status.
ERROR_STATUS: dict[str, int] = {
    "contract_unsupported": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "not_found": 404,
    "scope_not_found": 404,
    "conversation_not_found": 404,
    "turn_not_found": 404,
    "card_not_found": 404,
    "method_not_allowed": 405,
    "conversation_archived": 409,
    "idempotency_conflict": 409,
    "card_answered": 409,
    "card_expired": 409,
    "turn_not_cancellable": 409,
    "turn_not_sendable": 409,
    "cursor_ahead": 409,
    "body_too_large": 413,
    "unsupported_media_type": 415,
    "invalid_request": 422,
    "card_action_unknown": 422,
    "intent_unknown": 422,
    "invalid_args": 422,
    "turn_queue_full": 429,
    "rate_limited": 429,
    "internal": 500,
    "unavailable": 503,
}

_ID = "[^/]+"


@dataclass(frozen=True)
class Route:
    """One route of CONTRACT.md §7: its request and success models."""

    method: str
    pattern: re.Pattern[str]
    request: type[BaseModel] | None
    success: str | None


def _route(
    method: str, path: str, request: type[BaseModel] | None, success: str | None
) -> Route:
    return Route(method, re.compile(f"^{path}$"), request, success)


ROUTES = [
    _route("POST", "/conversations/current", CreateConversation, "Conversation"),
    _route("GET", "/conversations/current", None, "Conversation"),
    _route("POST", "/conversations", CreateConversation, "Conversation"),
    _route("GET", "/conversations", None, "ConversationList"),
    _route("GET", f"/conversations/{_ID}", None, "Conversation"),
    _route("POST", f"/conversations/{_ID}/archive", EmptyBody, "Conversation"),
    _route("POST", f"/conversations/{_ID}/turns", SubmitTurn, "TurnAccepted"),
    _route("POST", f"/conversations/{_ID}/intents", SubmitIntent, "TurnAccepted"),
    _route(
        "POST", f"/conversations/{_ID}/cards/{_ID}/answer", AnswerCard, "TurnAccepted"
    ),
    _route(
        "POST", f"/conversations/{_ID}/turns/{_ID}/cancel", EmptyBody, "CancelResult"
    ),
    _route(
        "POST",
        f"/conversations/{_ID}/turns/{_ID}/send-now",
        EmptyBody,
        "SendNowResult",
    ),
    _route("GET", f"/conversations/{_ID}/events", None, "EventsPage"),
    _route("GET", f"/conversations/{_ID}/stream", None, None),
    _route("GET", "/capabilities", None, "CapabilityList"),
    _route("GET", "/health", None, "Health"),
]

SUCCESS_MODELS: dict[str, type[BaseModel]] = {
    "Conversation": Conversation,
    "ConversationList": ConversationList,
    "TurnAccepted": TurnAccepted,
    "CancelResult": CancelResult,
    "SendNowResult": SendNowResult,
    "EventsPage": EventsPage,
    "CapabilityList": CapabilityList,
    "Health": Health,
}


def _by_name(paths: list[Path]) -> list[Any]:
    return [pytest.param(path, id=path.stem) for path in paths]


def _load(path: Path) -> HttpFixture:
    return HttpFixture.model_validate_json(path.read_text(encoding="utf-8"))


def _exchanges(fixture: HttpFixture) -> Iterator[Exchange]:
    for step in fixture.steps:
        if isinstance(step, ExchangeStep):
            yield step.exchange


def _routes_of(path: str) -> list[Route]:
    # §7.0: a literal segment wins over {id}, so a path that a route without
    # {id} takes belongs to those routes alone, whatever its query.
    path = path.split("?", 1)[0]
    matched = [route for route in ROUTES if route.pattern.match(path)]
    return [route for route in matched if _ID not in route.pattern.pattern] or matched


def _match(request: Request) -> Route | None:
    for route in _routes_of(request.path):
        if route.method == request.method:
            return route
    return None


def _served(path: str) -> set[str]:
    # The methods the routes of a path serve (§7.0).
    return {route.method for route in _routes_of(path)}


def _header(headers: dict[str, Any], name: str) -> Any:
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _limits(fixture: HttpFixture) -> dict[str, int]:
    lowered = (fixture.settings.limits if fixture.settings else None) or {}
    limits = {**DEFAULT_LIMITS, **lowered}
    if "turnDefaultSeconds" not in lowered:
        # §2.7: the default duration follows a lowered turnMaxSeconds.
        limits["turnDefaultSeconds"] = min(
            DEFAULT_LIMITS["turnDefaultSeconds"], limits["turnMaxSeconds"]
        )
    return limits


# Request bodies, read as CONTRACT.md §2.5 and §7.0 say ------------------------


def _object(value: Any) -> dict[str, Any] | None:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


def _array(value: Any) -> list[Any] | None:
    return cast("list[Any]", value) if isinstance(value, list) else None


_BODY_FIELDS = {"body", "body_text", "body_base64"}


def _has_body(request: Request) -> bool:
    return bool(request.model_fields_set & _BODY_FIELDS)


def _raw(request: Request) -> bytes:
    if request.body_text is not None:
        return request.body_text.encode()
    if request.body_base64 is not None:
        return base64.b64decode(request.body_base64)
    return json.dumps(request.body, ensure_ascii=False).encode()


class _BrokenError(Exception):
    pass


def _refuse_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise _BrokenError("duplicate key")
    return dict(pairs)


def _refuse_constant(name: str) -> Any:
    raise _BrokenError(f"non-finite number {name}")


def _parse(raw: bytes) -> Any:
    # One UTF-8 JSON value: no BOM, no invalid UTF-8, nothing but whitespace
    # around it (§7.0).
    try:
        text = raw.decode("utf-8")
        if text.startswith(chr(0xFEFF)):
            raise _BrokenError("byte order mark")
        return json.loads(
            text, object_pairs_hook=_refuse_duplicates, parse_constant=_refuse_constant
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise _BrokenError(str(error)) from error


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    if (members := _object(value)) is not None:
        for key, item in members.items():
            yield key
            yield from _strings(item)
    for item in _array(value) or []:
        yield from _strings(item)


def depth(value: Any) -> int:
    """Depth as §2.5 counts it: objects and arrays from 1, scalars add nothing."""
    if (members := _object(value)) is not None:
        return 1 + max((depth(item) for item in members.values()), default=0)
    if (items := _array(value)) is not None:
        return 1 + max((depth(item) for item in items), default=0)
    return 0


_SHORT_ESCAPES = {'"': 2, "\\": 2, "\b": 2, "\f": 2, "\n": 2, "\r": 2, "\t": 2}


def _string_size(text: str) -> int:
    size = 2
    for char in text:
        if char in _SHORT_ESCAPES:
            size += 2
        elif ord(char) < 0x20:
            size += 6
        else:
            size += len(char.encode("utf-8"))
    return size


def json_size(value: Any) -> int:
    """A JSON size as §2.5 counts it, without a JSON writer: compact UTF-8 bytes."""
    if isinstance(value, str):
        return _string_size(value)
    if value is True:
        return 4
    if value is False:
        return 5
    if value is None:
        return 4
    if isinstance(value, int):
        return len(str(value))
    if isinstance(value, float):
        # §2.5 leaves the spelling of a number to the server's count, so a
        # fixture never puts a fraction on a size limit; this is one spelling.
        return len(_es_number(value))
    if (members := _object(value)) is not None:
        sizes = [_string_size(k) + 1 + json_size(v) for k, v in members.items()]
        return 2 + sum(sizes) + max(len(sizes) - 1, 0)
    if (items := _array(value)) is not None:
        sizes = [json_size(item) for item in items]
        return 2 + sum(sizes) + max(len(sizes) - 1, 0)
    raise AssertionError(f"no size for {value!r}")


def _breaks(raw: bytes, model: type[BaseModel], limits: dict[str, int]) -> str | None:
    """Return the rule a POST body breaks, or None when a server must accept it."""
    try:
        value = _parse(raw)
    except _BrokenError as error:
        return f"not one UTF-8 JSON value: {error}"
    for text in _strings(value):
        if chr(0) in text:
            return "NUL"
        if any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            return "unpaired surrogate"
    if depth(value) > limits["jsonMaxDepth"]:
        return "depth"
    try:
        model.model_validate_json(json.dumps(value))
    except ValidationError:
        return "model"
    members = _object(value)
    assert members is not None
    for key in ("pageContext", "context", "args"):
        if key in members and json_size(members[key]) > limits["jsonMaxBytes"]:
            return f"{key} size"
    if "text" in members and len(str(members["text"])) > limits["textMaxChars"]:
        return "text length"
    # §7.3: a request names a duration only while turnRequestMaxSeconds is on,
    # and at most that one.
    if "maxSeconds" in members:
        allowed = limits.get("turnRequestMaxSeconds")
        if allowed is None:
            return "maxSeconds while turnRequestMaxSeconds is off"
        if members["maxSeconds"] > allowed:
            return "maxSeconds above turnRequestMaxSeconds"
    return None


_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _parameter_value(value: str) -> str | None:
    # RFC 9110 §5.6.6: a token, or a quoted-string whose quoted-pairs stand
    # for the character they escape.
    if _TOKEN.fullmatch(value):
        return value
    if (quoted := _QUOTED.fullmatch(value)) is not None:
        return re.sub(r"\\(.)", r"\1", quoted[1])
    return None


def media_type_is_json(content_type: str) -> bool:
    """§7.0: application/json, parsed as RFC 9110 §8.3.1, and no parameter but
    charset=utf-8. Names and the charset value compare case-insensitively; an
    empty parameter is allowed, whitespace around "=" is not."""
    media_type, *parameters = content_type.split(";")
    if media_type.strip(" \t").lower() != "application/json":
        return False
    for parameter in parameters:
        parameter = parameter.strip(" \t")
        if not parameter:
            continue
        name, equals, value = parameter.partition("=")
        if not equals or not _TOKEN.fullmatch(name) or name.lower() != "charset":
            return False
        charset = _parameter_value(value)
        if charset is None or charset.lower() != "utf-8":
            return False
    return True


def _json_media(request: Request) -> bool:
    # One Content-Type line holding a JSON media type (§7.0).
    content_type = _header(request.headers, "Content-Type")
    return isinstance(content_type, str) and media_type_is_json(content_type)


def _json_post(request: Request) -> bool:
    # A POST without a query whose one Content-Type is application/json, so a
    # 422 can only come from its body.
    return request.method == "POST" and "?" not in request.path and _json_media(request)


# Logs ------------------------------------------------------------------------


@dataclass
class _Log:
    conversation: str
    created_at: int
    records: list[EventRecord] = field(default_factory=list[EventRecord])
    # The first seq of each append an exchange committed (CONTRACT.md §10).
    append_starts: set[int] = field(default_factory=set[int])


def _seed_logs(fixture: HttpFixture) -> dict[str, _Log]:
    logs: dict[str, _Log] = {}
    for seed in fixture.seed:
        log = _Log(seed.conversation.id, seed.conversation.created_at)
        if isinstance(seed.log, str):
            assert re.fullmatch(r"valid/[a-z0-9-]+\.records\.jsonl", seed.log)
            lines = (FIXTURES_DIR / seed.log).read_text(encoding="utf-8").splitlines()
        else:
            lines = [_compact(record) for record in seed.log]
        log.records = [EventRecord.model_validate_json(line) for line in lines]
        assert [record.seq for record in log.records] == list(
            range(1, len(log.records) + 1)
        ), f"seed {log.conversation} does not count from 1"
        logs[log.conversation] = log
    return logs


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _conversation_of(request: Request) -> str | None:
    found = re.match(r"^/conversations/([^/?]+)", request.path)
    if found is None or found[1] == "current":
        return None
    return found[1]


def _last_active_at(log: _Log) -> int:
    # §2.4: the timestamp of the latest acceptance append, or createdAt. A
    # queued turn was accepted with its turn_queued; any other user turn with
    # its RUN_STARTED.
    accepted = {log.created_at}
    queued: set[str] = set()
    for record in log.records:
        event = record.event
        if isinstance(event, Custom) and event.name == TURN_QUEUED:
            assert isinstance(event.value, dict)
            queued.add(str(event.value["turnId"]))
            accepted.add(event.timestamp)
        elif (
            isinstance(event, RunStarted)
            and event.run_id not in queued
            and not isinstance(event.metadata.tack_kit, ServerSource)
        ):
            accepted.add(event.timestamp)
    return max(accepted)


def _replay_logs(fixture: HttpFixture) -> dict[str, _Log]:
    """Applies each exchange's appended records to the seeded logs."""
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        conversation = _conversation_of(exchange.request)
        created = exchange.response.status == 201 and isinstance(
            exchange.response.body, dict
        )
        if created:
            body = Conversation.model_validate_json(json.dumps(exchange.response.body))
            logs[body.id] = _Log(body.id, body.created_at)
        if not exchange.appended:
            continue
        assert conversation in logs, f"{exchange.request.path} appends to no log"
        log = logs[conversation]
        for append in exchange.appended:
            log.append_starts.add(len(log.records) + 1)
            for record in append:
                parsed = EventRecord.model_validate_json(json.dumps(record))
                assert parsed.model_dump_json() == _compact(record), (
                    "not a compact record"
                )
                assert parsed.seq == len(log.records) + 1, f"seq {parsed.seq} skips"
                log.records.append(parsed)
    return logs


def _records(exchange: Exchange) -> list[dict[str, Any]]:
    # The records of every append of an exchange, in commit order (§10).
    return [record for append in exchange.appended for record in append]


def _parsed(exchange: Exchange) -> list[EventRecord]:
    return [
        EventRecord.model_validate_json(json.dumps(record))
        for record in _records(exchange)
    ]


# The checks --------------------------------------------------------------------


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_round_trips_byte_for_byte(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    fixture = HttpFixture.model_validate_json(text)
    data = fixture.model_dump(mode="json", exclude_unset=True)

    assert json.dumps(data, indent=2, ensure_ascii=False) + "\n" == text
    aliases = {info.alias for info in Limits.model_fields.values()}
    assert set(_limits(fixture)) <= aliases
    assert len(fixture.ids) == len(set(fixture.ids)), "an id is minted twice"
    clocks = [fixture.clock] + [
        step.clock for step in fixture.steps if isinstance(step, ClockStep)
    ]
    assert clocks == sorted(clocks), "the clock goes back"


def test_http_fixture_refuses_an_unknown_key() -> None:
    data = json.loads(HTTP_FILES[0].read_text(encoding="utf-8"))
    data["server"] = {}

    with pytest.raises(ValidationError):
        HttpFixture.model_validate_json(json.dumps(data))


def test_http_fixture_request_has_at_most_one_body() -> None:
    # A JSON body {"text": ...} and a raw text body must not be confused (§10).
    request: dict[str, Any] = {
        "method": "POST",
        "path": "/conversations",
        "headers": {},
    }

    assert Request.model_validate({**request, "body": {"text": "Hi"}}).body == {
        "text": "Hi"
    }
    with pytest.raises(ValidationError):
        Request.model_validate({**request, "body": {}, "bodyText": "{}"})


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_requests_break_what_they_claim(path: Path) -> None:
    fixture = _load(path)
    limits = _limits(fixture)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        route = _match(request)
        if route is None:
            # Only a route or method check may refuse a request no route takes.
            assert response.status in (204, 404, 405), request.path
            continue
        if route.request is None or not _has_body(request):
            continue
        broken = _breaks(_raw(request), route.request, limits)
        if 200 <= response.status < 300:
            assert broken is None, f"{request.path} is accepted but breaks {broken}"
        elif response.error == "invalid_request" and _json_post(request):
            assert broken is not None, f"{request.path} breaks nothing"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_responses_match_the_contract(path: Path) -> None:
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        _check_response(request, response)


def _check_response(request: Request, response: Response) -> None:
    version = _header(response.headers, "Tack-Kit-Contract")
    assert isinstance(version, str), "every response carries Tack-Kit-Contract (§1.5)"
    assert VERSION.match(version)
    route = _match(request)
    if response.error is not None:
        assert ERROR_STATUS.get(response.error) == response.status, response.error
        assert "body" not in response.model_fields_set
    elif response.status >= 300:
        # A HEAD response has no body (RFC 9110), so it has no error code.
        assert request.method == "HEAD", f"{request.path}: an error needs its code"
    if response.status == 405:
        # §7.0: Allow lists the methods the path serves, in the order GET, POST.
        served = _served(request.path)
        allow = ", ".join(method for method in ("GET", "POST") if method in served)
        assert _header(response.headers, "Allow") == allow, request.path
    if "body" in response.model_fields_set:
        assert route is not None, request.path
        assert route.success is not None, request.path
        assert 200 <= response.status < 300
        SUCCESS_MODELS[route.success].model_validate_json(json.dumps(response.body))
        schema_validator(route.success).validate(response.body)
    if response.body_text is not None:
        assert route is not None, request.path
        assert route.success is None, request.path
        assert _stream_frames(response.body_text) == response.body_text
        for frame in _frames(response.body_text):
            assert frame.model_dump_json()


# The codes of §7.0 steps 1 to 5, which answer before a POST's body is read,
# and the codes that can answer at any step.
_BEFORE_BODY = {
    "not_found",
    "method_not_allowed",
    "contract_unsupported",
    "unavailable",
    "unauthorized",
    "forbidden",
    "internal",
}


def _answered_before_body(request: Request, response: Response) -> bool:
    if response.status == 204 or response.error in _BEFORE_BODY:
        return True
    if response.error == "invalid_request":
        # Step 6 reads the query; step 7 reads the body.
        return "?" in request.path
    # Step 5: a malformed path id answers its resource's 404.
    segments = request.path.split("?", 1)[0].split("/")
    position = {"conversation_not_found": 2}.get(str(response.error))
    if response.error in _ITEM_NOT_FOUND:
        position = 4
    return position is not None and not _well_formed(segments[position])


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_post_media_types_follow_the_contract(path: Path) -> None:
    # §7.0 step 7: a POST whose Content-Type is missing, repeated, another
    # media type or has another parameter, or whose body is empty, answers
    # 415 before its body is read, unless an earlier step answers it; any
    # other POST never answers 415.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        if request.method != "POST":
            continue
        refused = (
            not _json_media(request) or not _has_body(request) or not _raw(request)
        )
        if not refused:
            assert response.status != 415, request.path
        elif not _answered_before_body(request, response):
            assert response.error == "unsupported_media_type", request.path


def _version_refused(request: Request) -> bool:
    # §1.5 point 3 and §7.0: the header is read without the spaces and tabs at
    # its ends, a header on more than one line is malformed, and a version is
    # served when it is compatible (§1.4) with the server's only version.
    value = _header(request.headers, "Tack-Kit-Contract")
    if value is None:
        return False
    if not isinstance(value, str) or not VERSION.match(value.strip(" \t")):
        return True
    major, minor, _ = (int(part) for part in value.strip(" \t").split("."))
    served_major, served_minor, _ = (int(part) for part in CONTRACT_VERSION.split("."))
    if served_major == 0:
        return (major, minor) != (served_major, served_minor)
    return major != served_major


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_version_header_decides_contract_unsupported(
    path: Path,
) -> None:
    # §1.5: a malformed or incompatible Tack-Kit-Contract answers 400
    # contract_unsupported at step 2, after the route check and never on
    # /health; every other request is answered in the server's version.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        assert _header(response.headers, "Tack-Kit-Contract") == CONTRACT_VERSION
        health = request.path.split("?", 1)[0] == "/health"
        if not _version_refused(request) or health:
            assert response.error != "contract_unsupported", request.path
        elif not _answered_at_route_step(response):
            assert response.error == "contract_unsupported", request.path


def _answered_at_route_step(response: Response) -> bool:
    # §7.0 step 1, which a preflight's 204 and a HEAD's bodiless 404 or 405
    # also come from, or a code that can answer at any step.
    if response.status in (204, 405) or response.error in ("internal", "unavailable"):
        return True
    return response.status == 404 and response.error in (None, "not_found")


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_streams_carry_the_stream_headers(path: Path) -> None:
    # §8.2: an open stream has the event-stream media type, is not cached or
    # transformed, and is never compressed.
    fixture = _load(path)
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        route = _match(request)
        if route is None or route.request is not None or route.success is not None:
            continue
        if response.status != 200:
            continue
        headers = response.headers
        assert _header(headers, "Content-Type") == "text/event-stream; charset=utf-8"
        assert _header(headers, "Cache-Control") == "no-cache, no-transform"
        absent = {name.lower() for name in response.absent_headers or []}
        assert "content-encoding" in absent, request.path


# CONTRACT.md §7.10, copied by hand: the lists a preflight answers with.
PREFLIGHT_METHODS = "GET, POST"
PREFLIGHT_HEADERS = "Authorization, Content-Type, Last-Event-ID, Tack-Kit-Contract"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_preflights_follow_the_contract(path: Path) -> None:
    # §7.10: OPTIONS is a preflight when CORS is on, the origin is allowed and
    # the requested method is one the path serves; it answers 204 with the
    # lists of §7.10 and the default version. Any other OPTIONS answers 405
    # without Access-Control-Allow-Origin.
    fixture = _load(path)
    cors = fixture.settings.cors if fixture.settings else None
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        if request.method != "OPTIONS":
            continue
        origin = _header(request.headers, "Origin")
        wanted = _header(request.headers, "Access-Control-Request-Method")
        served = _served(request.path)
        if cors is None or origin not in cors.origins or wanted not in served:
            assert response.status == (405 if served else 404), request.path
            absent = {name.lower() for name in response.absent_headers or []}
            assert "access-control-allow-origin" in absent, request.path
            continue
        expected = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": PREFLIGHT_METHODS,
            "Access-Control-Allow-Headers": PREFLIGHT_HEADERS,
            "Vary": "Origin",
            "Tack-Kit-Contract": CONTRACT_VERSION,
        }
        if cors.credentials:
            expected["Access-Control-Allow-Credentials"] = "true"
        assert response.status == 204, request.path
        assert "body" not in response.model_fields_set
        for name, value in expected.items():
            assert _header(response.headers, name) == value, (request.path, name)


_RETRY = re.compile("retry: [0-9]+")


def _stream_frames(text: str) -> str:
    # A stream body as CONTRACT.md §10 compares it: without the optional
    # leading `retry:` line (§8.3) and without comment lines (§8.5).
    kept: list[str] = []
    for index, block in enumerate(text.split("\n\n")):
        lines = [line for line in block.split("\n") if line and line[0] != ":"]
        if index == 0 and lines and _RETRY.fullmatch(lines[0]):
            lines = lines[1:]
        if lines:
            kept.append("\n".join(lines))
    return "".join(block + "\n\n" for block in kept)


def _frames(text: str) -> Iterator[EventRecord]:
    # §8.3: one frame is `id: <seq>`, one `data:` line, and a blank line.
    text = _stream_frames(text)
    for frame in text.split("\n\n")[:-1]:
        lines = frame.split("\n")
        assert len(lines) == 2, frame
        assert lines[0].startswith("id: "), frame
        assert lines[1].startswith("data: "), frame
        data = lines[1].removeprefix("data: ")
        record = EventRecord.model_validate_json(
            f'{{"seq":{lines[0][4:]},"event":{data}}}'
        )
        assert record.event.model_dump_json() == data, "data is not the compact event"
        yield record


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_logs_follow_the_contract(path: Path) -> None:
    fixture = _load(path)
    logs = _replay_logs(fixture)
    for log in logs.values():
        check_stream(log.records, append_starts=log.append_starts)
        for record in log.records:
            raw = json.loads(record.model_dump_json())
            CONTRACT_RECORD.validate(raw)
            AG_UI_EVENT.validate(raw["event"])
            if isinstance(record.event, RunStarted | RunFinished):
                assert record.event.thread_id == log.conversation
            assert record.event.timestamp >= log.created_at


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_bodies_agree_with_the_log(path: Path) -> None:
    # Pages, streams and conversations must show the log as it stands after
    # the exchange, so a hand-written value that contradicts its own fixture
    # fails here.
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        conversation = _conversation_of(exchange.request)
        body = _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        if conversation in logs:
            logs[conversation].records.extend(_parsed(exchange))
        listed = _array(body.get("conversations")) if body is not None else None
        for item in listed or [body]:
            if (found := _object(item)) is not None and found.get("id") in logs:
                _check_conversation(found, logs[str(found["id"])])
        if conversation is None or conversation not in logs:
            continue
        records = [json.loads(r.model_dump_json()) for r in logs[conversation].records]
        query = dict(parse_qsl(exchange.request.path.partition("?")[2]))
        events = _array(body.get("events")) if body is not None else None
        if body is not None and events is not None:
            after = int(query.get("after", "0"))
            assert events == records[after : after + len(events)]
            assert body["lastSeq"] == len(records)
            assert body["hasMore"] == (after + len(events) < len(records))
        if exchange.response.body_text is not None:
            cursor = max(
                int(query.get("after", "0")),
                int(
                    str(
                        _header(exchange.request.headers, "Last-Event-ID") or "0"
                    ).strip()
                ),
            )
            frames = [
                json.loads(f.model_dump_json())
                for f in _frames(exchange.response.body_text)
            ]
            assert frames == records[cursor:]


def _check_conversation(body: dict[str, Any], log: _Log) -> None:
    open_run: int | None = None
    archived = False
    for record in log.records:
        if isinstance(record.event, RunStarted):
            open_run = record.seq
        elif isinstance(record.event, RunFinished | RunError):
            open_run = None
        elif isinstance(record.event, Custom):
            archived |= record.event.name == CONVERSATION_ARCHIVED
    assert body.get("openRunSeq") == open_run, body["id"]
    assert body["archived"] == archived, body["id"]
    assert body["lastSeq"] == len(log.records)
    assert body["createdAt"] == log.created_at
    assert body["lastActiveAt"] == _last_active_at(log), body["id"]


def _steps(fixture: HttpFixture) -> Iterator[tuple[int, Exchange]]:
    # Each exchange with the scripted clock reading it runs at.
    now = fixture.clock
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
        elif isinstance(step, ExchangeStep):
            yield now, step.exchange


def _status(records: list[EventRecord], turn: str) -> str | None:
    # The derived status of §5.3, from the log alone. A steered turn has the
    # status of the run it joined.
    status: str | None = None
    open_run: str | None = None
    host = _host(records, turn)
    for record in records:
        event = record.event
        if isinstance(event, RunStarted):
            open_run = event.run_id
            status = "running" if event.run_id == turn else status
        elif isinstance(event, RunFinished | RunError):
            if open_run in (turn, host):
                cancelled = (
                    isinstance(event, RunFinished) and event.outcome.type == "cancelled"
                )
                failed = isinstance(event, RunError)
                status = (
                    "failed" if failed else "cancelled" if cancelled else "succeeded"
                )
            open_run = None
        elif (
            isinstance(event, Custom)
            and (_object(event.value) or {}).get("turnId") == turn
        ):
            if event.name == TURN_QUEUED:
                status = "queued"
            elif event.name == TURN_DEQUEUED:
                steered = _steered_notice(record) is not None
                status = "running" if steered else "cancelled"
    return status


def _steered_notice(record: EventRecord) -> dict[str, Any] | None:
    event = record.event
    value = _object(event.value) if isinstance(event, Custom) else None
    if isinstance(event, Custom) and event.name == TURN_DEQUEUED and value:
        return value if value.get("reason") == "steered" else None
    return None


def _host(records: list[EventRecord], turn: str) -> str | None:
    # The run a turn was steered into (§5.2), if any.
    open_run: str | None = None
    for record in records:
        notice = _steered_notice(record)
        if isinstance(record.event, RunStarted):
            open_run = record.event.run_id
        elif notice is not None and notice.get("turnId") == turn:
            return open_run
    return None


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_stamps_follow_the_clock(path: Path) -> None:
    # §2.4: createdAt is the clock reading, and each append is stamped
    # max(previous timestamp, now), the previous one of an empty log being
    # createdAt.
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for now, exchange in _steps(fixture):
        body = _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            assert body["createdAt"] == now, exchange.request.path
            logs[str(body["id"])] = _Log(str(body["id"]), now)
        if not exchange.appended:
            continue
        log = logs[str(_conversation_of(exchange.request))]
        previous = log.records[-1].event.timestamp if log.records else log.created_at
        for parsed in _parsed(exchange):
            assert parsed.event.timestamp == max(previous, now), (
                f"{exchange.request.path}: seq {parsed.seq}"
            )
            log.records.append(parsed)


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_turn_statuses_follow_the_log(path: Path) -> None:
    # §7.4: a new turn answers 202 with created true and the status its
    # acceptance append gave it; a replay answers 200 with created false,
    # writes nothing and reads the current status. §7.5: a cancel reads the
    # turn's status after the request.
    fixture = _load(path)
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        response = exchange.response
        body = _object(response.body)
        if response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        conversation = _conversation_of(exchange.request)
        before = list(logs[conversation].records) if conversation in logs else []
        appended = _parsed(exchange)
        if conversation in logs:
            logs[conversation].records.extend(appended)
        if response.error == "turn_not_sendable":
            # §7.5 refuses a queued intent or card answer, or a text turn
            # behind one, and writes nothing of its own.
            turn = exchange.request.path.split("?", 1)[0].split("/")[4]
            assert _not_sendable(before, turn), exchange.request.path
            assert _writes_only_recovery(before, appended), exchange.request.path
        if response.error == "turn_not_cancellable":
            # Rule 12 refuses only these; rule 11 decides a cancel on the log
            # before recovery.
            turn = exchange.request.path.split("?", 1)[0].split("/")[4]
            assert _not_cancellable(before, turn), exchange.request.path
        if body is None or "turnId" not in body or response.status >= 300:
            continue
        turn = str(body["turnId"])
        after = before + appended
        if exchange.request.path.endswith("/send-now"):
            _check_send_now(before, appended, turn, body["status"])
        elif "created" not in body:
            assert body["status"] == _status(after, turn), exchange.request.path
            prior = _status(before, turn)
            if prior in _ENDED:
                # §5.4 rule 12: an ended turn's cancel writes nothing of its own.
                assert _writes_only_recovery(before, appended), exchange.request.path
            elif prior in ("queued", "running"):
                # Rule 12 refuses the turns it cannot cancel, so a 200 ended
                # this one in its own records, committed before the answer
                # and ahead of any recovery (rule 11), and §7.5 reads them.
                assert not _not_cancellable(before, turn), exchange.request.path
                assert body["status"] == "cancelled", exchange.request.path
                # A steered turn's cancel ends the run it joined.
                own = _cancel_index(appended, _host(before, turn) or turn)
                assert own is not None, f"{exchange.request.path}: nothing written"
                assert own <= _first_end(appended), (
                    f"{exchange.request.path}: another run ends first"
                )
        elif body["created"]:
            # §5.2: the new turn is accepted in this exchange's append.
            assert response.status == 202, exchange.request.path
            first = next(
                n
                for n, record in enumerate(after)
                if turn in _ids_in([json.loads(record.model_dump_json())])
            )
            assert first >= len(before), f"{exchange.request.path}: not new"
            assert body["status"] == _status(after[: first + 1], turn)
        else:
            assert response.status == 200, exchange.request.path
            assert _writes_only_recovery(before, appended), (
                f"{exchange.request.path}: a replay writes"
            )
            assert body["status"] == _status(after, turn), exchange.request.path


def _check_send_now(
    before: list[EventRecord], appended: list[EventRecord], turn: str, status: Any
) -> None:
    # §7.5: the request is decided on the log as it stands. It records the
    # send now of every queued user turn through this one, unless they are
    # sent already. Then it cancels the open run and starts them together,
    # ahead of any recovery, or writes nothing more and leaves them to a
    # steering handler, whose append may follow in the same exchange.
    steering = next(
        (
            n
            for n, record in enumerate(appended)
            if _steered_notice(record) is not None
            and not any(isinstance(r.event, RunStarted) for r in appended[:n])
        ),
        len(appended),
    )
    own, handler = appended[:steering], appended[steering:]
    assert status == _status(before + own, turn), turn
    prior, open_run = _status(before, turn), _open_run(before)
    if prior != "queued":
        # A running, steered or ended turn: nothing of its own is written.
        assert _writes_only_recovery(before, appended), turn
        return
    assert open_run is not None, turn
    queue = _queue(before)
    sent = queue[: queue.index(turn) + 1]
    if turn in _sent(before):
        # Sent already: nothing of its own, so a repeat never cancels a run.
        assert _writes_only_recovery(before, own), turn
    else:
        assert own, turn
        assert _sent_now_turn(own[0]) == turn, turn
        own = own[1:]
    assert not any(_sent_now_turn(record) is not None for record in own), turn
    if handler:
        # §5.2: the handler took text turns from the head of the queue, the
        # sent ones among them, and the request wrote nothing more.
        assert _writes_only_recovery(before, own), turn
        notices = [_steered_notice(record) for record in handler]
        taken = [str(notice["turnId"]) for notice in notices if notice is not None]
        assert taken[: len(sent)] == sent, turn
    elif _cancel_index(own, open_run) is None:
        # Nothing was cancelled: the open run is a server run, or the turns
        # were sent already.
        assert _writes_only_recovery(before, own), turn
    else:
        assert _source(before, open_run) != "server", turn
        assert _cancel_index(own, open_run) == _first_end(own), turn
        started = [r.event.run_id for r in own if isinstance(r.event, RunStarted)]
        assert started[:1] == sent[:1], turn
        notices = [_steered_notice(record) for record in own]
        joined = [str(notice["turnId"]) for notice in notices if notice is not None]
        assert joined == sent[1:], turn


def _sent_now_turn(record: EventRecord) -> str | None:
    event = record.event
    if isinstance(event, Custom) and event.name == TURN_SENT_NOW:
        return str((_object(event.value) or {}).get("turnId"))
    return None


def _queue(records: list[EventRecord]) -> list[str]:
    # The user turns waiting behind the open run, in the order they start
    # (§5.1 rule 6); a send now does not change it.
    queue: list[str] = []
    for record in records:
        event = record.event
        value = _object(event.value) if isinstance(event, Custom) else None
        turn = str((value or {}).get("turnId"))
        if isinstance(event, Custom) and event.name == TURN_QUEUED:
            queue.append(turn)
        elif isinstance(event, Custom) and event.name == TURN_DEQUEUED:
            queue.remove(turn)
        elif isinstance(event, RunStarted) and event.run_id in queue:
            queue.remove(event.run_id)
    return queue


def _sent(records: list[EventRecord]) -> list[str]:
    # The queued turns a send now named (§7.5): every user turn from the head
    # of the queue through the turn its notice names.
    sent: list[str] = []
    for n, record in enumerate(records):
        turn = _sent_now_turn(record)
        if turn is not None:
            queue = _queue(records[:n])
            sent = queue[: queue.index(turn) + 1]
    waiting = _queue(records)
    return [turn for turn in sent if turn in waiting]


def _not_sendable(records: list[EventRecord], turn: str) -> bool:
    # §7.5: a queued intent or card answer, or a text turn behind one.
    queue = _queue(records)
    if turn not in queue:
        return False
    ahead = queue[: queue.index(turn) + 1]
    return any(_source(records, other) != "text" for other in ahead)


# The turn route a path names, by the source its turns get (§4.1).
_TURN_ROUTES = {"turns": "text", "intents": "intent", "answer": "card"}


def _turn_route(request: Request) -> str | None:
    if request.method != "POST":
        return None
    return _TURN_ROUTES.get(request.path.split("?", 1)[0].rsplit("/", 1)[-1])


def _meaning(request: Request, route: str) -> str:
    # §7.4: the meaning fields as RFC 8785 canonical JSON, an absent args
    # counting as {} and an absent maxSeconds as no duration at all.
    # pageContext is not one of them.
    sent = _object(_parse(_raw(request)))
    assert sent is not None
    fields: dict[str, Any] = {}
    if "maxSeconds" in sent:
        fields["maxSeconds"] = sent["maxSeconds"]
    if route == "text":
        return _jcs({**fields, "text": sent["text"]})
    if route == "intent":
        fields["intent"] = sent["intent"]
    else:
        card = request.path.split("?", 1)[0].split("/")[4]
        fields.update(cardId=card, action=sent["action"])
    return _jcs({**fields, "args": sent.get("args", {})})


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_turns_run_with_the_duration_they_get(path: Path) -> None:
    # §2.7: a turn runs with the duration its request names, shortened by the
    # app; with the app's duration when the request names none; otherwise
    # with turnDefaultSeconds. Its RUN_STARTED or turn_queued carries it.
    fixture = _load(path)
    limits = _limits(fixture)
    app = fixture.app.intents if fixture.app and fixture.app.intents else []
    chosen = {intent.name: intent.max_seconds for intent in app}
    longest = limits["turnMaxSeconds"]
    assert all(seconds is None or seconds <= longest for seconds in chosen.values())
    for exchange in _exchanges(fixture):
        events = [record.event for record in _parsed(exchange)]
        for event, after in pairwise([*events, None]):
            if not isinstance(event, RunStarted):
                continue
            info = event.metadata.tack_kit
            assert info.max_seconds <= longest, exchange.request.path
            # §2.7: the archive run of an idle conversation, the one whose
            # RUN_STARTED conversation_archived follows, has turnDefaultSeconds.
            archive = isinstance(after, Custom) and after.name == CONVERSATION_ARCHIVED
            if archive:
                assert isinstance(info, ServerSource), exchange.request.path
                assert info.max_seconds == limits["turnDefaultSeconds"]
        route = _turn_route(exchange.request)
        accepted = _object(exchange.response.body)
        if route is None or exchange.response.status != 202 or accepted is None:
            continue
        sent = _object(_parse(_raw(exchange.request)))
        assert sent is not None
        named = sent.get("maxSeconds")
        by_app = chosen.get(sent["intent"]) if route == "intent" else None
        given = [seconds for seconds in (named, by_app) if seconds is not None]
        expected = min(given) if given else limits["turnDefaultSeconds"]
        infos: list[RunInfo] = []
        for record in _parsed(exchange):
            event = record.event
            if isinstance(event, RunStarted) and event.run_id == accepted["turnId"]:
                infos.append(event.metadata.tack_kit)
            elif isinstance(event, Custom) and event.name == TURN_QUEUED:
                value = TurnQueuedValue.model_validate_json(json.dumps(event.value))
                if value.turn_id == accepted["turnId"]:
                    infos.append(value.info)
        assert [info.max_seconds for info in infos] == [expected], (
            f"{exchange.request.path}: {sent}"
        )


def _seeded_keys(log: _Log) -> dict[str, tuple[str, str | None]]:
    # The keys a seeded log already holds, with their route; the log does not
    # keep the meaning fields, so those are unknown.
    keys: dict[str, tuple[str, str | None]] = {}
    for record in log.records:
        event, info = record.event, None
        if isinstance(event, RunStarted):
            info = event.metadata.tack_kit
        elif isinstance(event, Custom) and event.name == TURN_QUEUED:
            info = TurnQueuedValue.model_validate_json(json.dumps(event.value)).info
        if isinstance(info, TextSource | IntentSource | CardSource):
            keys[info.client_turn_id] = (info.source, None)
    return keys


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_replays_follow_the_key_and_its_meaning(path: Path) -> None:
    # §7.4: a clientTurnId is unique per conversation across the three turn
    # routes. A new key is accepted with 202; a known one sent again on the
    # same route with the same meaning fields is a 200 replay; a known one
    # with another route or other meaning fields answers 409
    # idempotency_conflict.
    fixture = _load(path)
    limits = _limits(fixture)
    keys = {key: _seeded_keys(log) for key, log in _seed_logs(fixture).items()}
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        body = _object(response.body)
        if response.status == 201 and body is not None:
            keys[str(body["id"])] = {}
        route = _turn_route(request)
        conversation = _conversation_of(request)
        if route is None or conversation not in keys or not _has_body(request):
            continue
        model = _match(request)
        if model is None or model.request is None:
            continue
        if _breaks(_raw(request), model.request, limits) is not None:
            continue
        sent = _object(_parse(_raw(request)))
        assert sent is not None
        known = keys[conversation].get(str(sent["clientTurnId"]))
        meaning = _meaning(request, route)
        same = known is not None and known[0] == route and known[1] in (None, meaning)
        if response.status == 202:
            assert known is None, f"{request.path}: a known key is accepted again"
            keys[conversation][str(sent["clientTurnId"])] = (route, meaning)
        elif response.status == 200:
            assert same, f"{request.path}: a replay of another request"
        elif response.error == "idempotency_conflict":
            assert known is not None, f"{request.path}: the key is new"
            assert not (known[0] == route and known[1] == meaning), (
                f"{request.path}: the same request conflicts"
            )


_ENDED = {"succeeded", "cancelled", "failed"}


def _source(records: list[EventRecord], turn: str) -> str | None:
    # What started the turn: its RUN_STARTED, or the info of its turn_queued.
    for record in records:
        event = record.event
        if isinstance(event, RunStarted) and event.run_id == turn:
            return event.metadata.tack_kit.source
        value = _object(event.value) if isinstance(event, Custom) else None
        if (
            isinstance(event, Custom)
            and event.name == TURN_QUEUED
            and value is not None
            and value.get("turnId") == turn
        ):
            return str((_object(value.get("info")) or {}).get("source"))
    return None


def _not_cancellable(records: list[EventRecord], turn: str) -> bool:
    # §5.4 rule 12: a queued card answer, or a server-initiated turn that has
    # not ended, or a turn steered into one.
    status = _status(records, turn)
    source = _source(records, _host(records, turn) or turn)
    if status is None or status in _ENDED:
        return False
    return source == "server" or (source == "card" and status == "queued")


def _cancel_index(records: list[EventRecord], turn: str) -> int | None:
    # Where the turn's own cancel is: its RUN_FINISHED{cancelled}, or its
    # turn_dequeued{cancelled} (§5.4 rule 12).
    for n, record in enumerate(records):
        event = record.event
        if (
            isinstance(event, RunFinished)
            and event.run_id == turn
            and event.outcome.type == "cancelled"
        ):
            return n
        value = _object(event.value) if isinstance(event, Custom) else None
        if (
            isinstance(event, Custom)
            and event.name == TURN_DEQUEUED
            and value is not None
            and value.get("turnId") == turn
            and value.get("reason") == "cancelled"
        ):
            return n
    return None


def _first_end(records: list[EventRecord]) -> int:
    return next(
        (
            n
            for n, record in enumerate(records)
            if isinstance(record.event, RunFinished | RunError)
        ),
        len(records),
    )


def _writes_only_recovery(
    before: list[EventRecord], appended: list[EventRecord]
) -> bool:
    # §5.3 rule 11: a request that writes nothing of its own still writes the
    # recovery that is due. So it queues, dequeues and archives nothing, ends
    # the open run only with a recovery RUN_ERROR, and starts only a turn that
    # was waiting, or a held server run.
    waiting = _waiting(before)
    open_run = _open_run(before)
    started = False
    for record in appended:
        event = record.event
        if started and _steered_notice(record) is not None:
            # Sent turns join the run that recovery started (§7.5).
            continue
        started = started or isinstance(event, RunStarted)
        if isinstance(event, Custom) and event.name in (
            TURN_QUEUED,
            TURN_DEQUEUED,
            TURN_SENT_NOW,
            CONVERSATION_ARCHIVED,
        ):
            return False
        if isinstance(event, RunStarted) and not (
            event.run_id in waiting or isinstance(event.metadata.tack_kit, ServerSource)
        ):
            return False
        if isinstance(event, RunFinished | RunError) and open_run is not None:
            if not isinstance(event, RunError) or event.code not in _RECOVERY_CODES:
                return False
            open_run = None
    return True


def _open_run(records: list[EventRecord]) -> str | None:
    open_run: str | None = None
    for record in records:
        if isinstance(record.event, RunStarted):
            open_run = record.event.run_id
        elif isinstance(record.event, RunFinished | RunError):
            open_run = None
    return open_run


DEFAULT_LEASE_TTL_MS = 30_000
_RECOVERY_CODES = {"turn_lost", "turn_timeout"}


# The codes of §7.0 step 9 that a request gets only once the conversation's
# lookup has passed, so the request touches the conversation (§5.3 rule 11).
_LOOKED_UP = {
    "conversation_archived",
    "idempotency_conflict",
    "card_answered",
    "card_expired",
    "card_action_unknown",
    "intent_unknown",
    "invalid_args",
    "turn_not_cancellable",
    "turn_not_sendable",
    "turn_queue_full",
    "cursor_ahead",
}

# A 404 for a turn or a card comes from its path id (step 5) when the id is
# malformed, and from the route's own checks (step 9) when it is well formed.
_ITEM_NOT_FOUND = {"turn_not_found", "card_not_found"}

_ID_TYPE: TypeAdapter[str] = TypeAdapter(Id)


def _well_formed(segment: str) -> bool:
    try:
        _ID_TYPE.validate_python(segment)
    except ValidationError:
        return False
    return True


def _deadline(event: RunStarted) -> int:
    # §5.3 rule 11: the RUN_STARTED timestamp plus the run's own maxSeconds.
    return event.timestamp + event.metadata.tack_kit.max_seconds * 1000


def _touches(exchange: Exchange) -> bool:
    response = exchange.response
    if 200 <= response.status < 300 or response.error in _LOOKED_UP:
        return True
    if _conversation_of(exchange.request) is None:
        return False
    if response.error == "rate_limited":
        # The per-caller limit is checked last, after the lookup (step 9).
        return True
    if response.error in _ITEM_NOT_FOUND:
        # /conversations/{id}/turns/{turnId}/cancel, .../cards/{cardId}/answer
        segments = exchange.request.path.split("?", 1)[0].split("/")
        return _well_formed(segments[4])
    return False


def _ends_with_recovery(exchange: Exchange, open_run: str) -> bool:
    # Rule 11: cancel and archive come first. Only an archive or a cancel of
    # the open run ends that run itself, with RUN_FINISHED{cancelled}, and
    # then recovery writes no RUN_ERROR for it. Every other request that
    # touches the conversation ends it with recovery's RUN_ERROR.
    ends = [
        record.event
        for record in _parsed(exchange)
        if isinstance(record.event, RunFinished | RunError)
    ]
    if not ends:
        return False
    path = exchange.request.path.split("?", 1)[0]
    segments = path.split("/")
    ends_it_itself = exchange.response.status == 200 and (
        path.endswith("/archive")
        or (path.endswith("/cancel") and segments[4] == open_run)
    )
    first = ends[0]
    if not ends_it_itself:
        return isinstance(first, RunError) and first.code in _RECOVERY_CODES
    return (
        isinstance(first, RunFinished)
        and first.run_id == open_run
        and first.outcome.type == "cancelled"
        and not any(
            isinstance(end, RunError) and end.code in _RECOVERY_CODES for end in ends
        )
    )


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_recovery_names_the_first_cause(path: Path) -> None:
    # §5.3 rule 11: recovery writes turn_timeout when the run's deadline is
    # earlier than its lease's expiry, turn_lost otherwise, only once one of
    # them is due, and always on the next exchange that touches the
    # conversation then (§10). A seeded open run's lease, set by its last
    # record at the latest, expired before the first step and before its
    # deadline; an `idle` handler keeps its lease, a `dead` one never renews
    # the lease taken when its RUN_STARTED was written.
    fixture = _load(path)
    ttl = fixture.settings.lease_ttl_ms if fixture.settings else None
    if ttl is None:
        ttl = DEFAULT_LEASE_TTL_MS
    # Per conversation, the open run's id, deadline and lease expiry; None
    # when no handler mode was set before it started.
    open_runs: dict[str, tuple[str, int, float | None]] = {}
    for log in _seed_logs(fixture).values():
        run, deadline, last = None, 0, 0
        for record in log.records:
            last = record.event.timestamp
            if isinstance(record.event, RunStarted):
                run = record.event.run_id
                deadline = _deadline(record.event)
            elif isinstance(record.event, RunFinished | RunError):
                run = None
        if run is not None:
            expiry = last + ttl
            assert expiry <= fixture.clock, f"seeded {run}: lease not expired"
            assert expiry <= deadline, f"seeded {run}: deadline passed first"
            open_runs[log.conversation] = (run, deadline, expiry)
    now, mode = fixture.clock, None
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
        elif isinstance(step, HandlerStep):
            mode = step.handler
        else:
            exchange = step.exchange
            conversation = str(_conversation_of(exchange.request))
            run, deadline, expiry = open_runs.get(conversation, ("", math.inf, None))
            # Only a request that passes the lookup writes recovery, so one
            # refused before it appends nothing at all.
            assert _touches(exchange) or not exchange.appended, (
                f"{exchange.request.path} at {now}: written before the lookup"
            )
            if expiry is not None and (now >= expiry or now > deadline):
                assert not _touches(exchange) or _ends_with_recovery(exchange, run), (
                    f"{exchange.request.path} at {now}: due recovery is not written"
                )
            for record in _parsed(exchange):
                event = record.event
                if isinstance(event, RunStarted):
                    expiry = None if mode is None else math.inf
                    if mode == "dead":
                        expiry = now + ttl
                    deadline = _deadline(event)
                    open_runs[conversation] = (event.run_id, deadline, expiry)
                    continue
                if not isinstance(event, RunFinished | RunError):
                    continue
                _, deadline, expiry = open_runs.pop(conversation)
                if not isinstance(event, RunError) or event.code not in (
                    _RECOVERY_CODES
                ):
                    continue
                assert expiry is not None, "a recovered run needs a handler mode"
                assert now >= expiry or now > deadline, "recovery is not due"
                cause = "turn_timeout" if deadline < expiry else "turn_lost"
                assert event.code == cause, f"{conversation} at {now}"


def _waiting(records: list[EventRecord]) -> set[str]:
    # The user turns waiting behind the open run (§5.3): queued, and neither
    # started nor dequeued.
    waiting: set[str] = set()
    for record in records:
        event = record.event
        if isinstance(event, Custom) and event.name in (TURN_QUEUED, TURN_DEQUEUED):
            turn = str((_object(event.value) or {}).get("turnId"))
            if event.name == TURN_QUEUED:
                waiting.add(turn)
            else:
                waiting.discard(turn)
        elif isinstance(event, RunStarted):
            waiting.discard(event.run_id)
    return waiting


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_acceptance_comes_after_due_recovery(path: Path) -> None:
    # §5.3 rule 11: recovery that is due when a turn arrives is written before
    # the acceptance, and the queue is counted on the log after it (§7.4): a
    # turn is queued only while fewer than queuedTurnsMax wait, and
    # turn_queue_full answers only when that many wait.
    fixture = _load(path)
    limit = _limits(fixture)["queuedTurnsMax"]
    logs = _seed_logs(fixture)
    for exchange in _exchanges(fixture):
        response, body = exchange.response, _object(exchange.response.body)
        if response.status == 201 and body is not None:
            logs[str(body["id"])] = _Log(str(body["id"]), int(body["createdAt"]))
        conversation = _conversation_of(exchange.request)
        if conversation not in logs:
            continue
        log = logs[conversation]
        before = len(log.records)
        log.records.extend(_parsed(exchange))
        if response.error == "turn_queue_full":
            assert len(_waiting(log.records)) >= limit, exchange.request.path
        if body is None or body.get("created") is not True:
            continue
        turn = str(body["turnId"])
        first = next(
            n for n, record in enumerate(_records(exchange)) if turn in _ids_in(record)
        )
        for n, record in enumerate(log.records[before:]):
            if isinstance(record.event, RunError) and (
                record.event.code in _RECOVERY_CODES
            ):
                assert n < first, f"{exchange.request.path}: recovery comes first"
        assert len(_waiting(log.records[: before + first + 1])) <= limit


def _caller(fixture: HttpFixture, request: Request) -> str:
    callers = (fixture.app.callers if fixture.app else None) or {
        "tok-alice": "alice",
        "tok-bob": "bob",
    }
    token = str(_header(request.headers, "Authorization")).removeprefix("Bearer ")
    return callers[token]


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_orders_never_rest_on_a_minted_id(path: Path) -> None:
    # §10: a replay renames minted ids only by the order they first appear,
    # so the byte order of a minted id against another id is unknown. A
    # current or list expectation therefore never breaks a lastActiveAt tie
    # (§7.2) between a minted conversation and another one.
    fixture = _load(path)
    minted = set(fixture.ids)
    logs = _seed_logs(fixture)
    owners = {seed.conversation.id: seed.conversation for seed in fixture.seed}
    scopes = {key: value.scope for key, value in owners.items()}
    callers = {key: value.caller for key, value in owners.items()}
    archived = {key for key, value in owners.items() if value.archived}
    for exchange in _exchanges(fixture):
        request, body = exchange.request, _object(exchange.response.body)
        conversation = _conversation_of(request)
        if exchange.response.status == 201 and body is not None:
            created = str(body["id"])
            logs[created] = _Log(created, int(body["createdAt"]))
            scopes[created] = str(body["scope"])
            callers[created] = _caller(fixture, request)
        if conversation in logs:
            logs[conversation].records.extend(_parsed(exchange))
        if body is None or exchange.response.status >= 300:
            continue
        if (listed := _array(body.get("conversations"))) is not None:
            ordered = [cast("dict[str, Any]", item) for item in listed]
        elif request.path.split("?", 1)[0] == "/conversations/current":
            caller = _caller(fixture, request)
            ordered = [
                {"id": key, "lastActiveAt": _last_active_at(log)}
                for key, log in logs.items()
                if callers[key] == caller
                and scopes[key] == body["scope"]
                and key not in archived
                and not _archived(log)
            ]
        else:
            continue
        for first in ordered:
            for second in ordered:
                tied = first["lastActiveAt"] == second["lastActiveAt"]
                if first is not second and tied:
                    assert first["id"] not in minted, (request.path, first["id"])


def _archived(log: _Log) -> bool:
    return any(
        isinstance(record.event, Custom) and record.event.name == CONVERSATION_ARCHIVED
        for record in log.records
    )


@dataclass
class _Owned:
    log: _Log
    caller: str
    scope: str
    archived: bool

    def key(self) -> tuple[int, bytes]:
        # §7.2: by lastActiveAt, then by id compared byte by byte.
        return _last_active_at(self.log), self.log.conversation.encode()


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_lists_hold_what_the_caller_sees(path: Path) -> None:
    # §7.2: current is the caller's first non-archived conversation in the
    # scope, by lastActiveAt and then id, both descending. A list page holds
    # the caller's conversations in that order: in the scope, or in every
    # scope the scope check allows, archived or not as asked, after the last
    # conversation of the page its cursor came from. Only the last page has
    # no nextCursor.
    fixture = _load(path)
    denied = set((fixture.app.denied_scopes if fixture.app else None) or [])
    owned = {
        seed.conversation.id: _Owned(
            log,
            seed.conversation.caller,
            seed.conversation.scope,
            bool(seed.conversation.archived),
        )
        for seed, log in zip(fixture.seed, _seed_logs(fixture).values(), strict=True)
    }
    cursors: dict[str, tuple[int, bytes]] = {}
    for exchange in _exchanges(fixture):
        request, response = exchange.request, exchange.response
        body = _object(response.body)
        conversation = _conversation_of(request)
        if conversation in owned:
            owned[conversation].log.records.extend(_parsed(exchange))
        route = request.path.split("?", 1)[0]
        lists = route in ("/conversations", "/conversations/current")
        if not lists or not 200 <= response.status < 300 or body is None:
            continue
        caller = _caller(fixture, request)
        query = dict(parse_qsl(request.path.partition("?")[2]))
        ordered = sorted(
            (
                item
                for item in owned.values()
                if item.caller == caller
                and (item.archived or _archived(item.log))
                == (query.get("archived") == "true")
            ),
            key=_Owned.key,
            reverse=True,
        )
        if route == "/conversations/current" and response.status in (200, 201):
            scope = query.get("scope") or str((_object(request.body) or {})["scope"])
            first = [item for item in ordered if item.scope == scope][:1]
            if response.status == 201:
                assert not first, f"{route}: one exists in {scope}"
            else:
                assert [item.log.conversation for item in first] == [body["id"]]
        if response.status == 201:
            owned[str(body["id"])] = _Owned(
                _Log(str(body["id"]), int(body["createdAt"])),
                caller,
                str(body["scope"]),
                archived=False,
            )
        listed = _array(body.get("conversations"))
        if listed is None:
            continue
        scope = query.get("scope")
        expected = [
            item
            for item in ordered
            if item.scope == scope or (scope is None and item.scope not in denied)
        ]
        if "cursor" in query:
            last = cursors[query["cursor"]]
            expected = [item for item in expected if item.key() < last]
        ids = [item.log.conversation for item in expected]
        assert [item["id"] for item in listed] == ids[: len(listed)], request.path
        if "nextCursor" in body:
            last = (
                expected[len(listed) - 1].key()
                if listed
                else cursors.get(query.get("cursor", ""), (math.inf, b""))
            )
            cursors[str(body["nextCursor"])] = cast("tuple[int, bytes]", last)
        else:
            assert len(listed) == len(ids), f"{request.path}: a page is missing"


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_pages_hold_at_most_their_limit(path: Path) -> None:
    # §2.7 and §7.0: `limit` defaults to the route default (100 for events, 20
    # for conversations), a lowered maximum lowers that default, and a larger
    # limit is clamped to the maximum.
    fixture = _load(path)
    limits = _limits(fixture)
    for exchange in _exchanges(fixture):
        body = _object(exchange.response.body)
        if body is None:
            continue
        query = dict(parse_qsl(exchange.request.path.partition("?")[2]))
        for key, default, maximum in (
            ("events", 100, limits["eventsPageMax"]),
            ("conversations", 20, limits["conversationsPageMax"]),
        ):
            page = _array(body.get(key))
            if page is None:
                continue
            limit = min(int(query.get("limit", min(default, maximum))), maximum)
            assert len(page) <= limit, exchange.request.path


def _es_number(value: float) -> str:
    # The number form of RFC 8785 §3.2.2.3, ECMAScript's Number::toString:
    # the shortest digits that read back as the same double, which repr
    # gives, placed as ECMAScript places them.
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, _, exponent = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    spelled = whole + fraction
    digits = spelled.lstrip("0")
    point = len(whole) + int(exponent or 0) - (len(spelled) - len(digits))
    digits = digits.rstrip("0")
    if len(digits) <= point <= 21:
        return sign + digits + "0" * (point - len(digits))
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * -point + digits
    tail = "." + digits[1:] if len(digits) > 1 else ""
    return f"{sign}{digits[0]}{tail}e{'+' if point > 0 else '-'}{abs(point - 1)}"


def _jcs(value: Any) -> str:
    # RFC 8785: keys sorted by UTF-16 code units, no whitespace, and every
    # number read as a double (§7.4 compares the parsed values).
    if (members := _object(value)) is not None:
        keys = sorted(members, key=lambda key: key.encode("utf-16-be"))
        return "{" + ",".join(f"{_jcs(key)}:{_jcs(members[key])}" for key in keys) + "}"
    if (items := _array(value)) is not None:
        return "[" + ",".join(_jcs(item) for item in items) + "]"
    if isinstance(value, int | float) and not isinstance(value, bool):
        return _es_number(float(value))
    return json.dumps(value, ensure_ascii=False)


@pytest.mark.parametrize(
    ("content_type", "expected"),
    [
        ("application/json", True),
        ("APPLICATION/JSON; Charset=UTF-8", True),
        ('application/json;charset="utf-8"', True),
        ('application/json; charset="utf\\-8"', True),
        ("application/json;", True),
        ("application/json; ; charset=utf-8", True),
        ('application/json; charset="utf-8', False),
        ('application/json; "charset"=utf-8', False),
        ("application/json; charset = utf-8", False),
        ("application/json; charset=latin-1", False),
        ("application/json; charset=utf-8; v=1", False),
        ("application/json; charset", False),
        ("application/problem+json", False),
    ],
)
def test_media_type_is_json_parses_as_rfc_9110(
    content_type: str, expected: bool
) -> None:
    assert media_type_is_json(content_type) is expected


def test_jcs_sorts_keys_and_keeps_true_apart_from_one() -> None:
    assert _jcs({"b": [1, True], "a": {"d": "x", "c": None}}) == (
        '{"a":{"c":null,"d":"x"},"b":[1,true]}'
    )
    assert _jcs({"short": 1}) != _jcs({"short": True})


def test_jcs_writes_numbers_as_rfc_8785_does() -> None:
    # The ECMAScript forms RFC 8785 §3.2.2.3 asks for. A request may put a
    # fraction in opaque JSON (§2.2), so a check must be able to read one.
    samples = [
        (0.0, "0"),
        (-0.0, "0"),
        (1.0, "1"),
        (1.5, "1.5"),
        (-1.5, "-1.5"),
        (0.001, "0.001"),
        (1e-6, "0.000001"),
        (1e-7, "1e-7"),
        (1e20, "100000000000000000000"),
        (1e21, "1e+21"),
        (9007199254740992.0, "9007199254740992"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (5e-324, "5e-324"),
        (333333333.3333333, "333333333.3333333"),
        (123456.789, "123456.789"),
    ]
    for value, written in samples:
        assert _jcs(value) == written, written
    assert _jcs(5) == _jcs(5.0)
    assert _jcs(9007199254740993) == _jcs(9007199254740992)
    assert json_size({"n": 1.5}) == len('{"n":1.5}')


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_intent_labels_follow_the_capabilities(path: Path) -> None:
    # §4.1: an accepted intent's label is that of the first capability listed
    # for the caller and the scope whose intent and canonical args (§7.4)
    # match, an absent args counting as {}; else of the first with the same
    # intent; else there is none. Its RUN_STARTED or turn_queued carries it.
    fixture = _load(path)
    listed = (fixture.app.capabilities if fixture.app else None) or {}
    scopes = {seed.conversation.id: seed.conversation.scope for seed in fixture.seed}
    for exchange in _exchanges(fixture):
        request, body = exchange.request, _object(exchange.response.body)
        if exchange.response.status == 201 and body is not None:
            scopes[str(body["id"])] = str(body["scope"])
        if not request.path.endswith("/intents") or body is None:
            continue
        if body.get("created") is not True:
            continue
        sent = _object(_parse(_raw(request)))
        assert sent is not None
        scope = scopes[str(_conversation_of(request))]
        offered = listed.get(scope, {}).get(_caller(fixture, request), [])
        same = [item for item in offered if item.intent == sent["intent"]]
        args = _jcs(sent.get("args", {}))
        exact = [item for item in same if _jcs(item.args or {}) == args]
        label = next((item.label for item in exact + same), None)
        infos = [
            _run_info(record.event, str(body["turnId"])) for record in _parsed(exchange)
        ]
        found = [info for info in infos if info is not None]
        assert found, request.path
        for info in found:
            assert isinstance(info, IntentSource), request.path
            assert info.label == label, (request.path, info.client_turn_id)


def _run_info(event: Any, turn: str) -> Any:
    # The RunInfo a RUN_STARTED or a turn_queued gives the turn, if it names it.
    if isinstance(event, RunStarted) and event.run_id == turn:
        return event.metadata.tack_kit
    if isinstance(event, Custom) and event.name == TURN_QUEUED:
        value = TurnQueuedValue.model_validate_json(json.dumps(event.value))
        return value.info if value.turn_id == turn else None
    return None


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_settings_stay_within_the_contract(path: Path) -> None:
    # §2.7: a limit stays positive and is never raised, except the run
    # durations: turnMaxSeconds up to 86 400 s, and the other two up to it.
    fixture = _load(path)
    settings = fixture.settings
    limits = _limits(fixture)
    durations = {"turnMaxSeconds", "turnDefaultSeconds", "turnRequestMaxSeconds"}
    for key, value in ((settings.limits if settings else None) or {}).items():
        assert value > 0, key
        if key not in durations:
            assert value <= DEFAULT_LIMITS.get(key, value), f"{key} is raised"
    assert limits["turnMaxSeconds"] <= TURN_SECONDS_MAX
    for key in ("turnDefaultSeconds", "turnRequestMaxSeconds"):
        assert limits.get(key, 1) <= limits["turnMaxSeconds"], key
    if settings is not None and settings.lease_ttl_ms is not None:
        assert settings.lease_ttl_ms > 0


def test_stream_body_matches_without_retry_and_comments() -> None:
    # §10: a server's stream matches a fixture's bodyText once its optional
    # leading retry line and its comment lines are removed.
    fixture = _load(FIXTURES_DIR / "http/events-and-stream.json")
    texts = [
        exchange.response.body_text
        for exchange in _exchanges(fixture)
        if exchange.response.body_text is not None
    ]
    framed = next(text for text in texts if text)
    keepalive = framed.replace("\n\nid: ", "\n\n: keepalive\n\nid: ", 1)

    assert keepalive != framed
    assert _stream_frames("retry: 3000\n\n" + keepalive) == framed
    assert _stream_frames("retry: 3000\n\n") == ""
    assert list(_frames("retry: 3000\n\n: keepalive\n\n")) == []


@pytest.mark.parametrize("path", _by_name(HTTP_FILES))
def test_http_fixture_ids_are_listed_in_order_of_first_appearance(path: Path) -> None:
    # §10: a replay renames the server's ids to `ids` in the order they first
    # appear, exchange by exchange, in the appended records and then the body.
    # Ids other than conversation ids live within their conversation (§2.9
    # rule 4), so a seed's ids are known only there.
    fixture = _load(path)
    conversations = {seed.conversation.id for seed in fixture.seed}
    seeded = {
        log.conversation: set(
            _ids_in([json.loads(r.model_dump_json()) for r in log.records])
        )
        for log in _seed_logs(fixture).values()
    }
    minted: list[str] = []
    for exchange in _exchanges(fixture):
        known = conversations | seeded.get(
            str(_conversation_of(exchange.request)), set()
        )
        body = exchange.response.body
        used = list(_ids_in(_records(exchange)))
        if isinstance(body, dict):
            used += _ids_in([body])
        for value in used:
            if value not in known and value not in minted:
                minted.append(value)

    assert minted == fixture.ids
    # §2.3: `current` names a route, so no conversation has it as its id.
    assert "current" not in conversations | set(fixture.ids)


_ID_KEYS = {"id", "turnId", "runId", "threadId", "messageId", "toolCallId", "cardId"}
# App names, not ids the server mints.
_APP_KEYS = {"actions", "capabilities", "limits"}


def _ids_in(values: Any) -> Iterator[str]:
    for key, value in (_object(values) or {}).items():
        if key in _APP_KEYS:
            continue
        if key in _ID_KEYS and isinstance(value, str):
            yield value
        else:
            yield from _ids_in(value)
    for value in _array(values) or []:
        yield from _ids_in(value)


# Boundaries of §2.5 and §2.7 -----------------------------------------------------


def _turn_bodies(path: Path) -> Iterator[tuple[int, Any]]:
    for exchange in _exchanges(_load(path)):
        request = exchange.request
        if request.path.endswith("/turns") and _has_body(request):
            try:
                yield exchange.response.status, _parse(_raw(request))
            except _BrokenError:
                continue


def test_body_rules_cases_sit_on_the_limits() -> None:
    cases = list(_turn_bodies(FIXTURES_DIR / "http/body-rules.json"))
    depths = [
        (status, depth(body)) for status, body in cases if "Depth" in body["text"]
    ]
    sizes = [
        (status, json_size(body["pageContext"]))
        for status, body in cases
        if isinstance(body.get("pageContext"), dict) and "note" in body["pageContext"]
    ]

    newlines = [
        (status, json_size(body["pageContext"]))
        for status, body in cases
        if "\n" in str((_object(body.get("pageContext")) or {}).get("note"))
    ]

    assert depths == [(202, 32), (422, 33)]
    assert sizes == [(202, 16384), (422, 16385)] * 2 + [
        (202, 16384),
        (202, 16384),
        (422, 16385),
    ]
    # §2.5: a control character with a short escape counts as those two bytes.
    assert newlines == [(202, 16384), (422, 16385)]


def test_limits_cases_sit_on_the_lowered_limits() -> None:
    cases = list(_turn_bodies(FIXTURES_DIR / "http/limits.json"))

    assert [(status, len(body["text"])) for status, body in cases[:2]] == [
        (202, 10),
        (422, 11),
    ]
    assert [(status, json_size(body["pageContext"])) for status, body in cases[2:]] == [
        (202, 16),
        (422, 17),
    ]


def test_json_size_counts_compact_utf8_bytes() -> None:
    samples: list[Any] = [
        {"a": [1, True, None, "x\n" + chr(0xE9) + chr(0x1F600) + "/\t"]},
        {"k": "abcdefgh"},
        [],
        {"e": {}},
    ]
    for value in samples:
        assert json_size(value) == len(_compact(value).encode())


def test_create_window_retry_after_counts_from_created_at() -> None:
    # §2.7: a conversation counts while less than 60 000 ms have passed since
    # its createdAt; Retry-After is the seconds, rounded up, until one leaves.
    fixture = _load(FIXTURES_DIR / "http/create-window.json")
    callers = {"Bearer tok-alice": "alice", "Bearer tok-bob": "bob"}
    limit = _limits(fixture)["conversationsCreatePerMinute"]
    created: dict[str, dict[str, int]] = {"alice": {}, "bob": {}}
    now = fixture.clock
    for step in fixture.steps:
        if isinstance(step, ClockStep):
            now = step.clock
            continue
        if not isinstance(step, ExchangeStep):
            continue
        request, response = step.exchange.request, step.exchange.response
        caller = callers[str(_header(request.headers, "Authorization"))]
        counted = sorted(at for at in created[caller].values() if now - at < 60_000)
        body = _object(response.body)
        if response.status == 201:
            assert body is not None
            assert len(counted) < limit
            created[caller][str(body["id"])] = int(body["createdAt"])
        elif response.error == "rate_limited":
            assert len(counted) >= limit
            wait = counted[len(counted) - limit] + 60_000 - now
            assert _header(response.headers, "Retry-After") == str(-(-wait // 1000))
