"""Scripted changes against the actual v1 fixture, used only in disposable checkouts."""

import subprocess
from pathlib import Path

CHANGES = {
    "guided-api": (
        """    def test_blank(self):
        api = Tasks()
        self.assertEqual((400, {}), api.create(" "))
        self.assertEqual({}, api.rows)
""",
        "        key = len(self.rows) + 1",
        "        if not title.strip():\n            return 400, {}\n",
        "400",
    ),
    "automated-api": (
        """    def test_missing(self):
        self.assertEqual((404, {}), Tasks().complete(9))
""",
        '        self.rows[key]["completed"] = True',
        "        if key not in self.rows:\n            return 404, {}\n",
        "KeyError: 9",
    ),
    "guided-ui": (
        'assert.equal(render([]), "No tasks")\n',
        "  return tasks.map",
        '  if (!tasks.length) return "No tasks"\n',
        "No tasks",
    ),
    "automated-ui": (
        """assert.equal(render([{title:"Read", completed:true}, {title:"Write"}], "active"), "Write")
""",
        "  return tasks.map",
        '  if (filter === "active") tasks = tasks.filter(task => !task.completed)\n',
        "Read",
    ),
}


def repair(root: Path, scenario: str) -> dict[str, object]:
    ui = scenario.endswith("-ui")
    source = root / ("ui.mjs" if ui else "tasks.py")
    tests = root / ("test_ui.mjs" if ui else "test_tasks.py")
    test, needle, before, error = CHANGES[scenario]
    tests.write_text(tests.read_text() + "\n" + test)
    cmd = (
        ["node", "test_ui.mjs"]
        if ui
        else [
            "python3",
            "-B",
            "-m",
            "unittest",
            "test_tasks.TaskList." + ("test_blank" if scenario == "guided-api" else "test_missing"),
        ]
    )

    def check() -> subprocess.CompletedProcess[str]:
        return subprocess.run(cmd, cwd=root, text=True, capture_output=True)

    red = check()
    assert red.returncode == 1 and error in red.stderr
    source.write_text(source.read_text().replace(needle, before + needle))
    green = check()
    assert green.returncode == 0
    return dict(command=cmd, red=red.returncode, failure=error, green=green.returncode)
