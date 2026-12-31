# Which local OpenShell layout should we test first?

**Test rootless Podman beside the devcontainer first.** Run the gateway as a
dedicated Linux VM user. Give the devcontainer CLI a [private mTLS gateway
endpoint](https://docs.nvidia.com/openshell/v0.1.12/how-it-works/gateways/container-deployment#full-mtls-setup).
Keep the [Podman socket](https://docs.podman.io/en/latest/markdown/podman-system-service.1.html)
outside the devcontainer because it grants the service user's full authority.

| Layout | What the VM must provide |
| --- | --- |
| Gateway on the VM | [Podman 5.x, cgroups v2 and an active user socket](https://docs.nvidia.com/openshell/v0.1.12/about/installation#supported-runtimes), [subordinate UID/GID mappings and the native libpod driver](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-driver-podman/README.md#runtime-posture). Verify the [supervisor can reach the gateway on the host network](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-driver-podman/NETWORKING.md#supervisor-network). |
| Gateway inside the devcontainer | [Docker Engine 28+](https://docs.nvidia.com/openshell/v0.1.12/about/installation#supported-runtimes) with its own [inner daemon](https://code.visualstudio.com/remote/advancedcontainers/use-docker-kubernetes), socket and storage. The standard [Docker-in-Docker feature](https://github.com/devcontainers/features/blob/0eba3ba986dfe43c13cf9adb780f8c9d74055bae/src/docker-in-docker/devcontainer-feature.json#L78) requests privileged mode. Treat the devcontainer as trusted and verify [nested enforcement](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-driver-docker/README.md#runtime-model) before accepting this layout. |

Both [Podman](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-driver-podman/README.md#runtime-posture) and
[Docker](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/crates/openshell-driver-docker/README.md#runtime-model) separate a non-root,
network-disabled workload from a supervisor that mediates egress.
Require Landlock and nested seccomp notification with default runtime
protections. Reject either layout if it needs weaker settings.

## What ships on Linux AMD64 and ARM64?

- Upstream v0.1.12 publishes the [CLI, gateway and both drivers](https://github.com/ai-openshell/openshell/releases/expanded_assets/v0.1.12)
  plus [runtime](https://quay.io/v2/ai-openshell/sandbox/manifests/0.1.12)
  and [supervisor](https://quay.io/v2/ai-openshell/supervisor/manifests/0.1.12) images for both architectures.
- Downstream v0.1.12-rhaiv.3 lists both platforms in its
  [CLI](https://quay.io/v2/opendatahub/odh-openshell-cli/manifests/v0.1.12-rhaiv.3), [gateway](https://quay.io/v2/opendatahub/odh-openshell-gateway/manifests/v0.1.12-rhaiv.3),
  [runtime](https://quay.io/v2/opendatahub/odh-openshell-sandbox/manifests/v0.1.12-rhaiv.3) and [supervisor](https://quay.io/v2/opendatahub/odh-openshell-supervisor/manifests/v0.1.12-rhaiv.3)
  indexes. The [gateway build](https://github.com/opendatahub-io/openshell/blob/v0.1.12-rhaiv.3/deploy/docker/Dockerfile.konflux.gateway#L83-L126)
  packages both driver executables.
- agentworks checks the [downstream CLI and gateway version](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/automation/agentworks/openshell.py#L27-L28)
  and [builds the release worker for AMD64 with x86_64 Codex](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/automation/agentworks/image.py#L209-L237).
  The [ARM64 development trial](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#can-the-local-gateway-run-the-worker)
  ran on private Docker with controlled Codex responses and local GitHub and Jira substitutes.
  Its [Docker inspection](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/tools/local_openshell.py#L113-L132)
  and [upstream supervisor check](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/tools/local_sandbox.py#L15-L19)
  need adapting for the VM. Neither proposed layout has passed the downstream
  release trial on this evidence.

## One provider-free check per layout

1. On a [disposable AMD64 VM](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#L218-L235), isolate engine storage,
   gateway state and CLI home. Block external egress. Preload verified
   downstream components and the approved worker by digest. Check the CLI
   checksum and [gateway version](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/automation/agentworks/openshell.py#L205-L209).
2. [Control-test both HTTPS paths](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#L236-L252) on a private,
   non-loopback listener at `worker.test:443`. Clear its log. Create one
   marked worker with [the trial policy](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/tests/infra/openshell_offline.py#L14-L26)
   and `--no-auto-providers`. Verify zero providers, effective policy, UID,
   image and tool inventory. Reject mounts exposing the developer’s home, other checkouts or engine sockets.
3. [Have Python 3.12 fetch a fresh challenge](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#L253-L259)
   from `/permitted`, save its SHA-256 in `/sandbox/result` and try `/denied`.
   Download and verify the result independently. Require exactly one allowed
   request, zero denied-path hits and an explicit supervisor denial for this
   sandbox. DNS failures, TLS errors and timeouts are inconclusive.
4. [Repeat with interrupted creation](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#L260-L264). Reconcile owned
   IDs against the gateway and engine, verify cleanup and preserve a sibling
   marker. [Cross-workspace denial and trusted transfer](https://github.com/mshort55/agentworks/blob/2b41c6018ed0c7cd824aaca8a38208e84c24e9b3/docs/local-openshell.md#additional-delivery-checks)
   need separate trials.
