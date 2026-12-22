# Install self-contained releases from pinned skills

The installer reads organization skills from a pinned revision so switching
branches cannot change which files it uses. It installs the plugin, CLI
and runtime outside the checkout so a clean build leaves the active release
intact.

## Recovery after an upgrade

Newly approved work can start on a fresh installation. An upgrade must
preserve the original request, run history and evidence in the private Actions
repository. It grants no new authority to restart or publish.

We retire the promise that every older run can resume on every newer release.
Recover a compatible run only with its verified original runtime and Worker
skill set under current permissions. If the original release is missing,
altered, unsupported or no longer authorized, explain the blocker and keep
the work for inspection. Before restarting, reconcile previous pushes and
drafts with the tested head and destination. Stop on uncertainty. Obtain fresh
approval for any new delivery scope.

## How we check the decision

- The [disposable installation](../../tests/infra/test_installation.py)
  exercises independent planning, pinning, tamper rejection and upgrade.
  Run it explicitly with `uv run pytest tests/infra/test_installation.py`.
  A local substitute handles Codex plugin registration.
- [The two upgrade simulations](../../tests/agentworks/test_upgrade.py)
  retain their acceptance IDs. `interaction.upgrade` covers active work,
  outstanding watches, a fresh submission and readback of completed work.
  `interaction.resume-after-upgrade` covers refusal without authority or
  runtime files and reconciliation after verified restoration. The latter
  requires one implementation, push and draft across retries. Its installed
  skill check remains separate from a scripted terminal replay.
- [The watch regression](../../tests/agentworks/test_checks.py)
  `test_monitor_reuses_pinned_workflow_after_upgrade` retains the distinction
  between tampering and a compatible, approved change.
