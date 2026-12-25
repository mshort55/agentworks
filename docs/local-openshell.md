# Can the local gateway run the worker?

A provider-free trial ran the [ARM64 development worker](#build-the-arm64-development-worker)
on a private Docker gateway independently of HyperShell. It used controlled Codex
responses and local GitHub and Jira substitutes. Run `agentworks local status`
to see the reduced environment's readiness, recorded OpenShell activity by run
and any sandboxes awaiting retirement evidence. Status reads local records
without probing the current gateway or granting permission to start new work.

The [release trial](#smallest-real-trial-once-authorized)
requires an approved AMD64 worker and matching OpenShell components.

## Prepare the ARM64 development base

The [development Dockerfile](../tools/arm64-base/Dockerfile) pins an ARM64
Python image, signed [Debian snapshots](https://snapshot.debian.org/) and
the published [Node](https://nodejs.org/en/blog/release/v24.21.0) and
[gh](https://github.com/cli/cli/releases/expanded_assets/v2.100.0) archives.
Review those pins together when updating the toolchain. The build checks
versions and exercises `flock` as the `sandbox` user in `/sandbox`.

From the repository root, check the inventory script offline with synthetic
tools. This leaves Docker and the actual package installation untested.

```sh
uv run --offline --locked pytest -x tests/fast/test_arm64_base.py
```

Get explicit permission for the pinned public downloads and build on the
chosen ARM64 engine. Set `DEV_DOCKER_SOCKET` to its absolute socket path.
Run from the repository root with Docker and its system Buildx plugin.

### Check the build on a shared socket

Use this only if the developer approves shared storage. The Docker driver
needs OCI export support. This command writes a private archive without
loading, tagging or pushing an image. BuildKit can retain cache and build
history even with `--no-cache`.

```sh
set -eu
umask 077
work=$(mktemp -d)
printf 'Private build directory: %s\n' "$work"
mkdir "$work/docker"
env -i PATH=/usr/bin:/bin HOME="$work" DOCKER_CONFIG="$work/docker" \
  BUILDX_GIT_INFO=0 BUILDX_GIT_LABELS=0 BUILDX_NO_DEFAULT_LOAD=1 \
  timeout --signal=INT --kill-after=45s 900s \
  docker --host "unix://${DEV_DOCKER_SOCKET:?approved socket required}" \
  buildx build --builder default --no-cache --platform linux/arm64 \
  --provenance=false --output "type=oci,dest=$work/base.tar" \
  --progress plain tools/arm64-base
```

Check the exported manifest digest against the build output. Verify
`linux/arm64`, user `sandbox` and working directory `/sandbox` in the image
config. Remove only the temporary directory after inspection.

On 2026-12-24, `9ad8e21` built in 30.85 s including downloads and export
through `/var/run/docker.sock` with Docker 29.10.1-1 and BuildKit 0.35.1.
Package installation and the tool checks passed. Inspection verified all
nine layers and the sandbox identity. The archive and temporary client
home were removed. Storage isolation and worker enforcement remain unverified.

### Load the base on a dedicated engine

Use a dedicated socket and isolated storage for this local load.

```sh
set -eu
work=$(mktemp -d)
printf 'Private build directory: %s\n' "$work"
env -i PATH=/usr/bin:/bin HOME="$work" DOCKER_CONFIG="$work/docker" \
  docker --host "unix://${DEV_DOCKER_SOCKET:?dedicated socket required}" \
  buildx build --platform linux/arm64 --load --iidfile "$work/base.id" \
  tools/arm64-base
cat "$work/base.id"
```

Keep the local ID for inspection.

## Build the ARM64 development worker

Get approval to send the reviewed Jira MCP source to the chosen builder,
fetch release metadata, download the base inputs, locked wheels and Codex,
and export the image. Use dedicated storage unless the developer accepts
the [shared cache and history](#check-the-build-on-a-shared-socket). The
[release builder](../automation/agentworks/image.py) targets AMD64 and
can push images. Keep it out of this build.

Run from a clean agentworks checkout with Python 3.12+, Git and curl.
Set `JIRA_ROOT` to the local Jira MCP checkout root, `JIRA_COMMIT` to
the full reviewed commit and `DEV_DOCKER_SOCKET` to the approved ARM64
socket path. Run both commands together for each new build. The
[staging command](../tools/arm64_worker.py) copies committed inputs only
and resolves the [current stable Codex release](https://github.com/openai/codex/releases/latest)
once. Its version and archive checksum enter the development build ID.

```sh
set -eu
umask 077
work=$(mktemp -d)
printf 'Private build directory: %s\n' "$work"
mkdir "$work/docker"
env -i PATH=/usr/bin:/bin HOME="$work" python3 -B -m tools.arm64_worker \
  "${JIRA_ROOT:?checkout required}" "${JIRA_COMMIT:?commit required}" "$work/context"
env -i PATH=/usr/bin:/bin HOME="$work" DOCKER_CONFIG="$work/docker" \
  BUILDX_GIT_INFO=0 BUILDX_GIT_LABELS=0 BUILDX_NO_DEFAULT_LOAD=1 \
  timeout --signal=INT --kill-after=45s 900s \
  docker --host "unix://${DEV_DOCKER_SOCKET:?approved socket required}" \
  buildx build --builder default --no-cache --platform linux/arm64 \
  --provenance=false --output "type=oci,dest=$work/worker.tar" \
  --progress plain "$work/context"
```

Compare the final inventory’s build ID and Codex version with the staging
output. Record the OCI manifest digest separately. The network-disabled
inventory runs as `sandbox` and imports Jira MCP without starting a server.
After inspection, remove the printed directory, including its copy of the
Jira source. If the build fails or stops early, confirm it has ended and
clean up that same directory. Gateway execution and sandbox enforcement
require separate authorization.

On 2026-12-24 the shared engine built and exported the worker in 58.28 s.
BuildKit reused cached source inputs. The inventory reported Jira MCP
0.3.0 and Codex CLI 0.180.0. Inspection verified all 16 layers, the ARM64
Codex executable and all five installed Jira modules against the staged
source. The exported image was removed after inspection.

## Verify an ARM64 development bundle offline

Use a private directory with exclusive access. Obtain separate approval for
downloads. The [checker](../tools/arm64_openshell.py) records the exact
filenames, sizes and SHA-256 values for these inputs.

- Place the three [upstream v0.1.12 release archives](https://github.com/ai-openshell/openshell/releases/tag/v0.1.12)
  for the CLI, gateway and Docker driver in the directory.
- Place both Linux ARM64 platform manifests from the Quay
  [sandbox](https://quay.io/v2/ai-openshell/sandbox/manifests/0.1.12)
  and [supervisor](https://quay.io/v2/ai-openshell/supervisor/manifests/0.1.12)
  indexes and their configuration and layer blobs under `blobs/sha256/`.
  Name each file by its hexadecimal digest and preserve its original bytes.

From the repository root, run

```sh
python3 -B -m tools.arm64_openshell "${BUNDLE:?private directory required}"
```

A successful check prints both immutable image references. Only the pinned
files are checked. Keep the bundle unchanged and use those references when
verifying an authorized load. The command does no extraction, installation,
network access or Docker operations. Runtime compatibility, enforcement and
the [downstream AMD64 release trial](#smallest-real-trial-once-authorized)
remain separate checks.

## Repeat the offline checks

The [fast staging check](../tests/fast/test_actions_coordination.py) verifies
that the staged Dockerfile pins each synthetic Jira revision and that changing
the revision changes the worker build tag. It needs neither Docker nor OpenShell.

```sh
uv run --offline --locked pytest tests/fast/test_actions_coordination.py::test_worker_build_identifies_staged_jira_revision
```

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
| Installed packages | Moby CLI and engine 29.10.1, Buildx 0.39.1. This command reads installed packages only. |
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

1. Reserve a disposable Linux host or VM with Landlock and native AMD64
   execution or verified emulation. Give it its own Docker socket, data
   root, build cache, gateway storage, ports and private CLI home. Disable external
   egress. Preload the matching downstream CLI, gateway,
   [Docker driver](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-gateway/src/docker.rs),
   supervisor and runtime. Check their approved digests and the CLI checksum.
   [Configure the gateway](https://docs.nvidia.com/openshell/v0.1.12/how-it-works/gateways/configuration)
   with the dedicated socket and pinned runtime and supervisor images.
   Start it before registering its endpoint with `gateway add`. Verify
   the CLI and gateway versions against the downstream pin.
2. Preload the approved [worker](../automation/worker/Dockerfile) and
   verify the gateway resolves its immutable digest. Use a private
   local registry if necessary, with pull-only access for the gateway.
   Rebuilding requires the [pinned base](../automation/agentworks/image.py),
   locked wheels, reviewed Jira Git revision and checksum-pinned x86_64
   Codex archive. The production builder pushes on a miss. Even reuse requires
   registry inspection and access evidence. Keep it out of
   this preloaded trial.
3. Provide local DNS and trusted TLS for a disposable `worker.test:443`
   listener. Resolve it to a private address reachable by the supervisor.
   [Network policy](https://docs.nvidia.com/openshell/v0.1.12/how-it-works/policies/network-rules)
   blocks outbound loopback. Serve a fresh challenge on `/permitted`. Verify both
   paths (`/permitted` and `/denied`) from a control client, then start a
   fresh request log. Serialize the tested policy with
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
   the Codex CLI version bound to the build and working `flock`.
5. With `sandbox exec --no-tty --no-login-shell`, have
   `/usr/bin/python3.12` GET the challenge, write its SHA-256 to
   `/sandbox/result` and try GET on `/denied`. Download the file separately
   and compare against the listener's challenge. Require exactly one
   permitted request, an explicit policy denial in [supervisor events](https://docs.nvidia.com/openshell/v0.1.12/observability/overview)
   for this sandbox and zero denied requests at the listener. Timeouts, DNS or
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
