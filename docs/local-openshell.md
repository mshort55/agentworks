# Can the local gateway run the worker?

**Blocked at the CLI version check.** No disposable engine or gateway was
authorized for this trial. The worker image, startup time, resource use,
execution, policy enforcement and cleanup after interrupted provisioning
remain unverified. The procedure below needs no HyperShell access.

## Repeat the offline checks

From a trusted checkout on Linux with Python 3.12+, a trusted OpenShell CLI
on PATH and permission to create user and network namespaces, run

```sh
git rev-parse HEAD
uname -sm
dpkg-query -W moby-cli moby-engine moby-buildx  # Debian-based pilot host
env -i PATH="$PATH" /usr/bin/time -f 'wall=%e user=%U system=%S peak_rss_kib=%M' \
  /usr/bin/python3 -B -m unittest -v tests.infra.openshell_offline
```

The [checks](../tests/infra/openshell_offline.py) use empty temporary homes
and run only `--version` and `policy lint` in isolated network namespaces.
They never call Docker, register a gateway or run setup. Even planning a
production install can [probe an engine](../automation/agentworks/openshell.py).

With application sources at `333ec39`, Linux aarch64, 12 logical CPUs and
36 GiB RAM, the command took 0.09 s wall, 0.06 s CPU and 21,560 KiB peak RSS.
These are offline costs only.

| Observation | Result |
| --- | --- |
| CLI version | Failed. PATH returned `0.1.11-rhaiv.1`. The [CLI and gateway pin](../automation/agentworks/openshell.py) requires `0.1.12-rhaiv.3`. No other installation was examined. |
| Installed packages | Moby CLI and engine 29.10.1, Buildx 0.39.1. The engine's running version, driver support and availability are unknown. |
| Listener policy | The older CLI parsed the coding base with a single test route and rejected a string for the numeric policy version. No request was made. |
| [Staged worker](../tools/staging.py) | Two synthetic Jira source revisions produced different build tags. The output image digest is unknown. |
| Interrupted staging | SIGINT after the staged Dockerfile appeared left zero temporary entries and an adjacent marker unchanged. This covers Python staging only. |

## Test worker transfer and role checks offline

On Linux with user and network namespaces, run

```sh
uv run --locked unshare -Urn python -m pytest tests/infra/worker_offline.py
```

The [worker checks](../tests/infra/worker_offline.py) interrupt and restart
the Git exporter, then inspect the publisher and disposable destination for
the exact tested commit and tree. A Git pre-receive hook records proposed
updates. Separate cases change the digest, supply an extra commit with the
same tree and move the publisher head. The publication tool also attempts
to close a draft with each of two roles. The synthetic GitHub service
records write requests before applying them.

These checks use host Python and Git, loopback HTTP, a local bare remote
and a substitute for gh. They leave the pinned image and clients, HTTPS
routing, sandbox enforcement, isolation between workspaces and cleanup
after a gateway interruption unverified.

## Smallest real trial, once authorized

1. Reserve a disposable Linux VM with Landlock and native AMD64 execution
   or verified emulation. Give it its own Docker socket, data root, build
   cache, gateway storage, ports and private CLI home. Disable external
   egress. Preload the matching downstream CLI, gateway, supervisor and
   runtime artifacts. Check their approved digests and the CLI checksum.
   Verify the version using the dedicated endpoint. The older CLI's
   `gateway add` registers an endpoint, so a server must already exist.
2. Preload the approved [worker](../automation/worker/Dockerfile) and
   verify the gateway resolves its immutable digest. Use a private,
   VM-local registry if necessary, with pull-only access for the gateway.
   Rebuilding requires the [pinned base](../automation/agentworks/image.py),
   locked wheels, reviewed Jira Git revision and checksum-pinned x86_64
   Codex archive. The production builder pushes on a miss. Even reuse requires
   registry inspection and access evidence. Keep it out of
   this preloaded trial.
3. Provide local DNS and trusted TLS for a disposable `worker.test:443`
   listener. Serve a fresh challenge on `/permitted`. Verify both that
   path and `/denied` respond from a control client, then start a fresh
   request log. Serialize the tested policy with
   `python3 -B -c 'import json; from tests.infra.openshell_offline import trial_policy; print(json.dumps(trial_policy()))'`.
4. Use explicit gateway and workspace arguments on every operation.
   Record a unique owner marker before `sandbox create`. Use the image
   digest, generated policy, marker annotation and
   `--detach --no-auto-providers --no-create-retry --no-tty`. Attach zero
   providers. Check admission, effective policy, UID and actual image.
   Run [the tool inventory](../automation/agentworks/worker.py) and
   compare `/etc/agentworks-build` with the approved input tag. The
   [installation](../automation/agentworks/installation.py) expects Git
   2.47.3, gh 2.100.0, Python 3.12.16, Node 24.21.0, Jira MCP 0.3.0,
   Codex CLI 0.175.0 and working `flock`.
5. With `sandbox exec --no-tty --no-login-shell`, have
   `/usr/bin/python3.12` GET the challenge, write its SHA-256 to
   `/sandbox/result` and try GET on `/denied`. Download the file separately
   and compare against the listener's challenge. Require exactly one
   permitted request, an explicit policy denial in independent sandbox
   telemetry and zero denied requests at the listener. Timeouts, DNS or
   TLS failures leave enforcement unverified.
6. Record cold and warm time to verified output, CPU, peak memory, disk
   usage and cleanup duration. Repeat with interruption during create.
   Reconcile by marker and immutable IDs before removing owned resources.
   Verify absence in both gateway and engine and recheck a sibling marker.
   If ownership is uncertain, stop and inspect. Never prune shared storage.

## Additional delivery checks

One provider-free task cannot establish role isolation or trusted transfer.
For full local delivery use two principals restricted to separate workspaces,
[synthetic provider profiles](../automation/agentworks/providers.py) and
independent local ownership records. Verify [cross-workspace denial](../automation/agentworks/provision.py)
and the [private HTTPS Git handoff](../automation/agentworks/transfer.py)
on port 443 with readable service names and bearer passthrough. Keep the
hosted OIDC, registry and Actions checks intact. No company deployment,
real credentials or model calls are needed to attempt the smaller trial.
