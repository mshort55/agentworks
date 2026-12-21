# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""In-memory task API. Return HTTP status and JSON-compatible body."""


class Tasks:
    def __init__(self):
        self.rows = {}

    def create(self, title):
        key = len(self.rows) + 1
        self.rows[key] = {"id": key, "title": title, "completed": False}
        return 201, self.rows[key]

    def complete(self, key):
        self.rows[key]["completed"] = True
        return 200, self.rows[key]
