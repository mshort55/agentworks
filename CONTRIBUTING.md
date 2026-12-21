# Developing agentworks

Use Python 3.12 or newer and uv. Run `uv sync --locked` and
`uv run inv --list` from the checkout root. Invoke and Ruff are development
dependencies. Keep them out of the installed CLI and hosted execution.
Read the [migration testing rules](AGENTS.md#verification-during-migration)
before running any check.

## Available tasks

| Command after `uv run inv` | Effect |
| --- | --- |
| `package` | Write `.build/agentworks-source.zip` from the current commit. |
| `build` | Currently creates the public archive only. |
| `clean` | Remove the generated archive, leaving other files alone. |
| `lint` | Check Python style and formatting without running tests. |
| `test --case tests.test_selection.Selection.test_exact_only` | Check exact method selection with a synthetic dispatch spy. |

The coordinator maintains task registration, project metadata, root guidance,
ignore rules and the explicit file list in `tools/build.py`. Review each addition
to the list for permission and attribution. Packaging reads regular Git blobs
from one revision, so local edits are absent. Use `tests.fixtures.plant_markers`
only in a disposable checkout to check package boundaries.

## Planned integration points

The following interfaces reserve work for the dependency and installation
changes. Pinning, installation and removal currently stop without making changes.

- Public import maintainers own `tools/imports/`, the pinned public sources,
  notices and regeneration. Skill authors own the product entries in `skills/`.
- Dependency maintainers own `tools/fleet/`. Resolve `--fleet-root`, then
  `AGENTIC_SDLC_ROOT`, a saved path and a sibling checkout, in that order.
  Ask if unresolved. Read the exact local Git objects described by the ignored
  `fleet-dependencies.json` in this worktree. Only
  `pin-fleet --revision COMMIT [--fleet-root PATH]` may replace it after
  preview and confirmation. Keep dummy values in the tracked example.
- `build [--fleet-root PATH]` will stage verified developer skills under
  `.build/plugin/skills/` and the CLI with its runtime and Worker inputs
  under `.build/cli/`. Missing private inputs must block delivery. Report
  available planning separately. Keep public packaging independent of staging.
- Installer maintainers own `tools/install/`. `install [--fleet-root PATH] [--dev]`
  will verify staged copies before activating the plugin and CLI together.
  The stable installation, settings, receipts and recovery state must survive
  cleanup. Isolate development installs. `uninstall [--dev]` will remove only
  managed assets for the selected installation.
- Runtime maintainers own `bin/agentworks` and `automation/`. Verification
  maintainers own `bin/verify-agentworks`, `tests/agentworks/` and CI.
  Coordinate shared interfaces before modifying another owner's files.

Keep proposed changes small enough to inspect independently. Include provenance,
the targeted evidence and outstanding gaps in the review handoff.
