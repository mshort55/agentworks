# agentworks architecture

The Codex plugin provides standalone planning skills and two delivery
tracks. Both tracks use the approved spec’s ticket breakdown to map each
reviewable change to a source repository and a pull request.

| | [Guided](../skills/agentworks-guided/SKILL.md) | [Automated](../skills/agentworks-automated/SKILL.md) |
| --- | --- | --- |
| Coordination | Local Codex session | GitHub Actions workflows |
| Execution | Local Git worktrees | Managed OpenShell workers |
| Progress tracking | Active session | Developer’s private Actions repository |

The Automated skill calls the installed [CLI](../bin/agentworks) to submit
the approved files. A single [run](../automation/agentworks/portfolio.py)
can track changes across several source repositories.

## Shared components

The [Automated runtime](../automation/agentworks/release.py) bundles the
Guided skill’s helpers for [push destination checks](../skills/agentworks-guided/destination.py)
and [pull request inspection](../skills/agentworks-guided/observe.py).
Changes to either helper affect both tracks.

Both tracks require verified organization skills. During
[staging](../tools/staging.py), the local plugin receives every mapped
skill. The Worker skill set combines public skills with the organization
skills selected for Automated delivery.
