# Fast feedback during development

Run from the repository root. Use the default when the impact of an edit is unclear.

```sh
uv run pytest --collect-only -q
uv run pytest
uv run pytest -k receipt
uv run pytest tests/unit
uv run pytest tests/fast/test_jira.py tests/unit/test_assignment.py
uv run pytest 'tests/fast/test_dependencies.py::test_dispatch_once_after_both_merges[data-first-None]'
uv run pytest tests/connected -k lost_reply
uv run pytest tests/connected/test_verification.py tests/connected/test_ci.py
uv run pytest tests/unit tests/fast tests/connected
```

The default runs synchronously in `tests/unit` and `tests/fast`, including
from subdirectories. A missing or redirected directory stops default
collection. Explicit paths override that selection. Review new cases for deterministic setup, imports
and nested commands before adding them to either directory. Keep expensive
workflows, infrastructure services, private inputs, live operations and real
models outside these directories. Selecting a test grants no authority to use
any of them. Use the verifier for acceptance checks and their evidence.
See [verification evidence](verification.md) for required checks and release rehearsals.

Select `tests/connected` explicitly for deterministic workflows that start
a local checkout and coordinate several components across a transition.
Use the last command above to run all three reviewed directories together.

## Choosing a check

| Change | Check | Scope | Dependencies | What to inspect |
| --- | --- | --- | --- | --- |
| Receipt validation | `test_receipt.py` | Unit | In-memory examples | An active receipt matches until one required field changes. |
| [Submission retry](testing/lost-reply.md) | `test_submission.py` | Focused integration | Plan file, CLI submission, synthetic GitHub API or local SQLite | Matching records return the original link. Conflicts stop with no link. Neither attempts a write. |
| Prerequisite release | `test_dependencies.py` | Focused integration | Portfolio, in-memory Actions records, simulated PRs and gateway | Each first merge leaves UI unclaimed. Both merges allow one claimed dispatch, including after replays. |
| [Jira assignment](testing/assignment.md) | `test_jira.py`, `test_assignment.py` | Focused integration and unit | MCP gate, local stdio process, worker results | Count create and update attempts, confirm the saved assignee and check which results queue implementation. |
| Local lifecycle and Automated delivery | `tests/connected` | Connected workflow | Disposable checkout, independent CLI processes, Git, SQLite, synthetic workers and notifications | Check restart and isolation, count writes and worker starts, and compare saved claims with observed effects. |
| Verification scope and CI inputs | `tests/fast/test_verification.py`, `tests/fast/test_ci.py` | Focused integration | Disposable Git checkout, verifier or CI command | Check collection gaps, rejected plans, group previews and quarantine requirements. |
| Verification and CI outcomes | `tests/connected/test_verification.py`, `tests/connected/test_ci.py` | Connected workflow | Separate collection and execution processes, private proof, synthetic revisions | Compare selections with completed cases, check retries and release decisions, and verify skip and quarantine handling across runs. |
| Discovery or fixtures | `test_collection.py`, `test_isolation.py`, `test_installations.py` | Focused integration | Child pytest, disposable files, synthetic readiness | Only reviewed examples appear by default. Separate copies preserve isolation through failed setup, retry, expiry and changed inputs. |

Measure cost separately with `uv run pytest --durations=0 -vv`. Compare case
time with advisory targets of 10 ms per unit and 1 s per focused integration.
Time the entire command to include startup in the wait after an edit. See
[performance measurements](performance.md) for interpreting individual runs.

Each default and connected case has a private home and temporary directory.
Use `tmp_path` for writable files. Tests still share a process and source checkout. The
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

## Verification schedule

After each edit, run the relevant selection above. Use the default suite
when impact is unclear. Collect any background result before reporting and
repeat affected checks after later edits. For an optional local check run
`.githooks/pre-commit` or use `git -c core.hooksPath=.githooks commit` for
one commit if you have no other hooks. The hook checks the working tree
including unstaged changes. It targets 60 seconds and allows `--no-verify`.

The [workflow](../.github/workflows/lint.yml) runs on every pull request,
pushes to main and nightly at 03:23 UTC on main as the default branch.
Require `lint`, `tests` and `connected` in branch protection. Lint covers
Ruff, formatting, strict Pyright and import scope. The `tests` job checks
`tests/unit` and `tests/fast`. The `connected` job checks `tests/connected`.
Both jobs require fresh complete passes on the checked-out commit.
When testing these jobs themselves, run nested commands in disposable
checkouts containing only synthetic cases so they cannot select the
outer suite again.

Nightly jobs run independently. Preview exact commands from the checkout
root with `uv run --locked python -m tools.ci simulations --preview`.
Replace `simulations` with any group below, `tests`, `connected` or `lint`. Omit
`--preview` only in a trusted, clean disposable checkout with synthetic
inputs and the necessary Linux tools.

| Nightly group | Evidence |
| --- | --- |
| `compatibility` | Public imports, synthetic pins, helpers, routing, selection and verifier behavior |
| `simulations` | Registered staged delivery regressions with simulated services |
| `installation`, `activation` | Installer upgrade and interruption in private homes with a synthetic Codex plugin client |
| `github` | Actual gh client against the local substitute |
| `worker` | Git transfer, interruption and publication roles with loopback services and a bare remote |
| `quarantine` | Separate verdicts for tracked unreliable checks |

The `activation` job uses the same file-backed plugin substitute as
`installation`. Direct Invoke runs of the interrupted activation case
still require the real Codex client with local plugin support.

Before `simulations`, `activation`, `github` and `worker`, the nightly
[isolation check](../.github/prepare-isolation.sh) requires both
`unshare -nr` and `unshare -Urn` to map the user and create a network
with only loopback. If UID mapping fails with Ubuntu’s AppArmor restriction
enabled, the scheduled job on main can add a temporary `userns` profile for
`/usr/bin/unshare`. This applies to every invocation of that executable on
the disposable GitHub-hosted VM. Only the system profile loader runs under
`sudo`. Both probes must then pass before the checks start.

Missing tools or denied network namespaces leave affected jobs unmet.
The hosted runner lacks the reviewed Jira adapter, offline Codex setup
and pinned OpenShell worker. Treat these, full end-to-end delivery and any
new unreviewed groups as unverified. Keep private inputs, acceptance
dispatch, real inference and hosted provider operations outside routine CI.
Review nested commands, isolation, timing and repeatability before adding
an exact selection to [tools/ci.py](../tools/ci.py). The workflow selects
groups. Only reviewed unit and fast tests enter default discovery.
Keep connected workflows in the required group when moving them out of
the default. Preserve coverage on pull requests, nightly runs and release plans.

### Merge and release decisions

Record the following in the pull request and repeat on changed inputs.

- The implementer records the tested commit, affected deeper checks, actual
  results, substitutions, skipped or blocked cases and links to safe evidence.
- An independent reviewer checks the selection, changes to assertions,
  exclusions, lost coverage (including changed lines and branches) and
  outstanding nightly failures. Record their conclusion and rationale.
  Unrelated failures can remain open with evidence of independence.
- Keep the first failure visible through diagnostic retries. Investigate
  failures promptly. The tool maintainers own CI, the runner and performance
  reports. The capability maintainer owns the affected tests. Report
  [resource costs and advisory budgets](performance.md) before enforcing any
  stable suite target. Record each exception with reason, owner, retained
  coverage and removal condition.

Use ordinary CI log retention for routine results. Before release, resolve
all relevant failures and run the [release rehearsal](verification.md#release-rehearsal)
on the exact clean commit. Repeat lint and applicable deeper checks. Include
all three required directories, separate release cases, dependencies, reviewed
inputs and every required provider or model obligation in the review.
A missing result or unresolved live requirement blocks release. Retain
the plan, private proof, original failures, diagnostics and independent
review together in restricted release storage beyond CI expiry.

### Temporary quarantine

First demonstrate equivalent protection to an independent reviewer for
any critical behavior. Keep that protection in the required selection.
Move the affected synthetic test into its own file in `tests/quarantine/`
and add a matching entry to [registry.toml](../tests/quarantine/registry.toml).
Use public names and an exact replacement test from the `tests` job
without parameter suffixes.

```toml
["test_example.py"]
owner = "Installer maintainers"
reason = "Race in fixture teardown"
remove_when = "Teardown fixed and clean repeated trials reviewed"
replacement = "tests/fast/test_installations.py::test_example"
```

The example is illustrative. PR verification checks ownership, reason,
removal condition and presence of the replacement in passing results.
Equivalence requires review. The nightly quarantine job reports each
failure separately from required checks. Restore the test and remove
its entry when the condition is met.
