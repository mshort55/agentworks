"""Shared types for the self-contained automation and its service doubles."""

import json
from typing import Any, TypedDict, TypeGuard, cast

# Open JSON objects exchanged with services and persisted by stage. Each
# operation interprets its own fields, which can vary by runtime version.
type JsonObject = dict[str, Any]


class ImageConfig(TypedDict):
    inputs: dict[str, str]
    image: str


class Config(ImageConfig):
    jira_site: str
    jira_email: str
    owner: str
    owner_id: int
    repository_id: int
    branch: str
    gateway: str
    gateway_id: str
    endpoint: str
    issuer: str
    audience: str
    client_id: str
    workspace: str
    workspace_id: str
    denied_workspace_id: str
    workspace_mode: str
    workspace_version: int
    sandbox: str
    project: str | None
    tools: dict[str, str]
    denied_workspace: str
    principal: str
    policy: str
    cli_version: str
    codex: str
    target: str
    installation: str
    providers: dict[str, dict[str, str | int]]


class Destination(TypedDict):
    transfer_domain: str
    push_target: str
    base: str
    project: str
    site: str
    signing_required: bool
    signer: str | None
    visibility: str
    security_level: str
    source_id: int
    push_id: int
    selection: str


class Inventory(TypedDict):
    skills: list[str]
    matt: str
    files: dict[str, str]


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
