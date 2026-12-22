"""An approved prerequisite remains binding across a saved release."""

import pytest
from agentworks import dependencies
from agentworks.contracts import JsonObject


def test_release_requires_each_merge_and_the_package_for_that_merge() -> None:
    item = dict(depends_on=["merge:api", "release:data"])
    gates = {"api": {"condition": "merge", "merge": "a" * 40}}
    assert dependencies.next_stage(item, gates) == "prerequisite"
    gates["data"] = {"condition": "release", "merge": "b" * 40}
    assert dependencies.next_stage(item, gates) == "release"
    gate = dict(gates["data"], release=dict(merge="b" * 40, installed=True, contains_change=True))
    assert dependencies.next_stage(item, dict(gates, data=gate)) == "implement"


def test_package_for_a_different_merge_cannot_release_consumer() -> None:
    item = dict(depends_on=["release:data"])
    gate = dict(
        condition="release",
        merge="a" * 40,
        release=dict(merge="b" * 40, installed=True, contains_change=True),
    )
    assert dependencies.next_stage(item, dict(data=gate)) == "release"


@pytest.mark.parametrize(
    "changed",
    [
        {"html_url": "https://github.com/team/app/pull/7"},
        {"base": dict(repo=dict(full_name="team/other"), ref="main")},
        {"base": dict(repo=dict(full_name="team/app"), ref="next")},
        {"base": None},
        {"merge_commit_sha": "short"},
        {"merge_commit_sha": 12},
        {"merged": 1},
    ],
)
def test_changed_pr_cannot_prove_a_merge(changed: JsonObject) -> None:
    url = "https://github.com/team/app/pull/1"
    draft = dict(pr=url, destination="team/app", base="main")
    actual = dict(
        html_url=url,
        state="closed",
        merged=True,
        merge_commit_sha="f" * 40,
        base=dict(repo=dict(full_name="team/app"), ref="main"),
    )
    with pytest.raises(ValueError):
        dependencies.merged(draft, actual | changed)
