# Regression coverage before migration

At `333ec39`, **117 of 329 regression definitions lack a route through the reviewed
selectors**. Close the seven gaps below first. For a measured reduction in setup
cost, start with the Jira assignment pair. Keep every existing check until a
comparison shows equivalent protection on the same candidate.

- [Regression inventory](regressions.csv) lists each definition once with the
  assertion to preserve, proposed minimum scope, Invoke route and acceptance
  IDs. Filter `gap_priority` for the 117 across 17 modules. Priority 1 covers the first seven,
  2 covers 92 other risks to authority, privacy, ownership and recovery, and
  3 covers 18 checks to revisit alongside their capability. An empty priority
  means a selector exists. It says nothing about a run.
- [Acceptance inventory](acceptance.csv) gives each of 218 IDs its own row,
  including nine blind controls. Look up the ID under
  `tests/agentworks/acceptance/<catalog>/catalog.json` for its ordered fixtures,
  action, expected outcome, prohibited effects and required proof.
  `bin/verify-agentworks list --check jira.assignment --json` illustrates
  the read-only lookup. Each ID resolved to one listing in this investigation.
  No tests or acceptance exercises were dispatched for this review.

## First seven gaps

Source locations below are relative to `tests/agentworks/` at the audited
revision unless they start with `automation/`. The inventory records the
existing checks. The last column describes additional evidence to seek when
moving them.

| Source | Distinction to preserve | Migration check |
| --- | --- | --- |
| `test_factory.py:422` | Line 306 recovers a valid lost receipt. Here three conflicting receipts must prevent resubmission, show the stored values on status and cause no further PUT. Deletion exercises status only. | Retry submit after deletion too. Check unchanged request and receipt bytes, attempted writes and dispatches. Change one field at a time on a valid advanced record. All three existing samples omit the release, so a release mismatch can mask a broken delivery flag check. |
| `test_factory.py:479` | Line 336 replays completed validation. Here a request alone or a nonqueued report alone must block retry without PUT. A queued report alone recovers the original link. | In the separate validation store, prove the missing request is recreated exactly once with the original bytes. Preserve the report. |
| `test_delivery.py:487,490` | Only lost push at line 484 is selected. All three share `assert_one_draft`, but losing the reply after saving a draft differs from losing it after linking Jira. | Use a fresh store per fault. Prove the interruption fired after the intended effect. Compare attempt IDs, Git tip, one matching draft and its exact Jira association. Count every attempted write independently of saved effects. |
| `test_roles.py:200` | A closed match on page two after a lost draft reply must fail reconciliation. Expect one push and draft, zero links, retained checkout and no writers. Line 242 introduces a duplicate later, after promotion. | Preserve both points in time. Pair the refusal with successful recovery of one exact match. Confirm a failed reconciliation makes no link attempt. |
| `test_results.py:64,73` | `receipts.draft-result` selects lines 31 and 41 for verified, malformed and stale replies. The missing methods reject a patch at either payload depth and an object in `wait.affected`. They check for ValueError and empty history. | Give each case a fresh record, check the whole record for mutation and pair with a valid wait. Add a previously verified checkout to exercise the stronger head comparison. Retain connected proof of a single review start. |

The submission branches in `automation/agentworks/cli.py:104–166` and
`automation/agentworks/intake.py:87–103` distinguish missing requests from missing receipts.
The publication faults occur in `transfer_service.py:231–257`,
`bug_worker.py:471–478` and `role_service.py:246–253`. The last two doubles
can suppress duplicate effects themselves. Two draft assignments alone
cannot identify the lost response. Compare the duplicate in
`role_service.py:375–376` with `automation/agentworks/roles.py:392–423`.
For result validation compare `automation/agentworks/results.py:448–536`
with the in-memory record at `test_results.py:12–30`.

Keep `journey.dependent-release`. It recovers an interrupted library draft,
checks the stopped writer and verifies the published branch, head and issue
links through a different worker (`plan_worker.py:417–431`,
`acceptance/simulations/journey.py:362–384,441–494`). A lost handoff
comment there occurs later than a lost Jira link. No equivalent interruption
after saving the link was found in the selected paths.

## Which expensive setups to investigate

These ranks are engineering estimates. Times are individual fresh fixture
observations from two interrupted serial synthetic batches on Linux with
Python 3.12.3, isolated homes and loopback networking. Workers could copy a
prepared installation. The first batch at `6dbacff` had 33 completed fresh
executions, eight reused observations and one failure at `jira.disclosure`.
The next at `333ec39` had nine completed fresh executions, six reuses and a
blocked `integration.independent-recovery` attempt. Exclude those failures
and cache reuses from successful timing samples. Different revisions and
selections preclude a speed comparison. Costs of unselected methods and
potential savings remain unknown.

1. **Jira reassignment** has two expensive, separable decisions and a
   missing negative case. At `6dbacff`, `test_delivery.py:251` under
   `jira.assignment` took 47.894 s and `test_roles.py:211` under
   `jira.assignment-retry` took 47.5588 s. Each logged 708 GitHub CLI and
   555 OpenShell operations. Both use `DeliveryFixture.submit` at
   `test_delivery.py:85–107`. Prepare the Jira boundary directly and
   compare attempted changes, saved assignee and run readback. Creation
   requests the developer and implements once after reassignment. Reuse
   creates nothing and reaches checks. Unexplained ownership at
   `test_delivery.py:240` must stop after creation before implementation.
   Retain the separate MCP roles, transitions and denial checks at
   `test_roles.py:36` (49.0562 s). Keep all six ordered observations for
   `interaction.assignment`, including ambiguous recipient refusal and
   child assignments (`acceptance/simulations/proof.py:223–233`).
2. **Role isolation** has three runs of the same `attempt-writes` setup
   at `test_roles.py:14,27,95`. The first took 49.7683 s under
   `engineering.isolation` at `333ec39`. Compare observations before
   sharing the setup. Keep script denials by stage and revoked writers,
   start denials and saved In Progress status, and transfer identity,
   wrong-branch and late-push refusals as separate checks.
3. **Review push recovery** crosses several workers. At `333ec39`
   `test_delivery.py:674` took 63.45 s under `engineering.tdd-roles`.
   It shares `lost-review-push`, checks stage and one review push with
   `test_roles.py:108`. Preserve separate reply authority on the tested
   head, persisted pending state, test exits, reviewer counts, final body
   and comment. The reused issue at `test_delivery.py:449` also needs
   preservation of human text and an edit to the original findings ID.
4. **Playground rehearsal** has direct predicate overlap but unknown cost.
   Compare `test_playground.py:63–72` with
   `acceptance/playground/driver.py:21–25,44–100`. Both use the same
   synthetic journey and the driver also checks the resume head.
   Line 43 overlaps takeover in `rehearse.py:341–346`. Preserve its
   literal issue-key assertion alongside the driver's retained-key and
   write-log comparison. Keep a separate local regression verdict.

Keep separate paths where equivalence is unclear. Compare `test_roles.py:257`
with `test_submission.py:31–78` for role drift after different installation
histories. Compare `test_factory.py:747,761` for completion listener versus
direct Actions replay. Revisit upgrade compatibility at `test_checks.py:250`
and both upgrade IDs with [ADR 0002](../adr/0002-skill-sources.md). Preserve
tamper refusal, pinned inputs, prior history and protection against duplicate
effects through any change in recovery policy.

To reproduce a comparison, inspect the indicated methods and the exact ID's
ordered fixtures. On separately authorized synthetic runs record the candidate,
inputs, setup and cache state, fixture seconds, origin ID and reuse flag.
Compare cold and warm serial selections on the same change. Deliberately
remove a refusal, allow a duplicate write or dispatch prematurely. Require
the focused and connected checks to expose the corresponding fault. Preserve
each check's evidence and failed attempts. The historical samples alone cannot
justify retiring any assertion.

## What the selectors cover

The pilot and the starting candidate for this investigation both use `333ec39`. There were no
additions or removals in the pilot population of class methods defined in
`tests/test_*.py` and `tests/agentworks/test_*.py`. Exclude generated sample
source, nested doubles and inherited copies. Count 24 ordinary Invoke methods
plus five staged plus 186 cataloged definitions, less four overlaps.
That leaves 118 without a direct reference.

One has an indirect route. `interaction.resume-after-upgrade` names
`InstalledRecovery`, which inherits `Upgrade` and overrides skill invocation
(`acceptance/simulations/scenarios.py:264–284`). The simulation driver
calls `gather`, and `observe` constructs an `Observed` subclass and calls
the exact method via `getattr` (`fixtures.py:253–265,339–347,397–434`).
This selects `test_upgrade.py:72–98` with installed skill setup, Git and
Codex. It checks for one push, draft and implementation. This route brings
the total to **212 selectable bodies**.

The 117 remaining names appear only at their definitions in the audited
tree. No two definitions have identical bodies after parsing. Shared helpers
can still implement overlapping assertions. Although 75 of the 117 belong to
classes allowed in `acceptance/selection.py`, `tools/selection.py` and
`acceptance/timing.py` require exact registrations. Installation through
`Readiness` calls setup helpers only (`test_factory.py:40–53`). The reviewed
paths have no general discovery step. Arbitrary dynamic invocations and ad
hoc runners remain unknown. Avoid counting all inherited methods on scenario
or native classes as new tests.

| Estimated minimum | All definitions | Without route |
| --- | ---: | ---: |
| Unit decision with deterministic inputs | 12 | 4 |
| Focused integration with real interaction or recorded effects | 195 | 79 |
| Connected workflow across stages or actors | 119 | 34 |
| Installation workflow requiring private inputs | 3 | 0 |

Scope describes what a future check must establish. For example the blank
check name and Jira origin decisions at `test_guided.py:208` and
`test_image.py:28` could move into memory, but currently use larger fixtures.
Keep their preview and setup refusal checks.

## Independent acceptance verdicts

Among 209 product IDs, 159 name 198 distinct fixtures 288 times. These
include 186 direct regression methods, the inherited upgrade route, ten
methods defined in `scenarios.py` and one in `automated_codex.py`.
Fifty-eight fixture names recur. Only compatible observations within one
authorized synthetic batch may be shared. Keep the original check ID and
reuse flag. A reused observation counts as one execution across all consumers.
Review each ID against its own ordered evidence. A stopped batch can leave
later IDs unrun. Preserve failed, blocked, conflicting, missing and partial
results separately.

The `review` column describes the driver's best available evidence for each ID.
It records no current pass or failure.

| Review | IDs | How to check the boundary under `acceptance/` |
| --- | ---: | --- |
| local | 6 | `local/driver.py` verifies the specific local inputs. |
| original, setup, interaction | 4, 20, 17 | `simulations/driver.py` checks ordered variants then calls the ID predicate in `proof.py` or `setup.py`. |
| status, journey, repeat | 1 each | Dedicated checks in `status/driver.py`, `simulations/journey.py` and `playground/repeat.py` support controlled outcomes. |
| partial | 134 | 16 local prerequisites and 118 simulations lack a full verdict here. Even complete fixtures leave `jira.assignment` and `jira.assignment-retry` partial. |
| session unrun | 17 | No automated fixture. A controlled agent session still has to demonstrate the behavior. |
| live unrun | 8 | Rehearsal cannot satisfy live Playground checks. The worker rejects live dispatch. |
| blind | 9 | `controls/fixtures.py:162–235` checks both anonymous records, exact findings and supporting facts against unchanged originals. Keep each assessment, hidden key and evidence private. Qualification is independent of product results. |

For the controlled part of the product catalog, 91 IDs need focused
integration and 92 need connected workflows. The remainder require a session,
live acceptance or the repeat rehearsal. The `additional_evidence` column
flags the main boundary to verify for broader claims. Check installed skill
loads and actual session behavior separately from scripted approvals. Use
real Git and disposable repositories for transfers, and Docker, a matching
gateway and actual workers for build, policy, isolation and cleanup. Synthetic
services exercise the client contract. Hosted identity, permission enforcement,
notifications, event delivery and provider effects need separately authorized
hosted evidence. Keep private release inputs restricted.

## Reproduce the static audit

Run from the repository root with Python 3.12 or later. This reads the
committed source as data. It checks the inventory against the pilot revision
and prints changes to the original population at HEAD. Inspect any changes
before reusing the conclusions. New test directories and standalone pytest
functions are outside the original population.

```sh
python3 -IB - <<'PY'
import ast, csv, json
from collections import Counter, defaultdict
from pathlib import Path
from subprocess import check_output

rev = "333ec395ec05e5d62118e1eae26ca96900735085"
prefix = "tests.agentworks."
area = "tests/agentworks/acceptance/"

def git(*args):
    return check_output(["git", *args], text=True)

def source(path, at=rev):
    return git("show", at + ":" + path)

def rows(name):
    with Path("docs/testing", name + ".csv").open() as f:
        return list(csv.DictReader(f))

def names(path, name):
    value = next(s.value for s in ast.parse(source(path)).body
                 if isinstance(s, ast.Assign) and s.targets[0].id == name)
    return ast.literal_eval(value.args[0] if isinstance(value, ast.Call) else value)

def population(at):
    for p in git("ls-tree", "-r", "--name-only", at, "tests").splitlines():
        if Path(p).parent not in (Path("tests"), Path("tests/agentworks")):
            continue
        if not Path(p).match("test_*.py"):
            continue
        for cls in ast.parse(source(p, at)).body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for f in cls.body:
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name.startswith("test_"):
                    key = ".".join((*Path(p).with_suffix("").parts, cls.name, f.name))
                    yield key, f"{p}:{f.lineno}", tuple(map(ast.dump, f.body))

defs = list(population(rev))
reg = rows("regressions")
assert len(defs) == len(reg) == len({body for _, _, body in defs}) == 329
assert {(k, p) for k, p, _ in defs} == {(r["method"], r["source"]) for r in reg}
methods = {k for k, _, _ in defs}
current = {k for k, _, _ in population("HEAD")}
print("Added", sorted(current - methods), "Removed", sorted(methods - current))

ordinary = names("tools/selection.py", "CASES")
staged = {prefix + k for k in names(area + "timing.py", "DELIVERY")}
assert ordinary == {r["method"] for r in reg if r["invoke"] == "ordinary"}
assert staged == {r["method"] for r in reg if r["invoke"] == "staged"}
catalog = {}
refs = defaultdict(list)
for path in git("ls-tree", "-r", "--name-only", rev, area).splitlines():
    if not path.endswith("/catalog.json"):
        continue
    for check in json.loads(source(path)):
        key = check["id"]
        assert key not in catalog
        fixtures = check.get("fixtures", [])
        catalog[key] = Path(path).parent.name, len(fixtures)
        for f in fixtures:
            refs[prefix + f].append(key)
checks = rows("acceptance")
assert len(checks) == len(catalog) == 218
assert catalog == {r["id"]: (r["catalog"], int(r["fixture_count"])) for r in checks}
direct = methods & refs.keys()
unknown = methods - ordinary - staged - direct
print(len(ordinary), len(staged), len(direct), len(direct & (ordinary | staged)), len(unknown))
print("Fixture names, references, recurring", len(refs), sum(map(len, refs.values())),
      sum(len(ids) > 1 for ids in refs.values()))
terms = [k.split(".")[-1] for k in unknown]
assert len(set(terms)) == len(unknown) == 118
hits = git("grep", "-nwF", *[s for t in terms for s in ("-e", t)], rev, "--").splitlines()
other, = [line for line in hits if "def test_" not in line]
print(other)
alias, = [k for k in refs if ".InstalledRecovery." in k]
base = prefix + "test_upgrade.Upgrade." + alias.split(".")[-1]
assert alias.removeprefix(prefix) in other and base in unknown
refs[base] = refs[alias]
for row in reg:
    assert row["acceptance_ids"].split() == refs.get(row["method"], [])
gaps = [r for r in reg if r["gap_priority"]]
assert {r["method"] for r in gaps} == unknown - {base}
print(Counter(r["gap_priority"] for r in gaps), Counter(r["minimum"] for r in gaps))
print(Counter(r["review"] for r in checks))
PY
```
