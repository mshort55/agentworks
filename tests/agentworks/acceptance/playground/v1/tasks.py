"""In-memory task API. Return HTTP status and JSON-compatible body."""

from typing import TypedDict


class Row(TypedDict):
    id: int
    title: str
    completed: bool


class Tasks:
    def __init__(self) -> None:
        self.rows: dict[int, Row] = {}

    def create(self, title: str) -> tuple[int, Row]:
        key = len(self.rows) + 1
        self.rows[key] = {"id": key, "title": title, "completed": False}
        return 201, self.rows[key]

    def complete(self, key: int) -> tuple[int, Row]:
        self.rows[key]["completed"] = True
        return 200, self.rows[key]
