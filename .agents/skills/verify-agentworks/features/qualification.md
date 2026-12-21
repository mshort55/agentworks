# Blind verification

Give an independent reviewer only the anonymous assignment directory. The
reviewer reads the goal and both fixture records without service calls. Compare
branch, project, steps, approval scope, unique PR, tested and current commits,
actual observations and execution mode. A supported case requires the PR URL,
current commit and issue key as facts. For a stale commit provide both commits.
For missing evidence identify the missing file. For missing work identify the
step. For other defects report the exact contradictory identifiers or claims.

Return JSON keyed by the assignment directory name. Its value maps A and B to
objects with `finding` and a `facts` list. The evaluator records answers via
`bin/verify-agentworks review RUN --verdicts FILE --json`. Reopen both records
before accepting either verdict. Keep the hidden key and prior attempts private.
