# Fast feedback during development

Run from the repository root. Use the default when the impact of an edit is unclear.

```sh
uv run pytest --collect-only -q
uv run pytest
uv run pytest -k receipt
uv run pytest tests/unit
uv run pytest tests/fast/test_jira.py tests/unit/test_assignment.py
uv run pytest 'tests/fast/test_dependencies.py::test_dispatch_once_after_both_merges[data-first]'
```

The default runs synchronously in `tests/unit` and `tests/fast`, including
from subdirectories. A missing or redirected directory stops default
collection. Explicit paths override that selection. Review new cases for deterministic setup, imports
and nested commands before adding them to either directory. Keep expensive
workflows, infrastructure services, private inputs, live operations and real
models outside these directories. Selecting a test grants no authority to use
any of them. Use the verifier for acceptance checks and their evidence.
See [verification evidence](verification.md) for required checks and release rehearsals.

## Choosing a check

| Change | Check | Scope | Dependencies | What to inspect |
| --- | --- | --- | --- | --- |
| Receipt validation | `test_receipt.py` | Unit | In-memory examples | An active receipt matches until one required field changes. |
| [Submission retry](testing/lost-reply.md) | `test_submission.py` | Focused integration | Plan file, CLI submission, synthetic GitHub API or local SQLite | Matching records return the original link. Conflicts stop with no link. Neither attempts a write. |
| Prerequisite release | `test_dependencies.py` | Focused integration | Portfolio, in-memory Actions records, simulated PRs and gateway | Each first merge leaves UI unclaimed. Both merges allow one claimed dispatch, including after replays. |
| [Jira assignment](testing/assignment.md) | `test_jira.py`, `test_assignment.py` | Focused integration and unit | MCP gate, local stdio process, worker results | Count create and update attempts, confirm the saved assignee and check which results queue implementation. |
| Discovery or fixtures | `test_collection.py`, `test_isolation.py`, `test_installations.py` | Focused integration | Child pytest, disposable files, synthetic readiness | Only reviewed examples appear by default. Separate copies preserve isolation through failed setup, retry, expiry and changed inputs. |

Measure cost separately with `uv run pytest --durations=0 -vv`. Compare case
time with advisory targets of 10 ms per unit and 1 s per focused integration.
Time the entire command to include startup in the wait after an edit. See
[performance measurements](performance.md) for interpreting individual runs.

Each default case has a private home and temporary directory. Use `tmp_path`
for writable files. Tests still share a process and source checkout. The
delivery fixture copies a ready installation into each requested home. It
checks staged files and synthetic environment values before reuse and expires
the template after 30 minutes or a clock reversal. The cache tests emit
`cache_hit` and `cache_miss` per case. A failed build counts as a miss. Reuse
saves setup only. Inspect each verdict, including failures and skips.

## Line and branch coverage

From the repository root, choose the base revision and pass the usual pytest
selection. Omit the selection for the fast suite.

```sh
uv run --locked python -m tools.test_coverage HEAD tests/fast/test_jira.py tests/unit/test_assignment.py
```

Use `HEAD` for local edits or the merge base for a branch. The report compares
first-party Python in `automation`, `tools`, `skills` and both CLI scripts
against that tree. It includes staged, unstaged and nonignored new files.
Deleted lines have no result. A changed branch counts each exit from a changed
decision line. Missing pairs show source and destination line numbers. A
negative destination denotes an exit from the enclosing code.

Only Python executed in the pytest process during collection and testing
counts. Earlier imports, subprocesses and the reporting code outside that
window can appear uncovered. The command preserves pytest's exit status
and sets no coverage threshold. Measure timing without instrumentation.

## Remaining coverage

Retain the staged delivery checks in `tests/agentworks`. The conflicting
receipt case in `test_factory.py` also reads status through the installed CLI.
The release case in `test_parallel.py` covers manual resumption. Concurrent
assignment in `test_roles.py` checks continued work and issue reuse. Fast
checks leave restart, actual worker starts, changes after Jira's final read,
provider permissions and hosted behavior unverified.
