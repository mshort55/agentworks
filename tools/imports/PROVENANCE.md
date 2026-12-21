# Public skill sources

The distribution includes 22 skills from
[Matt Pocock’s 1.3.2 release](https://github.com/mattpocock/skills/tree/1fffdf0c54d934d4cde43044cdf7477ec5284dfd).
The [selection](__init__.py) maps the two promoted buckets to flat skill
directories. Exclude ask-matt, implement, implement-spec,
setup-matt-pocock-skills and teach. Keep all support files, invocation
restrictions and the upstream MIT notice with each selected skill.
The five onboarding guides and their notice come independently from the
upstream setup directory and root license. The setup workflow stays out.

The PR skill credits Dex Horthy’s HumanLayer show-me skill. Keep both the
original [credit file](../../skills/pr/CREDITS.md) and the four metadata
fields. The credits do not specify a revision. We append the contemporaneous
[HumanLayer MIT notice](https://github.com/humanlayer/skills/blob/bba9d13ab34f0a87f1cc33df4dd196372393ddfc/LICENSE)
to the PR license, using the vendored [notice](HumanLayer-LICENSE).
The generator checks its SHA-256 digest.

## Regeneration

From the repository root, compare the committed files against pinned local
Git objects with `python -m tools.imports.generate /path/to/skills`.
Add `--output /path/to/new-directory` to generate a separate tree for
inspection. Add `--pristine` with that option for the exact upstream bytes,
including one copy of the upstream root license per skill and template set.
The comparison tree lacks the additional HumanLayer notice. Use only the
adapted distribution for installation and packaging.

The generator reads the exact public commit. It never switches branches,
updates the pin or installs tools. Review every changed dependency, helper
and notice before adopting a later pin. The wizard shell template contains
an example that changes external resources. Inspect it as source only.
The diagnosis shell template has a separate controlled input check.

## Nested calls

`CALLS` records the seven named callers, including TDD’s conditional call
to codebase-design. Keep all named callees present for each supported set.
`SETUP_REFERENCES` identifies five callers pointing at the omitted setup
workflow. The distribution redirects these
references to `$agentworks:agentworks-setup`. The Worker reports missing guidance
to the developer instead of starting onboarding. The generator qualifies calls
inside the plugin so personal copies remain independent. TDD in the isolated
Worker uses its pinned codebase-design skill. Of the six Worker imports, these
routing changes affect only code-review and TDD. The additional PR notice
remains part of the distribution.
