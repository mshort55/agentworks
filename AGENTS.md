# Developing agentworks

- Before exploring the codebase, read the [glossary](GLOSSARY.md) and
  relevant [architecture decisions](docs/adr/).
- When writing or updating agent instructions, skills or their supporting
  documentation, use [writing-for-agents](skills/writing-for-agents/SKILL.md).
- Before changing imported skills or templates, read the
  [provenance and regeneration guide](tools/imports/PROVENANCE.md).
- Run `uv run --locked invoke lint` for Python checks. When adding a lint,
  formatting or type check, exclude [IMPORTED_PATHS](tools/imports/__init__.py).
  Keep verifying the integrity of imported skills and templates.
