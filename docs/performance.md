# Timing local checks

Run `uv run pytest` in the worktree. Copy the first failure or slowest case
command from the terminal to rerun that selection from the repository root.
For parametrized cases, keep `--case-digest` on the command. It matches the
full pytest ID on the same inputs without printing the parameter in the
monitor. Use `--durations=10` for pytest's slowest phases or `--child-cpu`
to attribute waited-for child CPU to each serial case in the saved report.

## Reading a run

The monitor writes a private JSON Lines file under `.build/pytest/`. The
selection records the Git commit and flags a dirty tree. A dirty label cannot
identify the exact edits. Failures record the phase and elapsed seconds as
they occur. Each case reaching teardown records its own outcome and setup,
execution and cleanup seconds. A completed case can have failed or skipped.
The final row includes the exit status. An interruption can leave partial
phases or a file without a final row. Keep that file as incomplete evidence.

- Linux wall time starts at process creation, to the nearest kernel tick,
  or at monitor import if the process start is unavailable. Startup includes
  collection. CPU includes the runner and waited-for children. Peak resident
  memory in KiB covers the runner. The report also gives the largest child
  peak when available.
- Report measured setup counts through pytest's `record_property` using
  `cache_hit`, `cache_miss` and `retry` with nonnegative integer values.
  Counters cover reported events in completed cases. Zero retries means
  no retries reported. JSON `null` means absent or unmeasured.
- The monitor saves public test names and timings, omitting raw parameters,
  arguments, output, environment and tracebacks. Use synthetic values and
  public test names, including explicit parameter IDs. The default disables
  pytest's ID cache. The monitor hashes generated text and byte parameter IDs
  and limits failures in those cases to a location and exception type.
  Other output, including uncaptured prints, can still expose values.
  Keep terminal output private.

## Comparing feedback

Case targets include setup and cleanup. Warnings are advisory at 10 ms for a
unit and 1 s for a focused integration. The corresponding suite targets are
5 s and 60 s of case time. Start an outer timer immediately after an edit,
for example `time uv run --locked pytest tests/unit`. Include command startup,
refresh and the wait for the useful result in the 10 s feedback target.
The monitor warns if pytest alone exceeds that target. Compare pre-merge
checks against 5 minutes and comprehensive simulations against 15 minutes
when timing those workflows separately.

Compare serial runs on the same machine, revision, environment, inputs,
selection, coverage and concurrency. Check individual verdicts. With
dependencies installed, run the same command twice with an empty temporary
`PYTHONPYCACHEPREFIX` to sample cold then warm Python caches. Use fresh directories for each pair. Alternate
pairs with and without `-p no:tools.pytest_monitor` to estimate overhead.
Keep medians, ranges and outliers for each condition. Report downloads,
external waits and inference separately. Establish this baseline before
evaluating parallel execution.
