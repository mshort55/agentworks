# Reproduce a lost GitHub draft reply

Run in a trusted checkout with a fresh disposable [local environment](../tools/local.py).
Linux user and network namespaces, util-linux, Git, OpenSSL, gh and Python
3.12+ are required. Each command starts in its own loopback-only network.
The HTTPS listener and private client home last one command. The Git remote,
drafts, reviews and operation history belong to this worktree. The reduced
application still has no hosted GitHub access.

```sh
bin/agentworks local start
python -m tools.local_github status
source_dir="$PWD/.build/local/source"
env -i PATH=/usr/bin:/bin HOME="$PWD/.build/local/home" GIT_CONFIG_NOSYSTEM=1 \
  git -C "$source_dir" commit --allow-empty -m 'Fix pages'
sha=$(env -i PATH=/usr/bin:/bin HOME="$PWD/.build/local/home" GIT_CONFIG_NOSYSTEM=1 \
  git -C "$source_dir" rev-parse HEAD)
python -m tools.local_github push fix/pages "$sha"
pulls=repos/local/source/pulls
draft='{"head":"local:fix/pages","base":"main","title":"Pages","body":"Test","draft":true,"maintainer_can_modify":false}'
echo "$draft" | python -m tools.local_github api "$pulls" -X POST --drop-draft-reply
```

Expect gh to fail with EOF. Verify the accepted POST and `dropped` flag
before interpreting recovery. The fault expires with that invocation.

```sh
python -m tools.local_github history
python -m tools.local_github --actor reader api "$pulls/1"
python -m tools.local_github reconcile fix/pages "$sha"
echo "{\"event\":\"COMMENT\",\"body\":\"Checked\",\"commit_id\":\"$sha\"}" |
  python -m tools.local_github --actor reviewer api "$pulls/1/reviews" -X POST
python -m tools.local_github --actor reader api "$pulls/1/reviews"
```

Compare the `head` and `draft` returned by `reconcile` with the tested SHA
and the reader's `html_url`. Before draft creation the branch can have the
same head with `draft` set to `null`.

Create another match by closing the first draft and repeating the POST.
The active candidate's Automated reconciliation should now stop on ambiguity.

```sh
echo '{"state":"closed"}' | python -m tools.local_github api "$pulls/1" -X PATCH
echo "$draft" | python -m tools.local_github api "$pulls" -X POST --drop-draft-reply
python -m tools.local_github --actor reader api \
  "$pulls?state=all&head=local%3Afix%2Fpages" --paginate --slurp
python -m tools.local_github reconcile fix/pages "$sha"
python -m tools.local_github history
```

The default author can push the current source HEAD to a new local feature
branch. An update requires `--expect PRIOR_SHA` and a fast-forward. Only
attempts through these commands appear in history. A pending attempt needs
independent inspection. Direct Git writes can change refs outside that log.
URLs in responses are synthetic data. Use the local API for readback.

`bin/agentworks local stop` preserves history. Start again for API use.
Refresh picks up candidate parser edits. Reset replaces all disposable inputs
in this worktree. Remove destroys the environment. Neither operation affects
the developer installation.

## Contract and trade-offs

Run `uv run --locked pytest tests/infra/test_local_github.py` explicitly after
changes to gh, the client invocation, the substitute or the reconciliation
parser. This exercises local gh 2.106.0 on the trial host. The
[worker pin](../automation/worker/Dockerfile) was 2.100.0. The worker gate's
fixed github.com route, hosted authorization, hidden or fork resources,
GraphQL, branch protection and events still need separate evidence.

| Option | Lost draft, restart and ambiguous history | Cost and maintenance |
| --- | --- | --- |
| [Existing double](../tests/agentworks/github_service.py) | Disposable files, caller discards reply, fresh fake gh reads both matches on one constructed page. No TLS or real CLI pagination. | 0.07 s, 12 MiB peak RSS in a small probe. Keep for focused permission and payload checks. Requires fake argv handling. |
| Vercel Emulate 0.15.0 | Prior loopback pilot with gh, same-repository recovery after restart and both pages. Needed Node, TLS, path translation, persistence and disconnect wrappers. Missing fork parent blocked recovery. | 1.19 s excluding installation and certificate setup. Memory unknown. Broader REST surface, more moving parts to inspect. |
| Fullsend | Prior source inspection found qualified-head filtering inconsistent with saved refs and a missing auto_merge field. | No timing or isolation trial. Revisit if those contracts change. |
| [Local service](../tools/local_github.py) | Real gh and Git, private TLS, durable attempts and one draft per page. Reproduce from the commands above. | One ambiguous-history test took 1.31 s, 46 MiB peak RSS including pytest. Maintain only the routes and synthetic actors used here. |

These are separate synthetic observations with different setup costs. The
minimal service keeps investigation possible between commands. It models
one repository and a small REST subset. It gives no hosted approval or
worker isolation guarantee.
