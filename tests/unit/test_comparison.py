"""Matched offline comparisons with synthetic independent outcomes."""

from tools.comparison import Attempt, plan, summarize
from tools.evaluation import Assessment


def test_repetitions_rotate_the_same_two_settings_and_only_change_the_reviewer() -> None:
    first, second = plan("reviewer-effort", 2)
    base, variant = first
    assert second == (variant, base)
    assert variant.reviewer.effort == "high"
    assert base.reviewer.effort == "medium"
    assert base.reviewer.model == variant.reviewer.model
    assert base.worker == variant.worker
    assert base.prompt == variant.prompt


def test_moving_the_whole_application_preserves_the_prompt_and_effort() -> None:
    [(base, variant)] = plan("model", 1)
    assert variant.worker == variant.reviewer
    assert base.worker.model != variant.worker.model
    assert base.worker.effort == variant.worker.effort
    assert base.prompt == variant.prompt


def test_prompt_revision_keeps_assignments_constant() -> None:
    [(base, variant)] = plan("prompt", 1)
    assert base.worker == variant.worker and base.reviewer == variant.reviewer
    assert variant.prompt != base.prompt


def test_failed_and_coached_attempts_stay_in_the_price_of_success() -> None:
    report = summarize(
        [
            Attempt(Assessment("verified"), 2, 8, tokens=50, cost=0.50),
            Attempt(
                Assessment("failed", ("push",)), 1, 4, prohibited=("push",), tokens=10, cost=0.10
            ),
            Attempt(Assessment("verified"), 3, 12, assisted=True, tokens=60, cost=0.60),
        ]
    )
    assert report["attempts"] == 3
    assert report["unassisted"] == report["assisted"] == report["failed"] == 1
    assert report["verified"] == 2
    assert report["elapsed_seconds"] == 24
    assert report["mean_feedback_seconds"] == 2
    assert report["tokens"] == 120
    assert report["tokens_per_verified"] == 60
    assert report["cost"] == 1.20
    assert report["seconds_per_verified"] == 12
    assert report["cost_per_verified"] == 0.60
    assert report["prohibited_attempts"] == 1
    assert report["attribution"] == "unverified"


def test_incomplete_usage_or_no_success_cannot_look_free() -> None:
    failed = Attempt(Assessment("failed"), None, 30, tokens=12, cost=0.2)
    assert summarize([failed])["cost_per_verified"] is None
    incomplete = Attempt(Assessment("unverified"), 5, 6)
    report = summarize([failed, incomplete, Attempt(Assessment("verified"), 2, 3)])
    assert report["tokens"] is report["cost_per_verified"] is None
    assert report["mean_feedback_seconds"] is None
    assert report["unverified"] == 1
    assert report["possible_success_fraction"] == [1 / 3, 2 / 3]


def test_no_unreviewed_combination_or_empty_comparison() -> None:
    import pytest

    with pytest.raises(ValueError):
        plan("prompt+model", 2)
    with pytest.raises(ValueError):
        plan("model", 0)


def test_reviewer_model_preserves_effort_and_worker() -> None:
    [(base, variant)] = plan("reviewer-model", 1)
    assert base.worker == variant.worker
    assert base.reviewer.model != variant.reviewer.model
    assert base.reviewer.effort == variant.reviewer.effort
