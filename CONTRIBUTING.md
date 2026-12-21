# Install and develop agentworks

Use a local Git checkout, Python 3.12 or newer, uv and Codex with local plugin
support. Run `uv sync --locked` and `uv run inv --list` from the checkout root.
Read the [verification rules](AGENTS.md#verification-during-migration) before
running any checks. The CLI and hosted runtime use no Invoke tasks.

## Choose an installation

For independent planning, start with no private manifest and run
`uv run inv install`. This installs the 22 public skills, repository setup
and advice. Guided, Automated and the terminal command need additional inputs.
A missing dependency cannot downgrade a working delivery installation.

For delivery, check that `git check-ignore organization.json` lists the file.
Put your organization's reviewed `organization.json` at the checkout root.
Keep it private. Run `uv run inv install --org-root PATH` with the root of
the authorized local Git checkout containing your skills. The installer
uses that option first, then `AGENTWORKS_ORG_ROOT`, then the checkout
saved by a previous installation. It reads the approved commit directly
without switching branches, searching sibling directories or fetching.

### Prepare an organization configuration

If you maintain the integration, copy [the example](organization.example.json)
to the ignored `organization.json`. The example contains fictional names
and zero digests. An existing reviewed file needs no regeneration.

1. Map `architecture`, `commits`, `issues` and `pull-requests` to separate
   directories relative to the private checkout. Each needs a `SKILL.md`
   whose name matches the directory. Use unique lowercase names with digits
   or hyphens and avoid names already supplied by agentworks.
2. Keep those four capabilities in `worker`. Add optional skills to `skills`
   for local use. Include an optional capability in `worker` only if its
   entire directory is approved for remote use. The example keeps
   `reference` local. Review every supporting file, including templates.
3. In a private terminal run
   `uv run inv pin-org --revision COMMIT --org-root PATH`.
   Review the full commit, local and Worker selections, additions, removals
   and digests before confirming. The command records the selected files
   and hashes in the ignored configuration. Keep credentials elsewhere.
4. Reinstall after changes. Installation checks the full file inventory
   and hashes against the pinned Git objects. Share the reviewed configuration
   only with authorized developers who can access that same commit.

### Use the installed plugin

Keep `~/.local/bin` on PATH. Start a fresh Codex session and call
`$agentworks:ask-agentworks` for read-only advice. In the source repository,
use `$agentworks:agentworks-setup` to preview missing team guidance.
`$agentworks:agentworks-guided` separates approval for work, push and
draft publication. `$agentworks:agentworks-automated` uses the installed
`agentworks` CLI. Keep personal and organization skills installed independently.
Use qualified names such as `$agentworks:tdd` to select this plugin.

Rerun the same install command to upgrade. Use `uv run inv uninstall`
to remove managed local copies and registration. Use `--dev` on both
commands for a separate installation. Follow the printed CODEX_HOME and
PATH instructions in a dedicated shell. Installation and removal leave
hosted resources, source guidance and recovery records alone.

## Configure Automated separately

Before enabling Automated, obtain permission to store the Worker in the
developer's private Actions repository history and transfer it to managed
OpenShell workers. Confirm access to the target and Jira separately.
A local installation provides no such authority.

Supply private build settings in `~/.config/agentworks/deployment.json`
before installation. Use `jira_source` for the reviewed Jira MCP Git URL
in the form `https://github.com/OWNER/REPO.git#FULL_COMMIT` with a 40-digit
hexadecimal commit. Hosted setup requires this input. For a separately
authorized Playground supply `playground` as `OWNER/REPO` and `project`
as its Jira project key together. Omit both for ordinary work. Never
include credentials. Reinstall after changing these values.

With authorized access, `agentworks setup --plan` inspects prerequisites
without provisioning. The default gateway and workspace are both
`agentworks`. Override them independently with `--gateway` and `--workspace`.
Setup and hosted upgrades require an explicit `agentworks setup` request.
Read the [Automated workflow](skills/agentworks-automated/SKILL.md) before
any transfer, validation or submission.

## Build and verify

| Command after `uv run inv` | Effect |
| --- | --- |
| `build [--org-root PATH]` | Stage local copies under `.build/`. |
| `package` | Produce the public source archive from the current commit. |
| `clean` | Remove disposable stages and the archive. Keep the pin and installation. |
| `lint` | Check Python style and formatting without executing tests. |
| `test --case tests.test_selection.Selection.test_exact_only` | Exercise exact selection with a synthetic dispatch spy. |

See the [architecture](docs/ARCHITECTURE.md) for boundaries and ownership.
List a verification check with `bin/verify-agentworks list --check ID --json`.
Review its fixtures before assigning a run. Read the
[verifier guide](.agents/skills/verify-agentworks/SKILL.md) for isolation
and evidence requirements. Keep the review handoff explicit about untested behavior.
