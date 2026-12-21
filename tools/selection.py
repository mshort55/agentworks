"""Dispatch one reviewed unittest method without importing other tests."""

import importlib
import unittest

USAGE = "Select one method with uv run inv test --case tests.module.Class.test_method"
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


def select(arguments: list[str], case: str) -> str | None:
    """Check the complete request since Invoke accepts chained and repeated tasks."""
    if arguments == ["test"] and not case:
        return None
    if arguments not in (["test", "--case", case], ["test", f"--case={case}"]):
        raise ValueError(USAGE)
    if case not in CASES:
        raise ValueError(f"Unknown test method. {USAGE}")
    return case


def run_method(name: str) -> bool:
    if name not in CASES:
        raise ValueError(USAGE)
    module, cls, method = name.rsplit(".", 2)
    test_class = getattr(importlib.import_module(module), cls)
    if not issubclass(test_class, unittest.TestCase) or method not in vars(test_class):
        raise ValueError("Registered method is missing")
    case = test_class(method)
    if case.id() != name:
        raise ValueError("Registered method resolved to a different case")
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([case]))
    return result.testsRun == 1 and result.wasSuccessful() and not result.skipped
