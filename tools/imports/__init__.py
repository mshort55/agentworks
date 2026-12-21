"""Approved names and call edges in the pinned public distribution."""

REVISION = "1fffdf0c54d934d4cde43044cdf7477ec5284dfd"
ENGINEERING = (
    "code-review",
    "codebase-design",
    "diagnosing-bugs",
    "domain-modeling",
    "grill-with-docs",
    "improve-codebase-architecture",
    "pr",
    "prototype",
    "research",
    "retro",
    "tdd",
    "to-spec",
    "to-tickets",
    "triage",
    "wayfinder",
    "wizard",
)
PRODUCTIVITY = (
    "grill-me",
    "grilling",
    "handoff",
    "to-questionnaire",
    "wait-what",
    "writing-for-agents",
)
SKILLS = ENGINEERING + PRODUCTIVITY
IMPORTED_PATHS = (
    *(f"skills/{name}" for name in SKILLS),
    "skills/agentworks-setup/templates",
    "tools/imports/templates",
)
WORKER = ("code-review", "codebase-design", "diagnosing-bugs", "pr", "tdd", "writing-for-agents")
CALLS = {
    "grill-me": ("grilling",),
    "grill-with-docs": ("grilling", "domain-modeling"),
    "improve-codebase-architecture": ("codebase-design", "grilling", "domain-modeling"),
    "retro": ("writing-for-agents",),
    "tdd": ("codebase-design",),
    "triage": ("grilling", "domain-modeling"),
    "wayfinder": ("research", "prototype", "grilling", "domain-modeling"),
}
SETUP_REFERENCES = ("code-review", "to-spec", "to-tickets", "triage", "wayfinder")
TEMPLATES = (
    "domain.md",
    "issue-tracker-github.md",
    "issue-tracker-gitlab.md",
    "issue-tracker-local.md",
    "triage-labels.md",
)
