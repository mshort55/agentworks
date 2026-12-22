# Jira assignment after an edit

Run the following from the repository root for changes to Jira assignment
or acceptance of Jira worker results.

```sh
uv run --locked pytest tests/fast/test_jira.py tests/unit/test_assignment.py
```

The [regression audit](coverage.md#which-expensive-setups-to-investigate)
identified two assignments that each took about 48 seconds. Use these nine
fast cases in place of both full deliveries during edits to the decisions
below. Keep the connected cases for coordination and acceptance.

## Which observations count

| Decision | Fast observation | Connected observation retained |
| --- | --- | --- |
| Create and then transfer | The MCP gate forwards the developer account once, even if Jira saves the issue but replies with an error. Verify the teammate against the saved issue and reject stale evidence. A verified report queues implementation once. | `Delivery.test_verified_intervening_assignment_is_preserved` checks the original request, teammate in Jira and CLI status, and exactly one implementation event. |
| Reuse during a transfer | A valid update reaches Jira once. A stale request after reassignment never reaches the service. A current reuse report preserves the teammate. | `Roles.test_concurrent_assignee_survives_verified_reuse` checks no creation, the saved and reported teammate, and progress through checks. |
| Reject unexplained ownership | A creation report without reassignment evidence cannot queue work or change the run. | `Delivery.test_unexplained_new_assignee_stops_before_implementation` requires a failed run after one creation and no implementation. It still lacks a catalog route. |
| Recover and replay | For each missing proof field, enumerate all 64 three-message histories of current, superseded, wrong-key and incomplete reports. Only the first valid result may change the recovering run. | Actual persistence, worker starts, replacement authority and recovery across processes still require connected evidence. |

Preserve each independent verdict in the [acceptance inventory](acceptance.csv).

- `jira.assignment` requires separate MCP tasks for assignment, start,
  findings and linking with role denials and readback, then creation with
  reassignment. `jira.assignment-retry` independently requires reuse. Both
  remain partial even with successful fixtures.
- `interaction.assignment` retains all six ordered observations. Check
  initial fields and repair on the original key, separate MCP tasks, refusal
  before creation for an ambiguous recipient, concurrent reuse, transfer
  after creation and each child's assignee and parent during parallel work.
- No acceptance or blind control verdict follows from these timings.
  Keep all nine blind controls separate and private. No expectation was retired.

## Controlled comparison

At `e0c10ad` on Linux arm64, the two original synthetic methods passed
serially in 77.307 s with a fresh installation and 68.871 s with cached
copies. The same disposable worker ran creation then reuse twice with a
fresh home per case. The first pair built one installation and used one
copy from cache. The second used two cache hits. Staging took 0.263 s.
Including staging and cleanup the two pairs took 146.511 s.

With the same application code and the new tests, three serial pairs took
a median **0.906 s cold** (0.894–0.914) and **0.357 s warm** (0.351–0.374)
from starting uv to exit. Each pair used fresh Python and pytest caches
as described in [timing local checks](../performance.md#comparing-feedback).
Dependencies were already installed. Other local development was ongoing.
The original worker used Python 3.12.3 and disabled bytecode writes. The
focused command used Python 3.15.2. These are different scopes and caches.
The improvement applies to decision feedback only.

In disposable copies, changing the accepted Jira result from queued to
failed broke both focused transfer cases and the connected creation case.
The latter observed zero implementations instead of one. Restoring the
transition passed the focused checks. The connected comparison used its
earlier unmodified pass. Removing the assignment guard let the stale update
overwrite the teammate. Removing the confirmation check admitted incomplete
recovery evidence. Both failed the focused checks.

Two mutations initially survived. The original gate tests never created
an issue. Removing the one-use create permission became visible when the
provider saved the issue without returning a key and the worker retried.
Substituting a wrong key after success still survived the error-only case.
The ordinary reply case exposed that mismatch on readback. In the connected
reuse fixture the scripted worker changes the assignee without sending the
stale request. Keep the direct test with a provider willing to overwrite it.
A race after the gate's final read and actual provider enforcement remain
unverified.

Keep the bounded histories and concrete regressions in the fast suite.
Use targeted mutations on disposable copies when changing the guards.
Leave longer searches and connected mutations outside default discovery.
The next candidates are role isolation (three similar setups, one measured
at 49.8 s), then review push recovery (63.5 s, distinct reply and head
checks), then Playground rehearsal (overlap found, cost unknown). Keep
independent verdicts. The Jira maintainers should revisit overlapping
setup only when a replacement also observes installed status, launch counts
and progress through checks under the same faults.
