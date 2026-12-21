import unittest

from tasks import Tasks


class TaskList(unittest.TestCase):
    def test_complete(self) -> None:
        api = Tasks()
        self.assertEqual((201, {"id": 1, "title": "Read", "completed": False}), api.create("Read"))
        self.assertEqual((200, {"id": 1, "title": "Read", "completed": True}), api.complete(1))
