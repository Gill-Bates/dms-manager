#!/usr/bin/env bash
#
# tools/integration-gate/run-queue.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Purpose: Run the queue-monitoring proof against one pinned DMS version; the JSON report goes to stdout.

DEPENDENCIES=(docker uv)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

function usage() {
    cat <<'USAGE'
Usage: tools/run-limited.sh tools/integration-gate/run-queue.sh <dms-version> > queue-report.json

Starts the unchanged official DMS image with temporary volumes on an internal network, creates a
real queue backlog, reads it through the showq reader (group 106, read-only public/ mount, no
network) and checks counts, restart and recreate, missing access and the reader's rights.
It removes its containers, networks and volumes again, also on SIGINT and SIGTERM.

Supported DMS versions: those pinned in tools/integration-gate/run.sh (17.0.0)
Exit codes: 0 all checks passed; 1 a check failed; 2 usage or setup error.
Local only: never part of GitHub Actions.
Dependencies: docker with the compose plugin, uv
USAGE
    exit 2
}

function main() {
    (( $# == 1 )) || usage
    [[ "$1" == "-h" || "$1" == "--help" ]] && usage
    local version="$1" digest cmd
    for cmd in "${DEPENDENCIES[@]}"; do
        command -v "$cmd" &>/dev/null || { printf "Error: Required tool '%s' is not installed or not in PATH\n" "$cmd" >&2; exit 2; }
    done
    if [[ -z "${DMS_MANAGER_RUN_LIMITED:-}" ]]; then
        printf 'Error: start through tools/run-limited.sh\n' >&2
        exit 2
    fi
    # The reviewed digest table lives in run.sh; sourcing it does not start the gate.
    # shellcheck source=tools/integration-gate/run.sh
    source "$SCRIPT_DIR/run.sh"
    digest="$(resolve_digest "$version")" || exit 2
    export DMS_VERSION="$version" DMS_DIGEST="$digest"
    cd "$SCRIPT_DIR/../.." && exec uv run --no-sync python "$SCRIPT_DIR/queue/orchestrate.py"
}

main "$@"
