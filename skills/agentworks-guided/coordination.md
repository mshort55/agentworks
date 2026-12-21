# Coordinating an approved breakdown

Apply the main steps separately to each primary. Show the full split, fields,
destinations, dependencies and work in **one** work approval. Resolve repository
defaults separately on the current branches. Ask about changes to the split,
ordering or scope. Keep a decision with the relevant version. Pause only affected
work and its dependents. Continue other ready issues through final review.

## Jira and dependencies

Create and verify each primary before using its key for children. Verify both
endpoints before linking real dependencies with Blocks and Is Blocked By.
Record the upstream issue link and exact prerequisite on the waiting issue.
A shared Epic or primary imposes no ordering. Keep all issues open.

- Within a PR, release a dependent child once all its predecessors have
  verified integration.
- Across PRs, check the approved upstream PR for a verified merge in the
  active session. Keep a required package pending until the developer requests
  a recheck and the consumer can actually install a version containing that
  change. Consult release instructions or ask for the version here.
- For an unmerged closure, ask here whether to drop the waiting work or track
  a replacement PR. Verify its scope, repository and base and preserve the
  release requirement. Recheck developer answers explicitly. Never schedule
  polling of Jira or a registry.

## Implement and integrate

For a primary without children, dispatch one fresh implementer. Otherwise
start the primary when its first child starts. Dispatch all eligible children
concurrently to fresh implementers, each on a distinct branch and isolated Git
worktree based on the latest shared tip. Start only those children in exactly
`In Progress`. Give each the approved scope, current instructions, decisions,
interfaces and step 3 engineering rules. Reserve publication for the parent.

1. Record each assignment's identity, revision and starting tip. Have the
   implementer incorporate the current integration tip, test the combined
   change and return exact start, tested SHA, commands and passing results.
   A clean merge with failing tests stays with that agent for diagnosis and
   retest. For Git conflicts give a fresh integration agent the approved
   requirements and both sides. Apply step 3 before edits and test the
   resolution. Ask here when the approved behavior cannot decide it.
2. Keep the integration ref out of checked-out worktrees while integrating.
   As sole writer verify the current assignment, complete passing results,
   clean tested checkout and `git merge-base --is-ancestor START TESTED`.
   Run `git update-ref refs/heads/BRANCH TESTED START` with the verified
   values, then read back the ref. Reject missing evidence. On a moved tip
   have the agent incorporate it and retest before another advance.
3. On verified integration move that child to exactly `Review` once and verify.
   If the transition is confirmed unavailable keep its status and warn with
   its key. Release newly eligible children once. Keep the primary in
   `In Progress` through independent review and checks.
4. Only after every contribution lands, check out the integration branch,
   verify the full diff and run all required checks on its final commit.
   Preview one complete PR with the primary key and all contributing keys.
   Keep separate digests, approvals, review pairs and check histories per PR.
