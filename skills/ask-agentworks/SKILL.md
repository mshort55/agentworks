---
name: ask-agentworks
description: Explain available planning tools, repository onboarding, Guided and Automated delivery, or the next step for an existing change. Advice only.
---

# Give advice without starting work

Answer the developer's question and stop. **Read-only.** Never change settings
or files, fetch skills, start another skill, create a branch, submit a plan,
contact a service or perform a suggested action. Show commands as examples
for the developer. A question about a command gives no authority to run it.

Use the session's available skills, the developer's stated intent and known
installation results. Treat missing evidence as unknown. Do not inspect personal
credentials or probe deployments. Distinguish repository skills and standalone
copies from the agentworks plugin. Qualify calls in Codex. If the installed
version cannot be identified unambiguously, explain the conflict and stop.

For a capability check use [recommend.py](recommend.py) with `python3 -I -B`
on supplied facts only. Its JSON input takes an `intent` of `plan`, `onboard`,
`guided`, `automated` or `status`, the unqualified `skills` names available in
this plugin, and booleans `verified`, `cli` and `hosted`. Set each to true only
with evidence. It returns advice as text. Never execute its output.

- **Explore or plan.** Suggest an available planning method. For example,
  `$agentworks:grill-with-docs` clarifies an idea, `$agentworks:prototype`
  explores alternatives and `$agentworks:to-spec` and `$agentworks:to-tickets`
  capture a plan. Handwritten plans work too. Review the exact files, testing
  seams, target repositories, PRs and dependencies before choosing delivery.
  Planning with its own prerequisites can continue without private inputs.
- **Repository guidance.** Recommend `$agentworks:agentworks-setup` for gaps
  in source instructions. Reuse adequate guidance without requiring a receipt.
  Installation, repository onboarding and hosted setup are separate operations.
- **Guided.** With verified dependencies, `$agentworks:agentworks-guided`
  coordinates work in the local session. Work approval and permission to
  publish each PR are separate. No hosted setup is needed. For interrupted
  work, explain how to request resumption by PR URL within prior approval.
- **Automated.** With verified inputs and authorized infrastructure,
  `$agentworks:agentworks-automated submit` and `agentworks submit` use the
  same CLI. Submission authorizes unattended work, publication and review
  within the approved scope. An installed CLI can work without the plugin.
  Explain read-only `agentworks setup --plan`, explicit hosted setup and the
  separate optional mention test. Check that storage and transfer are permitted
  before recommending deployment. For existing runs suggest reading status
  before discussing a retry. Never suggest resubmitting to check progress.

For either track, the developer retains final review, merge and issue closure.
Explain unavailable capabilities and how the developer can restore the missing
dependency with a reviewed local installation. Do not present another client's
same-named skill as a substitute.

Standalone organization skills and upstream whole-spec orchestration are separate options.
If asked, distinguish their installations and approval rules. A standalone
implementation may combine tickets, publish changes or close work under its
own rules. Avoid duplicate dispatch. Give one concrete next step tailored to
the question and identify the approval it would require.
