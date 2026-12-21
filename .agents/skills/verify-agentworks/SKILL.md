---
name: verify-agentworks
description: Inspect the local agentworks verification catalog and review evidence for one explicitly authorized check.
---

# Verify agentworks

Start with `bin/verify-agentworks list --check ID --json`. Require one exact match.
Inspect every named fixture and nested command. Check the owner, reason, inputs
and prior evidence before dispatch. Use only the current clean candidate.

Run `bin/verify-agentworks run --check ID --json` once on authorization.
Use `status RUN --json` to inspect supporting proof and `report RUN --json`
to save the current readback. Only a missing, blocked or interrupted product
observation can resume with `resume RUN --check ID`. A changed candidate
requires new evidence. Never widen a failed selection.

The report describes the entire catalog. Inspect the selected result and its
attempts individually. A successful process exit, simulated result or partial
observation cannot establish live acceptance. Keep proof in a private directory
outside the checkout with `--evidence PATH`. No external activity is allowed.

See [blind verification](features/qualification.md).

Synthetic dependencies are the default. For a private check, use an approved
manifest in this checkout and supply `--fleet-root PATH` explicitly on both
run and resume. Keep all records private. The verifier binds the selected
inputs to the run and uses an isolated Linux network namespace with loopback.
A changed manifest cannot resume an earlier run.

Read the [local checks](features/local.md), [command comparisons](features/commands.md),
[simulations](features/simulations.md) or [Playground limits](features/playground.md)
for the relevant evidence boundary.
