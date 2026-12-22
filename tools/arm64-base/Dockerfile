# Linux ARM64 development only. Keep these downloads out of the final image.
FROM scratch AS archives
ADD --checksum=sha256:724282c3b43aec998aa9527380465b45d229e021b58035f5f4f63095eabfe5d5 \
    https://nodejs.org/dist/v24.21.0/node-v24.21.0-linux-arm64.tar.gz /node.tar.gz
ADD --checksum=sha256:ea4e7a581a32ccad6cc7923cb1576ac5859ba4b9a16ab22eb8f8a96e78e2e961 \
    https://github.com/cli/cli/releases/download/v2.100.0/gh_2.100.0_linux_arm64.tar.gz /gh.tar.gz

FROM docker.io/library/python:3.12.16-slim-trixie@sha256:94f81d83e0b4004eac3b36d9895112740bd9d5524a2981fe6fb7b3e4324f7170
ARG TARGETARCH
# Use only signed Debian snapshots. Their historical expiry is expected.
RUN set -eu; \
    test "$TARGETARCH" = arm64; \
    rm /etc/apt/sources.list.d/debian.sources; \
    printf '%s\n' \
      'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261221T000000Z/ trixie main' \
      'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian-security/20261221T000000Z/ trixie-security main' \
      > /etc/apt/sources.list; \
    apt-get update --error-on=any; \
    apt-get install -y --no-install-recommends \
      git=1:2.47.3-0+deb13u1 curl util-linux libstdc++6 passwd; \
    apt-get dist-clean

# OpenShell transfer policy matches the actual Python executable under /usr/bin.
RUN --network=none --mount=type=bind,from=archives,target=/archives \
    set -eu; \
    tar --no-same-owner -xzf /archives/node.tar.gz -C /usr/local --strip-components=1 node-v24.21.0-linux-arm64/bin/node; \
    tar --no-same-owner -xzf /archives/gh.tar.gz -C /usr/local --strip-components=1 gh_2.100.0_linux_arm64/bin/gh; \
    cp /usr/local/bin/python3.12 /usr/bin/python3.12; \
    ln -s python3.12 /usr/bin/python3; \
    groupadd --gid 1000 sandbox; \
    useradd --uid 1000 --gid sandbox --home-dir /sandbox --no-create-home --shell /bin/bash sandbox; \
    install -d -m 0755 -o sandbox -g sandbox /sandbox

USER sandbox
WORKDIR /sandbox
COPY --chmod=0555 check.sh /usr/local/bin/check-agentworks-base
RUN --network=none set -eu; \
    test "$(id -un)" = sandbox; \
    test "$(id -gn)" = sandbox; \
    test "$HOME" = /sandbox; \
    test -x /usr/local/bin/gh; \
    test ! -w /usr/local/bin/gh; \
    test ! -w /usr/local/bin/node; \
    test -x /usr/lib/git-core/git-remote-http; \
    test -x /usr/bin/curl; \
    /usr/bin/python3 -I -c 'import ssl, venv'; \
    flock -n .base-check check-agentworks-base; \
    rm .base-check
