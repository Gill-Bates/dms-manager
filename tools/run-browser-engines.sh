#!/usr/bin/env bash
#
# tools/run-browser-engines.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Runs the Playwright suite once per browser engine, several engines at the same time, every run
# through tools/run-limited.sh. The wrapper's slot count caps the concurrency.

readonly DEPENDENCIES=(node npx)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "${SCRIPT_DIR}")"
readonly SCRIPT_DIR REPO_ROOT

ENGINES="chromium,firefox,webkit"
JOBS=""
BASE_PORT=33170
OUT_DIR=""
DRY_RUN=0
PLAYWRIGHT_ARGS=()

usage() {
    cat <<EOF
Usage: $(basename "$0") [options] [-- playwright args]

Runs 'npx playwright test' once per engine through tools/run-limited.sh, several engines at once.

Options:
  --engines LIST     Comma-separated engines (default: ${ENGINES})
  --jobs N           Engines running at once (default and maximum: wrapper slots)
  --base-port PORT   First E2E port; engine i uses PORT + 100 * i (default: ${BASE_PORT})
  --out DIR          Output directory (default: a new directory below /tmp)
  --dry-run          Print the planned commands and exit
  -h, --help         Show this help
EOF
}

log() { printf '%s\n' "$*" >&2; }

exit_on_missing_tools() {
    local tool
    for tool in "${DEPENDENCIES[@]}"; do
        if ! command -v "${tool}" >/dev/null 2>&1; then
            log "Error: required tool not found: ${tool}"
            exit 1
        fi
    done
}

wrapper_slots() {
    local slots
    slots="$(node "${REPO_ROOT}/tools/test-budget.mjs" --json | sed -n 's/.*"slots":\([0-9]*\).*/\1/p')"
    printf '%s\n' "${slots:-1}"
}

engine_command() {
    local engine="$1" port="$2"
    printf 'DMS_MANAGER_E2E_PORT=%s DMS_MANAGER_BROWSERS=%s tools/run-limited.sh npx playwright test --reporter=line --output %s/%s' \
        "${port}" "${engine}" "${OUT_DIR}" "${engine}"
    if ((${#PLAYWRIGHT_ARGS[@]} > 0)); then
        printf ' %q' "${PLAYWRIGHT_ARGS[@]}"
    fi
    printf '\n'
}

run_engine() {
    local engine="$1" port="$2"
    (
        cd "${REPO_ROOT}" || exit 1
        DMS_MANAGER_E2E_PORT="${port}" DMS_MANAGER_BROWSERS="${engine}" \
            tools/run-limited.sh npx playwright test --reporter=line \
            --output "${OUT_DIR}/${engine}" "${PLAYWRIGHT_ARGS[@]}" \
            >"${OUT_DIR}/${engine}.log" 2>&1
    )
}

stop_children() {
    local pid
    for pid in "${CHILD_PIDS[@]}"; do
        kill -TERM "${pid}" 2>/dev/null
    done
    wait
    exit 130
}

main() {
    local slots engine port index=0 failed=0 pid seen=""
    local -a engines names
    CHILD_PIDS=()

    while (($# > 0)); do
        case "$1" in
            --engines)
                (($# >= 2)) || { log "Error: missing value for --engines"; exit 2; }
                ENGINES="$2"; shift 2 ;;
            --jobs) JOBS="${2:?missing value for --jobs}"; shift 2 ;;
            --base-port) BASE_PORT="${2:?missing value for --base-port}"; shift 2 ;;
            --out) OUT_DIR="${2:?missing value for --out}"; shift 2 ;;
            --dry-run) DRY_RUN=1; shift ;;
            -h | --help) usage; exit 0 ;;
            --) shift; PLAYWRIGHT_ARGS=("$@"); break ;;
            *) log "Error: unknown option: $1"; usage >&2; exit 2 ;;
        esac
    done

    exit_on_missing_tools
    slots="$(wrapper_slots)"
    JOBS="${JOBS:-${slots}}"
    if ! [[ "${JOBS}" =~ ^[1-9][0-9]*$ && "${BASE_PORT}" =~ ^[0-9]+$ ]]; then
        log "Error: --jobs and --base-port must be positive integers"
        exit 2
    fi
    if ((JOBS > slots)); then
        log "Note: --jobs ${JOBS} lowered to the wrapper's ${slots} slot(s)"
        JOBS="${slots}"
    fi
    IFS=',' read -r -a engines <<<"${ENGINES}"
    if ((${#engines[@]} == 0)); then
        log "Error: --engines must name at least one engine"
        exit 2
    fi
    for engine in "${engines[@]}"; do
        case "${engine}" in
            chromium | firefox | webkit) ;;
            *) log "Error: unknown engine: ${engine}"; exit 2 ;;
        esac
        if [[ " ${seen} " == *" ${engine} "* ]]; then
            log "Error: duplicate engine: ${engine}"
            exit 2
        fi
        seen+="${engine} "
    done
    # Each engine owns a block of 100 ports; the last block must still end at or below 65535.
    if ((BASE_PORT < 1 || BASE_PORT + 100 * (${#engines[@]} - 1) + 99 > 65535)); then
        log "Error: --base-port ${BASE_PORT} leaves the port range 1-65535 for ${#engines[@]} engine(s)"
        exit 2
    fi
    if ((DRY_RUN)); then
        OUT_DIR="${OUT_DIR:-/tmp/browser-engines.dry-run}"
        printf 'jobs=%s slots=%s\n' "${JOBS}" "${slots}"
        for engine in "${engines[@]}"; do
            engine_command "${engine}" "$((BASE_PORT + 100 * index))"
            index=$((index + 1))
        done
        exit 0
    fi

    OUT_DIR="${OUT_DIR:-$(mktemp -d /tmp/browser-engines.XXXXXX)}"
    mkdir -p "${OUT_DIR}" || exit 1

    trap stop_children INT TERM
    names=()
    for engine in "${engines[@]}"; do
        while [[ "$(jobs -rp | wc -l)" -ge "${JOBS}" ]]; do
            wait -n 2>/dev/null
        done
        port=$((BASE_PORT + 100 * index))
        index=$((index + 1))
        run_engine "${engine}" "${port}" &
        CHILD_PIDS+=("$!")
        names+=("${engine}")
        log "started ${engine} on port ${port}, log ${OUT_DIR}/${engine}.log"
    done

    index=0
    for pid in "${CHILD_PIDS[@]}"; do
        if wait "${pid}"; then
            log "${names[index]}: passed"
        else
            log "${names[index]}: FAILED (see ${OUT_DIR}/${names[index]}.log)"
            failed=1
        fi
        index=$((index + 1))
    done
    exit "${failed}"
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
