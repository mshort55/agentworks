# Reviewing required checks

Use the ordinary [pytest command](testing.md) for quick feedback. To assess
a reviewed selection, run from the checkout root with a new private evidence
directory outside the checkout.

```sh
uv run --locked python -m tools.verification --clean \
  --require tests/unit --require tests/fast --require tests/connected \
  --evidence "$(mktemp -d)/proof"
```

Each distinct requirement must collect at least one case. Use directories,
files or public test names such as `tests/unit/test_receipt.py::test_name`.
A name includes all of its parameters. To document an optional exclusion
within a directory, pass `--optional tests/fast/test_example.py`. Include
each additional reviewed file with `--input PATH`. Omit `--clean` for
experiments on local edits. The report records the Git commit, a digest of
tracked and nonignored files, dependency lock, Python and pytest versions,
and reviewed input digests. Include ignored dependencies explicitly.

The verifier runs both passes with the root `pyproject.toml` and explicit
paths. It rejects `PYTEST_ADDOPTS` and unreviewed pytest settings, including
file exclusions that could hide a required case from both passes. When
changing pytest settings, review the selection and update
[`check_pytest_config`](../tools/verification.py) together. Check discovery
rules, hooks and plugins independently for missing cases.

Review `report.json` and the matching [monitor records](performance.md).
Compare expected cases from collection with selected and completed cases
from execution. Inspect unsuccessful cases even if pytest exited zero.
A missing final row, incomplete case, skip or failed attempt leaves the
requirement unmet. Only request `--diagnostic-retry` when authorized to
repeat the whole selection once. A passing retry leaves the first failure
in force. The rerun command starts fresh without automatic retries.

## Release rehearsal

Use a reviewed JSON plan supplied independently of the candidate. For
`--release`, include all three [required suites](testing.md#verification-schedule)
as full directories in `required`. The verifier blocks omitted suites and
symbolic links in the selected paths before collection. Replace the
placeholders and select distinct `release_checks` for release-specific risks.

```json
{
  "candidate": "full clean Git commit ID",
  "required": ["tests/unit", "tests/fast", "tests/connected"],
  "release_checks": ["tests/infra/test_installation.py"],
  "inputs": {"../reviewed-spec.md": "SHA-256 of reviewed bytes"},
  "providers": ["Hosted Actions identity"],
  "models": ["Worker model adherence"]
}
```

```sh
uv run --locked python -m tools.verification \
  --release ../reviewed.json --evidence "$(mktemp -d)/proof"
```

Paths are relative to the checkout root. Use empty provider or model lists
only when review establishes no such obligation. Each named obligation
remains unresolved here and prevents a successful exit. No old results
are imported. Keep the plan, proof and all failed attempts privately with
the candidate. Reassess changed inputs and investigate unresolved failures
before release. A trusted reviewer must check selection and changes to tests.
A candidate running as the evidence owner can change its own files.

Local pytest results establish only the checked assertions. Use
`bin/verify-agentworks` separately for authorized acceptance checks.
In its report, compare each ID's expected effect with the observed counts,
verdict and private proof. Count shared simulation fixtures once. Supply
only the anonymous assignment to a blind reviewer. A later correct verdict
preserves any earlier missed fault. Hosted and model evidence require
separate authorization and independent review.
