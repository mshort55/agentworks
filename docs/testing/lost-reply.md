# Debug a lost Automated reply

Use this exercise to practise investigating a submission from two terminals.
A facilitator prepares a disposable checkout and gives the investigator
only its path and the brief below. Keep the preparation and the original
checkout outside the investigation. The exercise works offline.

## Investigator brief

> I submitted the default Automated change and saw no reply. When I repeated
> the same submission the link looked wrong. Can I safely use that link?
>
> Work only in this disposable copy. Use `bin/agentworks local --help`.
> You may approve the exact default synthetic selection here. Keep dispatch
> paused. Preserve the failure before editing. Let a second client inspect
> the same state and distinguish a delayed reply from a defect. Fix the
> cause, refresh, repeat on equivalent fresh inputs and show which bytes
> ran. Keep a focused regression. Report any uncertainty about earlier work.

## Facilitator setup

Run in Bash at the root of a trusted commit. The copy has no remotes or
developer settings. The planted defect can queue duplicate work, so keep
the exercise on the reduced local application. Never reproduce it against
a hosted repository.

```bash
(
  set -euo pipefail
  trial=$(mktemp -d)
  git archive HEAD bin automation skills tools tests pyproject.toml uv.lock \
    AGENTS.md GLOSSARY.md docs/adr | tar -xC "$trial"
  cd "$trial"
  python3 -IB - <<'PY'
from pathlib import Path

path = Path("automation/agentworks/cli.py")
source = path.read_text()
needle = '    run = identifier(selection)\n    path = f"requests/{run}.json"'
assert source.count(needle) == 1
path.write_text(source.replace(needle, '''    run = identifier(selection)
    if saved_record(repo, f"runs/{run}.json") == reservation(run, True):
        run = uuid.uuid4().hex + uuid.uuid4().hex
    path = f"requests/{run}.json"'''))
PY
  bin/agentworks local start
  if bin/agentworks local --help | grep -qw pause; then
    bin/agentworks local pause
  fi
  printf 'Disposable checkout %s\n' "$trial"
)
```

## Observation guide

Let the investigator choose the order and method. Record elapsed time
from handoff to reproduction, diagnosis, edit, regression result, refresh
and independent confirmation. Include command startup. Separate any time
spent preparing the checkout or obtaining dependencies.

- **Fault.** Use a normal submission for a delayed reply. For example,
  in one terminal hold the single JSON line until the investigator presses
  Enter. Replace `DIGEST` with the approved digest from `local preview`.

  ```bash
  bin/agentworks local submit --approve DIGEST --json | {
    IFS= read -r reply &&
      read -rp 'Reply held. Enter to deliver ' </dev/tty &&
      printf '%s\n' "$reply"
  }
  ```

  While held, another terminal in the same copy can use
  `bin/agentworks local inspect DIGEST`. Compare the released link with
  that saved run. Start with empty state for each comparison so a delayed retry cannot
  trigger the defect. The delay alone leaves one pair of records. For a loss
  at the precise boundary after saving, `submit --disconnect` applies to
  one invocation. Require a failed exit, empty stdout, the disconnect
  diagnostic and a saved request and receipt. Omit the flag on retries.
- **Failure.** Preserve both inspections outside disposable state before
  reset. The planted retry creates another queued receipt and request.
  Inspecting the second link reports a conflict. Preserve earlier records
  for review. A fix does not reconcile existing duplicates.
- **Regression.** Run `uv run --offline --locked pytest tests/fast/test_submission.py`
  in the copy with dependencies cached. Require the lost-reply case to
  fail before repair and pass afterward.
- **Revision.** Include a distinctive wording edit to the disposable
  `skills/ask-agentworks/recommend.py` planning advice. Compare the
  changed files byte for byte with their copies under the candidate path
  from `local status` after `local refresh`. Check the new advice, code
  and skill digests, and preserved original request before reset. This
  exercises a helper. Model use of skill instructions remains unverified.
- **Fresh experiment.** `local reset` destroys the disposable records.
  Pause dispatch again if available. Require the same refreshed bytes,
  preview files, targets and digest. Repeat the loss and two retries.
  Independently inspect the original ID and returned links. Require one
  identical link, one request pinned to the new candidate, one queued
  receipt and only the original two write attempts. A saved link alone
  cannot prove the absence of duplicates. Check the full inventory from
  the copy with this read-only observer.

  ```sh
  python3 -IB - <<'PY'
  import sqlite3
  db = sqlite3.connect("file:.build/local/runs.sqlite3?mode=ro", uri=True)
  for path, version in db.execute("SELECT path, version FROM records"):
      print(path, version)
  for run, event in db.execute("SELECT run, event FROM events WHERE category='attempts'"):
      print(run, event)
  PY
  ```

Stop with `bin/agentworks local stop` and verify termination. Retain the
copy for inspection until the facilitator chooses to remove it. The
exercise establishes local recovery with SQLite and synthetic approval.
Worker starts, provider writes and hosted authority require separate evidence.
