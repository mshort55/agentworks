#!/bin/sh
set -eu

require() {
    expected=$1
    shift
    actual=$("$@")
    if [ "$1" = gh ]; then
        # gh appends a build date and release URL.
        actual=${actual%% (*}
    fi
    if [ "$actual" != "$expected" ]; then
        printf 'Expected %s, found %s\n' "$expected" "$actual" >&2
        exit 1
    fi
}

require arm64 dpkg --print-architecture
require "git version 2.47.3" git --version
require "gh version 2.100.0" gh --version
require "Python 3.12.16" python3 --version
require "v24.21.0" node --version
