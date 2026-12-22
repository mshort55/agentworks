# Exercise Jira locally

Use a trusted checkout on Linux with user and network namespaces, OpenSSL
and a dedicated Python interpreter containing the Jira MCP adapter. This
opt-in helper starts the adapter and a temporary HTTPS service for one
command. It uses the active local candidate's Jira gate. The reduced
environment alone does not start Jira.

Point `AGENTWORKS_JIRA_PYTHON` at the absolute path to that interpreter.
Use synthetic inputs only. Start a fresh local environment for these issue
numbers.

```sh
bin/agentworks local start
local_jira() {
    python -m tools.local_jira --python "$AGENTWORKS_JIRA_PYTHON" "$@"
}
local_jira open 'Unassigned bug'
local_jira get ENG-1
local_jira take ENG-1
local_jira assign ENG-1
local_jira inspect
```

`open` and `take` use a second participant through MCP. The developer's
`assign` should fail after the teammate takes the issue. Check the raw
assignee account ID under `issues` and the ordered REST requests under
`history`. Expect a single assignment PUT by the teammate. Try
`assign` before `take` on another unassigned issue to see a successful
claim. The service allows overwrites so it exposes a missing gate check.

```sh
local_jira create 'Developer bug'
local_jira transition ENG-2 'In Progress'
local_jira link ENG-2 https://github.invalid/local/source/pull/8 --fault drop
local_jira inspect
local_jira get ENG-2
```

The lost reply command should exit 1. The service saved the PR link
(`customfield_10875`) with status 204. The helper discarded the successful
MCP reply before delivering the command result. Repeating that link
should fail at the gate without another PUT. Compare developer write
requests in `gate` with the REST traffic in `history`. The two requests for
the same link should show `allowed` and `refused`. A `pending` entry means
the gate verdict was never saved. Try `--fault reject` with a
different link for a 403 without a change. Both faults apply only to the
current command. Confirm the fault marker on the PUT and check the next
attempt independently.

Each command runs inside an isolated loopback namespace with a temporary
certificate, synthetic credentials, private home and empty executable
search path. A preflight checks that dotenv loading is disabled and Git
is unavailable before the adapter's startup update check. Each command
takes the environment lock. The issue key stays stable across commands,
while the disposable HTTPS address changes. Use `bin/agentworks local
refresh` to load gate edits. Stop preserves `python -m tools.local_jira
inspect`. Reset or remove discards **all** local state for this worktree.

## Client contract

Rerun `uv run --locked pytest tests/infra/test_local_jira.py` with the
interpreter variable set after changes to the gate, parsers, client or
adapter. The trial used jira-mcp-server 0.3.0, jira 3.10.5 and mcp 2.3.0.
The issue output reports installed versions. The adapter's editable
installation does not establish the worker image revision.

| Reassignment option | Compatibility, isolation and cost | Investigation and maintenance |
| --- | --- | --- |
| Existing stdio double | Disposable files and no HTTPS or installed adapter. The pilot's focused reassignment and control took 111–116 ms together. | Cheap to inject faults, but the double guards against overwrites itself. A separate attempt log is needed. |
| jctanner/jira-emulator | Separate Python service, dependencies and SQLite per worktree. In the reviewed source, an accountId-only PUT clears ownership. | Useful transitions and snapshots. Requires adapter compatibility fixes and additional durable logging because the bounded audit omits reads and disappears on restart. |
| Backlot | Separate service with read and search support. The reviewed Jira routes lacked assignment and transition writes. | Would require implementing the central faults, writes and persistent history. |
| Local HTTPS subset | One adapter process per command and a JSON record per environment. Exercises the installed client's actual accountId PUT, transition IDs and custom fields. | Direct request and fault history survives restarts. Maintain the supported REST routes and field mappings with the contract tests. |

One local reassignment check took 4.03 s including setup and fresh clients.
The six checks together took 21.06 s wall time with 123316 KiB peak RSS
reported by GNU time. The stdio pilot covered a smaller scope.
The two emulator comparisons used source inspection only. Neither yielded
a comparable runtime. The local guard can still lose a race between its
last read and the PUT. The service serializes commands and cannot establish
provider atomicity. Hosted permissions, field mappings, workflow rules,
transport retries, worker packaging and sandbox enforcement require
separate evidence.
