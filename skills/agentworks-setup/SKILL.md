---
name: agentworks-setup
description: Review one source repository with the developer, resolve gaps in team instructions and preview local onboarding edits for planning and both delivery tracks.
disable-model-invocation: true
---

# Onboard a source repository

Use this interview only when requested. Work in one confirmed source repository.
When current guidance already answers the questions, either track can proceed
without a setup receipt. Never install clients, run hosted setup, contact services,
start delivery, change Jira, commit or push in this workflow.

## Read the current branch

1. Read root and nested `AGENTS.md`, linked team guides, any `CLAUDE.md`,
   other client rules, repository skills and existing setup sections. Inspect
   build definitions, test scripts, CI and review requirements as text. Do not
   execute commands discovered there. Compare the current branch with guidance
   in the proposed change. Implementers and reviewers must use the instructions
   at their actual commit, including updated links and renamed checks.
2. Locate the tracker, planning drafts, triage vocabulary, glossary, ADRs and
   ignore rules. Use `git ls-files -- .scratch` to identify tracked drafts.
   Report them without moving, untracking or reading sensitive content aloud.
   Check which repository rule covers a representative new draft with
   `git check-ignore -v --no-index .scratch/example/spec.md`. A personal global
   exclusion alone will leave other developers unprotected.
3. Inspect any CodeRabbit configuration locally. Check YAML structure with an
   available safe parser and local schema, review enabled branches, draft review,
   paths and required checks against team expectations. Report absent configuration,
   invalid settings, conflicts and checks blocked by a missing schema or private
   reference. Applying private Fleet configuration requires a separately authorized
   operation. Keep restricted reference text out of repository files.
4. Prefer the team's conventions for tools, style, commit subjects and PR titles.
   Flag conflicts with mandatory checks, signing, sign-off, Jira traceability,
   attribution, publication approval and manual merge. Explain both constraints.
   Leave the affected operation blocked until resolved. Preserve repository skills
   and existing skill tables. Never download or substitute an unavailable skill.

## Hold one interview

Gather known decisions from shared guidance, including linked instructions.
Use the [interview helper](interview.py) beside this file with `python3 -I -B`
and a JSON object on standard input, or follow its question list directly.
Pass field names as `known` and `conflicts` arrays. Mark an explicitly chosen
“no default” as known. The helper reads only supplied facts.

Ask the returned questions together, showing any conflicting sources. Offer
observed commands as options. Distinguish required checks from examples. Ask
for the repository Jira project and optional components only where unresolved.
Preserve explicit choices of no default. Never infer either from personal Jira
settings. Require a project for the actual work before delivery if none is set.

Reuse existing conventions, including custom trackers. Where missing, offer
the [local](templates/issue-tracker-local.md), [GitHub](templates/issue-tracker-github.md)
or [GitLab](templates/issue-tracker-gitlab.md) tracker guide, [triage mapping](templates/triage-labels.md)
and [domain guide](templates/domain.md). Prefer ignored `.scratch/<feature>/`
for maps, tickets, notes and specs when no convention exists. Explain what
teammates will see. Reserve shared decisions for tracked guides, glossary entries
and ADRs. Create a glossary entry or ADR only for an actual resolved term or
decision. No empty placeholders.

## Preview and obtain consent

Consult `$agentworks:writing-for-agents` from this installation when drafting
instructions. If unavailable, report the missing capability. Do not substitute
a same-named personal skill. Prepare the edits in memory.

- Record the agreed commands and routing decisions directly in root `AGENTS.md`
  or link existing team guides. Keep links to tracker, triage and domain guidance
  discoverable there. Carry shared links into an existing `CLAUDE.md`. Preserve
  client-specific material, local changes and unrelated sections.
- Offer only missing guides under `docs/agents/`. Adapt selected templates to the
  team and include their [MIT notice](templates/LICENSE). Update stale generated
  copies through their documented source. Respect existing effective ignore rules.
  If the local default is approved and uncovered, propose one `/.scratch/` rule.
- Show **one combined diff** for every proposed file, including new files, and
  list unresolved blockers. The helper's `changes` object maps each relative file
  name to `[before, after]` strings for a read-only preview. Never include secrets.
  With no changes, report the result and stop without another interview.

Ask for explicit approval of that exact preview. A decline, silence or read-only
session means no writes. A correction requires a new preview. To compare the
proposal again, supply the same facts and changes with `approved_preview` set
to the exact diff the developer approved or an empty string for a decline.
The helper cannot grant approval or write files. Apply only approved
local edits and only if the branch and underlying files still match. Avoid links
outside the checkout. Verify the resulting diff, links, preserved instructions,
tracked draft status and effective ignore behavior. Check the shared files will
be available in a clean clone. Leave staging and commit to the developer.
A second run on the same guidance should ask nothing and change nothing.
