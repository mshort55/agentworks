# Working on agentworks

Read [Contributing](CONTRIBUTING.md) for the build layout and task contracts.
Keep private dependencies, planning, evidence, credentials and local settings
out of commits, public packages, public CI and logs. Check the full history
of incoming changes. Hold material awaiting a redistribution decision.

## Verification during migration

- Use inspection for documentation and provenance. For a behavior change,
  agree on one exact method or verifier ID per execution and record its owner,
  reason, revision, inputs and expected effects in the local ticket first.
- Inspect setup, fixtures, hooks, wrappers and subprocesses before execution.
  Never run discovery, a suite, a class, a feature, a group, broad retries,
  or a collection of tests that adds up to a suite. This includes CI,
  subagents, qualification and final integration.
- Use `uv run inv test --case tests.module.Class.test_method` with a registered
  name. Bare `test` prints help. Review additions to the registry for hidden
  execution. Keep verifier listing read-only and require one exact ID to run.
- Save elapsed time, observations, outcome and evidence privately. Reuse
  current evidence. Avoid duplicate native and verifier runs. The coordinator
  reserves the six long integration checks for the clean candidate. Rerun only
  a failed or invalidated case. Keep missing evidence pending.
- Use disposable homes and controlled services. Never change personal clients,
  activate hosted work, publish, merge or run live exercises without separate
  approval. Work approval and publication consent stay separate in Guided.
