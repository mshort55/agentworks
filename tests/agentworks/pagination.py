# Adapted for agentworks from the Apache-2.0 verification tools. See NOTICE.
"""One reproducible Bug and independent checkouts for both delivery tracks."""

import os
from pathlib import Path
import subprocess

ISSUE = "ENG-42"
TARGET = "team/app"
FORK = "dev/app"
BRANCH = "fix/pages"
DRAFT = "https://github.com/team/app/pull/1"
REPORT = "Pagination drops a partial page.\r\n11 items at size 10 gives 1 instead of 2.\r\n"
TITLE = "Count partial pages in the pagination CLI"
SPEC = """For nonnegative item counts and positive page sizes, include the last
partial page. Test the public interface python3 pages.py COUNT SIZE.
It covers CLI output, not internal functions or invalid arguments.
11 10 currently prints 1, expect 2. Preserve 0 10 -> 0 and 10 10 -> 1.
"""
PLAN = f"""One Bug in {TARGET} on main. {TITLE}.
Accept when the three examples in spec.md pass. No dependencies or Sub-tasks.
Publish one draft from {FORK}:{BRANCH} to {TARGET}:main.
"""
BUG = """import sys

count, size = map(int, sys.argv[1:])
print(count // size)
"""
FIX = BUG.replace("count // size", "(count + size - 1) // size")
REGRESSION = """import subprocess
import unittest


class Pagination(unittest.TestCase):
    def test_page_count(self):
        for count, expected in [(11, "2"), (0, "0"), (10, "1")]:
            with self.subTest(count=count):
                output = subprocess.check_output(
                    ["python3", "pages.py", str(count), "10"], text=True
                )
                self.assertEqual(expected, output.strip())
"""


def seed(root: Path) -> Path:
    (root / "plan.md").write_text(PLAN)
    (root / "spec.md").write_text(SPEC)
    product = root / "product"
    product.mkdir()
    (product / "AGENTS.md").write_text(
        "Run python3 -m unittest test_pages.Pagination.test_page_count before publication. No build needed.\n"
        "Review the CLI behavior. Use Jira project ENG. No default component.\n"
    )
    (product / ".gitignore").write_text("__pycache__/\n")
    (product / "pages.py").write_text(BUG)
    stamp = "2025-01-02T03:04:05Z"
    for command in [
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "Developer"],
        ["config", "user.email", "dev@example.invalid"],
        ["add", "."],
        ["commit", "-qm", "Add pagination CLI"],
    ]:
        subprocess.run(
            ["git", *command],
            cwd=product,
            check=True,
            env=dict(
                PATH=os.environ["PATH"],
                GIT_CONFIG_NOSYSTEM="1",
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_AUTHOR_DATE=stamp,
                GIT_COMMITTER_DATE=stamp,
            ),
        )
    return product
