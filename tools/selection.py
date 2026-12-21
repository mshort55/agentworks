"""Dispatch explicitly named methods after validating the full request."""

import importlib
import unittest

USAGE = (
    "Repeat --case for each registered method, keeping staged delivery cases separate.\n"
    "uv run --locked invoke test --case tests.test_selection.Selection.test_exact_only "
    "--case tests.agentworks.test_timing.Timing.test_narrow_selections"
)
# Review nested calls and fixture setup before adding a method here.
CASES = frozenset(
    {
        "tests.test_selection.Selection.test_exact_only",
        "tests.test_organization.Organization.test_confirm_pin",
        "tests.test_organization.Organization.test_rebuild",
        "tests.test_imports.Imports.test_regeneration",
        "tests.test_imports.Imports.test_distribution",
        "tests.test_imports.Imports.test_lint_scope",
        "tests.test_entries.Entries.test_routing",
        "tests.agentworks.test_verifier.Selection.test_bound_inputs",
        "tests.agentworks.test_verifier.Selection.test_batch",
        "tests.test_entries.Entries.test_onboarding",
        "tests.test_entries.Entries.test_advice",
        "tests.agentworks.test_verifier.Selection.test_exact_check",
        "tests.agentworks.test_timing.Timing.test_disposable_copies",
        "tests.agentworks.test_timing.Timing.test_compatible_observations",
        "tests.agentworks.test_timing.Timing.test_narrow_selections",
        "tests.test_delivery_boundaries.Boundaries.test_declined_publication",
        "tests.test_delivery_boundaries.Boundaries.test_validation_replay",
        "tests.test_delivery_boundaries.Boundaries.test_denied_transfer",
        "tests.test_routing.Routing.test_playground",
        "tests.test_routing.Routing.test_worker_integrity",
        "tests.test_install.Install.test_guided_cache",
        "tests.test_install.Install.test_interrupted_activation",
        "tests.test_install.Install.test_lifecycle",
        "tests.test_install.Install.test_coexistence",
    }
)


def unit(name: str) -> unittest.TestCase:
    if name not in CASES:
        raise ValueError(USAGE)
    module, cls, method = name.rsplit(".", 2)
    test_class = getattr(importlib.import_module(module), cls, None)
    if (
        not isinstance(test_class, type)
        or not issubclass(test_class, unittest.TestCase)
        or not callable(vars(test_class).get(method))
    ):
        raise ValueError("Registered method is missing")
    case = test_class(method)
    if case.id() != name:
        raise ValueError("Registered method resolved to a different case")
    return case


def run(arguments: list[str], names: list[str]) -> bool:
    """Check the complete request since Invoke accepts chained and repeated tasks."""
    tokens = iter(arguments)
    if next(tokens, None) != "test":
        raise ValueError(USAGE)
    for name in names:
        flag = next(tokens, None)
        if flag == "--case":
            if next(tokens, None) != name:
                raise ValueError(USAGE)
        elif flag != f"--case={name}":
            raise ValueError(USAGE)
    if next(tokens, None) is not None:
        raise ValueError(USAGE)
    if not names:
        print(USAGE)
        return True
    if not all(name in CASES for name in names):
        from tests.agentworks.acceptance import timing

        if not all(name in timing.DELIVERY for name in names):
            raise ValueError(f"Unknown or mixed test methods. {USAGE}")
        return timing.run(names, [])
    if len(set(names)) != len(names):
        raise ValueError("Select distinct unit methods.")
    cases = [unit(name) for name in names]
    runner = unittest.TextTestRunner(verbosity=2, failfast=True)
    for case in cases:
        result = runner.run(unittest.TestSuite([case]))
        if result.testsRun != 1 or not result.wasSuccessful() or result.skipped:
            return False
    return True
