#!/bin/bash
set -eu
export LC_ALL=C
parent=$(/usr/bin/readlink /proc/self/ns/net)

probe() {
    local mode
    for mode in -nr -Urn; do
        unshare "$mode" /usr/bin/python3 -IS - "$parent" <<'PY' || return 1
import os, socket, sys
if os.getuid() != 0 or os.readlink("/proc/self/ns/net") == sys.argv[1]:
    sys.exit("Expected a mapped user in a new network namespace")
if socket.if_nameindex() != [(1, "lo")]:
    sys.exit("Expected isolated loopback")
PY
    done
}

if diagnostic=$(probe 2>&1); then
    exit 0
fi
echo "$diagnostic" >&2

# Only the disposable nightly VM may grant user namespaces to system unshare.
if [[ ${RUNNER_ENVIRONMENT:-} == github-hosted &&
      ${GITHUB_EVENT_NAME:-} == schedule &&
      ${GITHUB_REF:-} == refs/heads/main &&
      $diagnostic == *'/proc/self/uid_map: Operation not permitted'* &&
      $(sysctl -n kernel.apparmor_restrict_unprivileged_userns) == 1 ]]; then
    echo "Requesting user namespaces for /usr/bin/unshare on this runner" >&2
    sudo -n /usr/sbin/apparmor_parser --add --skip-cache <<'PROFILE' && probe && exit 0
abi <abi/4.0>,
/usr/bin/unshare flags=(unconfined) {
    userns,
}
PROFILE
fi
echo "::error::Nightly verification requires user and network namespaces (-nr and -Urn)." >&2
exit 1
