# Publish one Guided change locally

This scripted exercise uses two synthetic Bugs, the staged Guided publication
and resumption helpers, Git worktrees, [local GitHub](local-github.md) with
real gh and [local Jira](local-jira.md) with the real MCP adapter. Follow
both client prerequisites in a fresh disposable environment. Use a trusted
checkout, Linux with Python 3.12+ at `/usr/bin/python3` and a dedicated
adapter interpreter at `AGENTWORKS_JIRA_PYTHON`. The URLs below are data.
Never open them on a hosted service.

```sh
bin/agentworks local start
local_guided() {
    python -m tools.local_guided --python "$AGENTWORKS_JIRA_PYTHON" "$@"
}
local_jira() {
    python -m tools.local_jira --python "$AGENTWORKS_JIRA_PYTHON" "$@"
}
local_jira open 'Round page counts up'
local_jira create 'Document pagination'
local_guided preview ENG-1 ENG-2
```

Read the Jira operations, files, tests and intended commits. To approve
local work, replace `WORK_DIGEST` with the displayed digest.

```sh
local_guided work ENG-1 ENG-2 WORK_DIGEST
```

Read both entries under `ready`. Use only the API entry's `digest` for
`API_DIGEST`. This authorizes the draft and its follow-up. The documentation
branch stays local.

```sh
local_guided draft ENG-1 API_DIGEST --drop-draft-reply
python -m tools.local_github history
python -m tools.local_github --actor reader api repos/local/source/pulls
```

Expect a failed command and one accepted draft with `dropped` set. Use
the returned `html_url` for the next two commands. The second command
rechecks the approved head immediately before handing off to independent
review. It returns the verified review scope and stops there.

```sh
local_guided resume https://github.com/local/source/pull/1
local_guided review https://github.com/local/source/pull/1
local_jira inspect
python -m tools.local_github history
```

Run each variation in a fresh environment.

- For a teammate claim, run `local_jira take ENG-1` between preview and
  work. Only documentation should proceed.
- To authorize only a push, run `local_guided push ENG-1 PUSH_DIGEST` with
  the API entry's `push_digest`. A later draft needs separate approval.
- For a lost link reply, omit the draft fault and add `--drop-link-reply`
  to the first resume. Inspect the saved link and repeat resume without
  the fault. Expect one link PUT.
- For two matches, close the draft and post a second matching one using
  the local GitHub commands. Resuming the open URL must stop.

Run `uv run --locked pytest tests/infra/test_local_guided.py` explicitly
with the adapter variable exported. Tests inspect all recorded GitHub
attempts, Git Trace2 events in private `.build/local/guided-git.jsonl`,
Jira writes and actual refs. A fresh clone runs the API test on the
approved SHA. The trace covers Git invoked with the exercise environment.
Out-of-band commands and participants that remove tracing can bypass
these observations. Only trusted synthetic participants are supported.

This exercises scripted decisions, including URL recovery for an existing
draft. It cannot establish human consent, agent compliance, sandbox
enforcement, hosted behavior or reviewer quality. The local issue comment
feed is empty. Final review, merge and closure remain with the developer.
Inspect uncertain or partial work before starting over. Local reset removes
all disposable data in this worktree.
