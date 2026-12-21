# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
import unittest

from tasks import Tasks


class TaskList(unittest.TestCase):
    def test_complete(self):
        api = Tasks()
        self.assertEqual((201, {"id": 1, "title": "Read", "completed": False}), api.create("Read"))
        self.assertEqual((200, {"id": 1, "title": "Read", "completed": True}), api.complete(1))
