"""Shared types for the self-contained automation and its service doubles."""

import json
from typing import Any, TypeGuard, cast

# Open JSON objects exchanged with services and persisted by stage. Each
# operation interprets its own fields, which can vary by runtime version.
type JsonObject = dict[str, Any]


def load_record(data: bytes | str | None) -> JsonObject:
    if data is None:
        raise ValueError("Missing private repository record")
    value = json.loads(data)
    if not is_object(value):
        raise ValueError("Invalid private repository record")
    return value


def is_object(value: object) -> TypeGuard[JsonObject]:
    return isinstance(value, dict)


def is_rows(value: object) -> TypeGuard[list[JsonObject]]:
    return isinstance(value, list) and all(is_object(item) for item in cast(list[object], value))
