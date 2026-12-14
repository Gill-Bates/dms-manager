#!/usr/bin/env bash
#
# tools/integration-gate/compose-smoke.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
# Description: Smoke test of the shipped docker/docker-compose.yml: starts the unified image through it and checks the container before the wizard ran.
# The image is built by the caller; only its tag replaces the registry name, through an override file. Needs Docker; start it on a disposable host.
DEPENDENCIES=(docker curl jq mktemp)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
COMPOSE_SOURCE="${REPO_ROOT}/docker/docker-compose.yml"
EXPECTED_CAPS="CHOWN DAC_OVERRIDE FOWNER KILL SETGID SETPCAP SETUID"
HEALTH_ATTEMPTS=60
HEALTH_INTERVAL=5
MANAGER_PORT=8000
IMAGE=""
WORK_DIR=""
PROJECT="dms-manager-smoke-$$"
FAILED=0
function usage() {
    cat <<EOM
Starts the shipped docker/docker-compose.yml with the given image and checks health, capabilities and published ports.
usage: ${0##*/} --image <tag>
options:
    --image <tag>  Local image tag built from docker/Dockerfile (required)
    -h|--help      Show this help message
dependencies: ${DEPENDENCIES[*]}
EOM
    exit 1
}
function log() { printf '%s compose-smoke.sh: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
function die() { log "ERROR: $*"; exit 1; }
function exit_on_missing_tools() {
    local tool
    for tool in "$@"; do
        command -v "${tool}" >/dev/null 2>&1 || die "missing required tool '${tool}'"
    done
}
function check() {
    local id="$1" ok="$2" detail="$3"
    if [[ "${ok}" == true ]]; then
        log "passed: ${id}: ${detail}"
    else
        log "FAILED: ${id}: ${detail}"
        FAILED=$((FAILED + 1))
    fi
}
function compose() {
    docker compose -p "${PROJECT}" --project-directory "${WORK_DIR}" -f "${WORK_DIR}/docker-compose.yml" -f "${WORK_DIR}/override.yml" "$@"
}
function cleanup() {
    [[ -n "${WORK_DIR}" && -d "${WORK_DIR}" ]] || return 0
    compose down --volumes --timeout 30 >/dev/null 2>&1
    # The bootstrap creates root-owned data below the work directory; remove it with the image itself.
    docker run --rm --entrypoint rm -v "${WORK_DIR}:/work" "${IMAGE}" -rf /work/mailserver /work/manager >/dev/null 2>&1
    rm -rf "${WORK_DIR}"
}
function prepare() {
    WORK_DIR="$(mktemp -d)"
    cp "${COMPOSE_SOURCE}" "${WORK_DIR}/docker-compose.yml"
    printf 'services:\n  dms-manager:\n    image: %s\n' "${IMAGE}" >"${WORK_DIR}/override.yml"
}
function wait_healthy() {
    local id="$1" attempt status=""
    for ((attempt = 1; attempt <= HEALTH_ATTEMPTS; attempt++)); do
        status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "${id}" 2>/dev/null)"
        [[ "${status}" == healthy ]] && break
        sleep "${HEALTH_INTERVAL}"
    done
    echo "${status}"
}
function container_id() { compose ps -q dms-manager; }
function check_host_config() {
    local id="$1" caps drop opts privileged binding
    caps="$(docker inspect --format '{{json .HostConfig.CapAdd}}' "${id}" | jq -r 'map(sub("^CAP_"; "")) | sort | join(" ")')"
    drop="$(docker inspect --format '{{json .HostConfig.CapDrop}}' "${id}" | jq -r 'map(sub("^CAP_"; "")) | join(" ")')"
    opts="$(docker inspect --format '{{json .HostConfig.SecurityOpt}}' "${id}")"
    privileged="$(docker inspect --format '{{.HostConfig.Privileged}}' "${id}")"
    binding="$(docker inspect --format "{{json (index .HostConfig.PortBindings \"${MANAGER_PORT}/tcp\")}}" "${id}" | jq -r '[.[].HostIp] | join(" ")')"
    check capabilities "$([[ "${drop}" == ALL && "${caps}" == "${EXPECTED_CAPS}" ]] && echo true || echo false)" "drop '${drop}', add '${caps}'"
    check no-privileged "$([[ "${privileged}" == false && "${opts}" != *seccomp=unconfined* ]] && echo true || echo false)" "privileged ${privileged}, security_opt ${opts}"
    check manager-port-loopback "$([[ "${binding}" == 127.0.0.1 ]] && echo true || echo false)" "host address '${binding}'"
}
function check_runtime() {
    local id="$1" status
    status="$(wait_healthy "${id}")"
    check healthy "$([[ "${status}" == healthy ]] && echo true || echo false)" "health status ${status}"
    check health-endpoint "$(curl -fsS --max-time 10 "http://127.0.0.1:${MANAGER_PORT}/health" >/dev/null 2>&1 && echo true || echo false)" "GET /health on the published manager port"
}
function main() {
    while (($# > 0)); do
        case $1 in
        --image) shift; IMAGE="${1:-}" ;;
        -h | --help) usage ;;
        *) echo "Error: unknown option '$1'" >&2; usage ;;
        esac
        shift
    done
    [[ -n "${IMAGE}" ]] || usage
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    docker image inspect "${IMAGE}" >/dev/null 2>&1 || die "image '${IMAGE}' not found locally"
    prepare
    trap cleanup EXIT
    compose config --quiet || die "the shipped compose file does not validate"
    compose up -d >/dev/null || die "docker compose up failed"
    local id
    id="$(container_id)"
    [[ -n "${id}" ]] || die "no container after compose up"
    check_host_config "${id}"
    check_runtime "${id}"
    ((FAILED == 0)) || { compose logs --tail 60 >&2; die "${FAILED} check(s) failed"; }
    log "all compose smoke checks passed"
}
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
