# Keep private skills separate from public releases

Delivery depends on private organizational guidance. Each checkout assembles its own disposable dependencies in the Git-ignored `.build/` directory so developers can inspect and rebuild them independently across worktrees. Keep private inputs and generated copies out of Git history, public releases and public CI.

Build public packages from an explicit list of public files. Git ignore rules alone cannot prevent an archive from including local build outputs. Keep credentials, persistent settings and recovery records outside `.build/` so cleaning it cannot destroy them.

Install verified copies of the Codex plugin, CLI and required release inputs separately from the build directory. This lets developers clean or rebuild a checkout while the installed release remains usable. Keep development installations isolated from the regular plugin and CLI.

For public upstream skills, pin the source revision and record adaptations so maintainers can reproduce the distribution and review updates.

Each worktree keeps its private `organization.json` at the checkout root, outside `.build/`. Git ignores this file. It maps delivery capabilities to skill directories and records the reviewed commit and expected file digests. The [public example](../../organization.example.json) uses fictional names and placeholder digests. Cleaning or rebuilding preserves the private configuration.

The local plugin receives every mapped skill. The Worker receives only the private skills listed in `worker`, alongside its public skills. This lets an organization keep optional guidance local. Review each selected directory, including its supporting files, before approving it for remote use.

Read private skills from the reviewed revision in an authorized local checkout. Verify the files so changing branches cannot silently alter a release. Developers without those inputs can use independent planning skills. Both delivery tracks require verified private dependencies.

Automated recovery needs the exact Worker skill set used for the run. Retain that bundle in the private Actions repository only where the organization permits storage and transfer to workers.
