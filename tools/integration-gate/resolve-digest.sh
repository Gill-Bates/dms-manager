#!/usr/bin/env bash
#
# tools/integration-gate/resolve-digest.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Purpose: Sourced by the gate scripts; resolves the reviewed image digest of a DMS version from the release metadata.
function resolve_digest() {
    local release version digest
    release="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)/app/adapters/dms_release.json"
    if [[ -r "$release" ]]; then
        version="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$release")"
        digest="$(sed -n 's/.*"digest": *"\(sha256:[0-9a-f]\{64\}\)".*/\1/p' "$release")"
    fi
    if [[ -z "${digest:-}" || "${version:-}" != "$1" ]]; then
        printf "Error: no pinned digest for DMS version '%s'\n" "$1" >&2
        return 1
    fi
    printf '%s\n' "$digest"
}
