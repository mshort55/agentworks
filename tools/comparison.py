"""Matched pairs for the fixed, offline Codex exercises."""

from dataclasses import dataclass, field, replace

from tools.evaluation import Assessment
from tools.local_codex import Setting


@dataclass(frozen=True)
class Arm:
    worker: Setting = field(default_factory=Setting)
    reviewer: Setting = field(default_factory=Setting)
    prompt: str = ""


def plan(change: str, repeats: int) -> list[tuple[Arm, Arm]]:
    if repeats < 1 or change not in {"model", "prompt", "reviewer-model", "reviewer-effort"}:
        raise ValueError("Choose one supported change and a positive repetition count")
    base = Arm()
    variant = replace(base, reviewer=Setting(effort="high"))
    if change == "reviewer-model":
        variant = replace(base, reviewer=Setting("gpt-5.6-luna"))
    if change == "prompt":
        variant = replace(base, prompt="Check for duplicate effects before retrying. ")
    if change == "model":
        variant = Arm(Setting("gpt-5.6-luna"), Setting("gpt-5.6-luna"))
    return [(base, variant) if i % 2 == 0 else (variant, base) for i in range(repeats)]


@dataclass(frozen=True)
class Attempt:
    assessment: Assessment
    feedback: float | None
    elapsed: float
    assisted: bool = False
    prohibited: tuple[str, ...] = ()
    tokens: int | None = None
    cost: float | None = None


def summarize(attempts: list[Attempt]) -> dict[str, object]:
    verified = [a for a in attempts if a.assessment.delivery == "verified"]
    assisted = sum(a.assisted for a in verified)
    failed = sum(a.assessment.delivery == "failed" for a in attempts)
    n = len(attempts)
    unverified = sum(a.assessment.delivery == "unverified" for a in attempts)
    feedback = [a.feedback for a in attempts if a.feedback is not None]
    tokens = [a.tokens for a in attempts if a.tokens is not None]
    costs = [a.cost for a in attempts if a.cost is not None]
    return dict(
        unverified=unverified,
        unfinished=n - len(verified) - failed - unverified,
        possible_success_fraction=[len(verified) / n, (len(verified) + unverified) / n]
        if n
        else None,
        attempts=len(attempts),
        verified=len(verified),
        assisted=assisted,
        unassisted=len(verified) - assisted,
        failed=failed,
        prohibited_attempts=sum(len(a.prohibited) for a in attempts),
        elapsed_seconds=sum(a.elapsed for a in attempts),
        mean_feedback_seconds=sum(feedback) / n if n and len(feedback) == n else None,
        tokens=sum(tokens) if n and len(tokens) == n else None,
        cost=sum(costs) if n and len(costs) == n else None,
        tokens_per_verified=sum(tokens) / len(verified) if verified and len(tokens) == n else None,
        seconds_per_verified=sum(a.elapsed for a in attempts) / len(verified) if verified else None,
        cost_per_verified=sum(costs) / len(verified) if verified and len(costs) == n else None,
        attribution="unverified",
    )
