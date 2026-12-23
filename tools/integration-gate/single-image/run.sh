#!/usr/bin/env bash
#
# tools/integration-gate/single-image/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Description: Gate script of the unified image; builds docker/Dockerfile from HEAD and checks the image against the real DMS image.
# Start it only through tools/run-limited.sh, never next to a browser run or another Docker-backed run.
DEPENDENCIES=(docker git jq curl tar sha256sum pgrep uv stat awk)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"
GATE_AREA="tools/integration-gate/single-image"
EVIDENCE_DIR="${REPO_ROOT}/.agents/tasks/single-image"
COMPOSE_FILE="${REPO_ROOT}/${GATE_AREA}/compose.yml"
# The image is built from git archive of this revision (default HEAD), not from the working tree.
MANAGER_REVISION="${IMAGE_GATE_MANAGER_REVISION:-HEAD}"
IMAGE_PATHS=(app pyproject.toml uv.lock .dockerignore .agents/contracts docker/Dockerfile docker/image)
ALLOWED_PATHS='^tools/integration-gate/single-image/'
POLL_ATTEMPTS=120
ABORT_SHOW_WAIT_SECONDS=10
EXPECTED_ZERO_CAPS=0000000000000000
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
WORK_DIR="/tmp/single-image/${RUN_ID}"
IMAGE_TAG=""
KEEP_IMAGE=false
GROUPS_TO_RUN="START,LIFECYCLE"
CAP_ADD_SET=""
CAP_MODE="docker-default"
COMPOSE_ARGS=(-f "${COMPOSE_FILE}")
CAP_DOCKER_ARGS=()
NO_NEW_PRIVILEGES=false
S_BOX_ADDRESS="" S_BOX_PW=""
SPAM_LOOPBACK=""
PROJECTS=()
CHECKS_FILE=""
STARTED_AT=""
function usage() {
    cat <<EOM
Builds the unified image from docker/Dockerfile at HEAD and runs the gate groups against it. Evidence goes to ${EVIDENCE_DIR}/.
usage: tools/run-limited.sh ${GATE_AREA}/run.sh [options]
options:
    --group <list>    Comma-separated gate groups: START, LIFECYCLE, HANDLERS, CLAMAV, SECURITY (default START,LIFECYCLE; other groups are reported as not executed)
    --cap-add <list>  Comma-separated capabilities (CAP_ prefix optional; "none" for an empty list). Every container of the run starts with cap_drop ALL plus exactly this list. Without it the Docker default set applies
    --no-new-privileges  Every container of the run starts with security_opt no-new-privileges:true
    --keep-image      Keep the built image after the run
    -h|--help         Show this help message
environment:
    IMAGE_GATE_CAP_ADD         Same as --cap-add; the option wins
    IMAGE_GATE_BUILD_NO_CACHE  Set to any value for a cold build (build time measurement)
    WHEELS_DIR        Directory with the checked gillbates-* wheels of this run (docker/Dockerfile.wheels, tools/private_wheels.py verify)
dependencies: ${DEPENDENCIES[*]}
EOM
    exit 1
}
function log() { printf '%s run.sh: %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }
function die() { log "ERROR: $*"; exit 1; }
function exit_on_missing_tools() {
    local tool
    for tool in "$@"; do
        command -v "${tool}" >/dev/null 2>&1 || die "missing required tool '${tool}'"
    done
}
# One JSON line per check: id, status (passed|failed|not_executed), detail.
function record() {
    local id="$1" status="$2" detail="${3:-}"
    jq -nc --arg id "${id}" --arg status "${status}" --arg detail "${detail}" \
        '{id: $id, variant: null, status: $status, detail: $detail}' >>"${CHECKS_FILE}"
    log "${status}: ${id}${detail:+ (${detail:0:160})}"
    [[ "${status}" != failed ]] || save_failure_logs "${id}"
}
# Full container logs of this run next to the evidence, so a failed start keeps its cause.
function save_failure_logs() {
    local id="$1" name dir="${EVIDENCE_DIR}/logs-${RUN_ID}"
    mkdir -p "${dir}"
    while IFS= read -r name; do
        docker logs "${name}" >"${dir}/${id}--${name}.log" 2>&1
    done < <(docker ps -a --filter "label=org.dms-image.run=${RUN_ID}" --format '{{.Names}}')
}
function expect() {
    local id="$1" detail="$2"
    shift 2
    if "$@"; then record "${id}" passed "${detail}"; else record "${id}" failed "${detail}"; fi
}
function compose() {
    local project="$1" data="$2"
    shift 2
    IMAGE_GATE_IMAGE="${IMAGE_TAG}" IMAGE_GATE_DATA="${data}" IMAGE_GATE_RUN_ID="${RUN_ID}" \
        docker compose -p "${project}" "${COMPOSE_ARGS[@]}" "$@"
}
# Normalizes the list, writes the compose override and the docker run arguments, so every stack and reference container gets one capability set.
function setup_capabilities() {
    local raw="${CAP_ADD_SET}" cap override="${WORK_DIR}/cap-override.yml"
    local -a caps=()
    [[ -n "${raw}" || "${NO_NEW_PRIVILEGES}" == true ]] || return 0
    if [[ -n "${raw}" && "${raw}" != none ]]; then
        while IFS= read -r cap; do
            cap="${cap^^}"
            cap="${cap#CAP_}"
            [[ "${cap}" =~ ^[A-Z_]+$ ]] || die "invalid capability name '${cap}'"
            caps+=("${cap}")
        done < <(tr ',' '\n' <<<"${raw}" | sed '/^$/d')
    fi
    CAP_ADD_SET=$(IFS=,; echo "${caps[*]}")
    {
        echo "services:"
        echo "  image:"
        if [[ -n "${raw}" ]]; then
            CAP_MODE="cap_drop ALL + cap_add [${CAP_ADD_SET}]"
            CAP_DOCKER_ARGS=(--cap-drop ALL)
            echo "    cap_drop: [ALL]"
        fi
        if (( ${#caps[@]} > 0 )); then
            echo "    cap_add:"
            for cap in "${caps[@]}"; do echo "      - ${cap}"; CAP_DOCKER_ARGS+=(--cap-add "${cap}"); done
        fi
        if [[ "${NO_NEW_PRIVILEGES}" == true ]]; then
            CAP_MODE+=" + no-new-privileges"
            CAP_DOCKER_ARGS+=(--security-opt no-new-privileges:true)
            echo "    security_opt: [\"no-new-privileges:true\"]"
        fi
    } >"${override}"
    COMPOSE_ARGS+=(-f "${override}")
    log "capability set: ${CAP_MODE}"
}
function cleanup() {
    local project
    for project in "${PROJECTS[@]}"; do
        IMAGE_GATE_IMAGE="${IMAGE_TAG:-unused}" IMAGE_GATE_DATA="${WORK_DIR}/${project}" IMAGE_GATE_RUN_ID="${RUN_ID}" \
            docker compose -p "${project}" "${COMPOSE_ARGS[@]}" down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1
    done
    local leftovers
    leftovers=$(docker ps -aq --filter "label=org.dms-image.run=${RUN_ID}")
    if [[ -n "${leftovers}" ]]; then
        # shellcheck disable=SC2086 # container ids, one word each
        docker rm -f ${leftovers} >/dev/null 2>&1
    fi
    remove_container_data
    if [[ "${KEEP_IMAGE}" == false && -n "${IMAGE_TAG}" ]]; then
        docker image rm "${IMAGE_TAG}" >/dev/null 2>&1
    fi
    rm -rf "${WORK_DIR}"
}
# The containers create root-owned files below the data directories; a non-root runner can remove them only as root.
function remove_container_data() {
    [[ -n "${IMAGE_TAG}" && -d "${WORK_DIR}" ]] || return 0
    docker run --rm --user 0 --entrypoint find -v "${WORK_DIR}:/work" "${IMAGE_TAG}" /work -mindepth 1 -maxdepth 1 -type d \
        '(' -name 'sis-*' -o -name 'ref-*' ')' -exec rm -rf '{}' + >/dev/null 2>&1 || log "WARNING: container data below ${WORK_DIR} could not be removed as root"
}
# Copies directories of a data directory as root, keeping owner and mode: copy_as_root <from-data> <to-dir> <name>...
function copy_as_root() {
    local from="$1" to="$2" name
    shift 2
    local -a sources=()
    for name in "$@"; do sources+=("/from/${name}"); done
    docker run --rm --user 0 --entrypoint cp -v "${from}:/from:ro" -v "${to}:/to" "${IMAGE_TAG}" -a "${sources[@]}" /to/
}
# GitHub Actions does not use the wrapper (AGENTS.md); the runner is disposable and a job runs alone.
function require_limited_run() {
    [[ -n "${DMS_MANAGER_RUN_LIMITED:-}" || "${GITHUB_ACTIONS:-}" == true ]] || die "start this script through tools/run-limited.sh"
}
function preflight() {
    require_limited_run
    local others
    others=$(docker ps --format '{{.Names}}' | grep -v '^buildx_buildkit' || true)
    [[ -z "${others}" ]] || die "another container is running (${others//$'\n'/, }); Docker-backed runs never overlap"
    if pgrep -f '(^|/)(chrome|chromium|firefox|headless_shell|WebKitWebProcess|playwright)' >/dev/null; then
        die "a browser or Playwright process is running; the gate network would break it"
    fi
    MANAGER_REVISION=$(git -C "${REPO_ROOT}" rev-parse --verify "${MANAGER_REVISION}^{commit}") || die "revision ${MANAGER_REVISION} is unknown"
    # Another session may edit app/ meanwhile; the image comes from git archive, so it cannot leak in.
    OUTSIDE_CHANGES=$(git -C "${REPO_ROOT}" status --porcelain --untracked-files=all | cut -c4- | grep -Ev "${ALLOWED_PATHS}" || true)
    [[ -z "${OUTSIDE_CHANGES}" ]] || log "WARNING: changes outside the gate area, recorded in the evidence: ${OUTSIDE_CHANGES//$'\n'/, }"
}
# Content hash of the archived image sources of the revision; the same commit gives the same hash.
function image_area_hash() {
    (set -o pipefail; git -C "${REPO_ROOT}" archive "${MANAGER_REVISION}" "${IMAGE_PATHS[@]}" | sha256sum | cut -d' ' -f1)
}
function wheels_dir() {
    [[ -n "${WHEELS_DIR:-}" && -d "${WHEELS_DIR}" ]] || die "set WHEELS_DIR to the directory with the gillbates-* wheels (see docs/development)"
    python3 "${REPO_ROOT}/tools/private_wheels.py" --lock "${REPO_ROOT}/uv.lock" verify "${WHEELS_DIR}" >/dev/null || die "WHEELS_DIR does not hold exactly the wheels uv.lock locks"
}
function build_image() {
    local context="${WORK_DIR}/context" dms_image digest area_hash started finished
    mkdir -p "${context}"
    (set -o pipefail; git -C "${REPO_ROOT}" archive "${MANAGER_REVISION}" "${IMAGE_PATHS[@]}" | tar -x -C "${context}") || die "git archive of ${MANAGER_REVISION} failed"
    digest=$(jq -r .digest "${context}/app/adapters/dms_release.json")
    dms_image="$(jq -r .image "${context}/app/adapters/dms_release.json")@${digest}"
    DMS_DIGEST="${digest}"
    DMS_IMAGE_REF="${dms_image}"
    area_hash=$(image_area_hash) && [[ "${area_hash}" =~ ^[0-9a-f]{64}$ ]] || die "image area hash of ${MANAGER_REVISION} could not be computed"
    IMAGE_GATE_HASH="${area_hash}"
    IMAGE_TAG="single-image:${area_hash:0:12}-${RUN_ID,,}"
    wheels_dir
    started=$(date +%s)
    DOCKER_BUILDKIT=1 docker build --quiet ${IMAGE_GATE_BUILD_NO_CACHE:+--no-cache} --file "${context}/docker/Dockerfile" --tag "${IMAGE_TAG}" \
        --build-context "wheels=${WHEELS_DIR}" --build-arg "DMS_IMAGE=${dms_image}" \
        --build-arg "GIT_SHA=${MANAGER_REVISION}" \
        "${context}" >"${WORK_DIR}/build.log" 2>&1 || { tail -n 40 "${WORK_DIR}/build.log" >&2; die "image build failed"; }
    finished=$(date +%s)
    BUILD_SECONDS=$((finished - started))
    IMAGE_ID=$(docker image inspect "${IMAGE_TAG}" --format '{{.Id}}')
    IMAGE_BYTES=$(docker image inspect "${IMAGE_TAG}" --format '{{.Size}}')
    record BUILD.image-built passed "id ${IMAGE_ID}; ${IMAGE_BYTES} bytes; ${BUILD_SECONDS} s; dms ${digest}"
    image_runtime_checks "${dms_image}"
    record BUILD.private-wheels-from-run passed "gillbates wheels came from ${WHEELS_DIR}; the build had no private-repository token"
}
function image_runtime_checks() {
    local dms_image="$1" base own system manager
    # BuildKit keeps the base image in its build cache only; inspect needs it in the local image store.
    docker pull --quiet "${dms_image}" >/dev/null 2>&1 || die "cannot pull the pinned DMS image ${dms_image}"
    base=$(docker image inspect "${dms_image}" --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}}')
    own=$(docker image inspect "${IMAGE_TAG}" --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}}')
    expect BUILD.entrypoint-cmd-inherited "${own}" test "${base}" = "${own}"
    system=$(docker run --rm --entrypoint python3 "${IMAGE_TAG}" --version 2>&1)
    manager=$(docker run --rm --entrypoint /opt/dms-manager/venv/bin/python "${IMAGE_TAG}" --version 2>&1)
    expect BUILD.runtime-separate "system ${system}; manager ${manager}" \
        test "${system}" = "Python 3.13.5" -a "${manager%.*}" = "Python 3.14"
}
function poll() {
    local attempt
    for ((attempt = 0; attempt < POLL_ATTEMPTS; attempt++)); do
        "$@" && return 0
        sleep 1
    done
    return 1
}
function host_port() {
    compose "$1" "$2" port image "$3" | cut -d: -f2
}
function manager_healthy() {
    curl -fsS --max-time 3 "http://127.0.0.1:$1/health" >/dev/null 2>&1
}
function container_of() {
    compose "$1" "$2" ps -q image
}
function program_state() {
    docker exec "$1" supervisorctl status "$2" 2>/dev/null | awk '{print $2}'
}
function bootstrap_finished() {
    [[ "$(program_state "$1" image-init)" == EXITED ]]
}
function make_data_dir() {
    mkdir -p "$1"/{config,managed,certs,secrets,data,backups,logs,state,mail}
}
# Listings and probes of container-created files run as root inside the container, never through the host bind mount.
function secrets_listing() {
    root_exec "$1" bash -c 'cd /srv/manager-secrets && find . -type f -print0 | sort -z | xargs -0 -r stat -c "%n %a %u:%g" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum'
}
function managed_listing() {
    root_exec "$1" bash -c 'cd /tmp/docker-mailserver/managed && find . -type f -print0 | sort -z | xargs -0 -r sha256sum'
}
function setup_marker_state() {
    root_exec "${S_CONTAINER}" test -f /var/lib/dms-manager/setup-complete >/dev/null 2>&1 && echo present || echo missing
}
function fetch_credentials() {
    local container="$1" target="$2"
    (umask 077; root_exec "${container}" cat /var/lib/dms-manager/.bootstrap-admin-credentials >"${target}") || { rm -f "${target}"; return 1; }
}
function start_project() {
    local project="$1" data="$2"
    PROJECTS+=("${project}")
    compose "${project}" "${data}" up -d >"${WORK_DIR}/${project}-up.log" 2>&1 || { cat "${WORK_DIR}/${project}-up.log" >&2; return 1; }
}
function check_published_ports() {
    local project="$1" data="$2" port bound=true
    for port in 8000 25 465 587 993; do
        compose "${project}" "${data}" port image "${port}" | grep -q '^127\.0\.0\.1:[0-9]\+$' || bound=false
    done
    [[ "${bound}" == true ]]
}
function proc_privileges() {
    local container="$1" pid status
    PRIVILEGES_JSON=""
    pid=$(docker exec "${container}" supervisorctl pid dms-manager)
    status=$(docker exec "${container}" cat "/proc/${pid}/status") || return 1
    PRIVILEGES_JSON=$(printf '%s\n' "${status}" | awk -v pid="${pid}" '
        /^Uid:/ {uid=$2 ":" $3 ":" $4 ":" $5}
        /^Gid:/ {gid=$2 ":" $3 ":" $4 ":" $5}
        /^Groups:/ {groups=$0; sub(/^Groups:[ \t]*/, "", groups)}
        /^NoNewPrivs:/ {nnp=$2}
        /^CapInh:/ {inh=$2} /^CapPrm:/ {prm=$2} /^CapEff:/ {eff=$2} /^CapBnd:/ {bnd=$2} /^CapAmb:/ {amb=$2}
        END {printf "{\"uid\":\"%s\",\"gid\":\"%s\",\"groups\":\"%s\",\"no_new_privs\":\"%s\",\"cap_inh\":\"%s\",\"cap_prm\":\"%s\",\"cap_eff\":\"%s\",\"cap_bnd\":\"%s\",\"cap_amb\":\"%s\",\"source\":\"/proc/%s/status\"}\n", uid, gid, groups, nnp, inh, prm, eff, bnd, amb, pid}')
    jq -e --arg zero "${EXPECTED_ZERO_CAPS}" '
        .uid == "10001:10001:10001:10001" and .no_new_privs == "1"
        and .cap_inh == $zero and .cap_prm == $zero and .cap_eff == $zero and .cap_bnd == $zero and .cap_amb == $zero' \
        <<<"${PRIVILEGES_JSON}" >/dev/null
}
# Same setpriv call as manager-launch, so the probe sees what the manager process sees.
function as_manager() {
    docker exec "$1" setpriv --reuid=10001 --regid=10001 --init-groups --inh-caps=-all --ambient-caps=-all \
        --bounding-set=-all --no-new-privs -- "${@:2}"
}
function control_socket_denied() {
    local container="$1" output
    output=$(as_manager "${container}" python3 -c "
import socket, sys
s = socket.socket(socket.AF_UNIX)
try:
    s.connect('/dev/shm/supervisor.sock')
except PermissionError:
    print('DENIED')
    sys.exit(0)
print('CONNECTED')
sys.exit(1)" 2>&1) || return 1
    [[ "${output}" == DENIED ]] && ! as_manager "${container}" supervisorctl status >/dev/null 2>&1
}
function directory_layout_ok() {
    local container="$1" managed_start staging run_dir tls_dir
    managed_start=$(docker exec "${container}" stat -c '%u:%g %a' /tmp/docker-mailserver/managed/start)
    staging=$(docker exec "${container}" stat -c '%u:%g %a' /var/lib/dms-manager/executor-staging/start)
    run_dir=$(docker exec "${container}" stat -c '%u:%g %a' /run/dms-executor)
    tls_dir=$(docker exec "${container}" stat -c '%u:%g %a' /etc/dms-certs)
    LAYOUT_DETAIL="managed/start ${managed_start}; staging ${staging}; /run/dms-executor ${run_dir}; tls ${tls_dir}"
    [[ "${managed_start}" == "0:0 755" && "${staging}" == "10001:10001 700" && "${run_dir}" == "0:10001 750" ]] || return 1
    # Root-owned and not writable by group or others: the manager cannot plant a file the executor would trust.
    [[ "${tls_dir%% *}" == "0:0" ]] && (((8#${tls_dir##* } & 8#022) == 0))
}
function tls_key_is_root_owned() {
    local container="$1" key chain
    key=$(docker exec "${container}" stat -c '%u:%g %a' /etc/dms-certs/privkey.pem) || return 1
    chain=$(docker exec "${container}" stat -c '%u:%g %a' /etc/dms-certs/fullchain.pem) || return 1
    TLS_DETAIL="privkey.pem ${key}; fullchain.pem ${chain}"
    [[ "${key}" == "0:0 400" && "${chain%% *}" == "0:0" ]]
}
function managed_rights_ok() {
    local container="$1" name want got
    MANAGED_DETAIL=""
    for name in postfix-accounts.cf postfix-virtual.cf postfix-regexp.cf dovecot-quotas.cf dovecot-masters.cf; do
        want="0:10001 640"
        got=$(docker exec "${container}" stat -c '%u:%g %a' "/tmp/docker-mailserver/managed/${name}" 2>/dev/null) || { MANAGED_DETAIL+="${name} missing or unreadable"; return 1; }
        MANAGED_DETAIL+="${name} ${got}; "
        [[ "${got}" == "${want}" ]] || { MANAGED_DETAIL+="(expected ${want}); "; return 1; }
    done
    got=$(docker exec "${container}" stat -c '%u:%g %a' /var/lib/dms-manager/executor-staging/managed 2>/dev/null) || return 1
    MANAGED_DETAIL+="executor-staging/managed ${got}"
    [[ "${got}" == "10001:10001 700" ]]
}
function secret_files_ok() {
    local container="$1" got
    got=$(docker exec "${container}" stat -c '%u:%g %a' /srv/manager-secrets/quota-master.json 2>/dev/null) || return 1
    SECRET_DETAIL="quota-master.json ${got}"
    [[ "${got}" == "0:10001 440" ]]
}
function keys_are_secure() {
    local container="$1" name mode owner
    for name in session-key backup-key; do
        mode=$(root_exec "${container}" stat -c '%a' "/srv/manager-secrets/${name}") || return 1
        owner=$(root_exec "${container}" stat -c '%u:%g' "/srv/manager-secrets/${name}")
        [[ "${mode}" == 440 && "${owner}" == 0:10001 ]] || return 1
    done
}
function group_start_fresh() {
    local project="sis-${RUN_ID,,}-fresh" data port container
    project="${project//[^a-z0-9-]/-}"
    data="${WORK_DIR}/${project}"
    make_data_dir "${data}"
    start_project "${project}" "${data}" || { record START.fresh-volumes failed "compose up failed"; return; }
    container=$(container_of "${project}" "${data}")
    port=$(host_port "${project}" "${data}" 8000)
    if ! poll manager_healthy "${port}"; then
        record START.manager-reachable failed "no /health answer on 127.0.0.1:${port}; image-init: $(program_state "${container}" image-init)"
        docker logs "${container}" 2>&1 | tail -n 30 >&2
        return
    fi
    record START.manager-reachable passed "127.0.0.1:${port} answers /health"
    expect START.ports-loopback "all five published ports bind 127.0.0.1 with a dynamic host port" check_published_ports "${project}" "${data}"
    expect START.keys-created "session-key and backup-key exist with mode 440 and owner 0:10001" keys_are_secure "${container}"
    if directory_layout_ok "${container}"; then record START.directory-layout passed "${LAYOUT_DETAIL}"; else record START.directory-layout failed "${LAYOUT_DETAIL}"; fi
    local wizard probe_credentials="${WORK_DIR}/${project}-probe-credentials.json"
    if fetch_credentials "${container}" "${probe_credentials}" \
        && wizard=$(python3 -B "${SCRIPT_DIR}/wizard_probe.py" "http://127.0.0.1:${port}" "${probe_credentials}"); then
        record START.wizard-served passed "${wizard}"
    else
        record START.wizard-served failed "${wizard:-bootstrap credentials not readable in the container}"
    fi
    local mailserver others states
    # The bootstrap ends only after supervisord reports both programs as started, so wait for its state.
    poll bootstrap_finished "${container}"
    states="image-init $(program_state "${container}" image-init), dms-executor $(program_state "${container}" dms-executor), dms-manager $(program_state "${container}" dms-manager)"
    if [[ "${states}" == "image-init EXITED, dms-executor RUNNING, dms-manager RUNNING" ]]; then
        record START.programs-registered passed "${states}"
    else
        record START.programs-registered failed "${states}"
    fi
    mailserver=$(program_state "${container}" mailserver)
    others=$(docker exec "${container}" supervisorctl status | awk '$2 == "RUNNING" || $2 == "STARTING" {print $1}' | grep -Ev '^(image-init|dms-executor|dms-manager)$' || true)
    if [[ "${mailserver}" == STOPPED && -z "${others}" ]]; then
        record START.dms-stopped passed "mailserver ${mailserver}; no other DMS program running"
    else
        record START.dms-stopped failed "mailserver ${mailserver}; running: ${others//$'\n'/,}"
    fi
    if proc_privileges "${container}"; then
        record START.privileges passed "${PRIVILEGES_JSON}"
    else
        record START.privileges failed "${PRIVILEGES_JSON:-no /proc status}"
    fi
    printf '%s\n' "${PRIVILEGES_JSON:-}" | jq -c . >"${WORK_DIR}/privileges.json" 2>/dev/null || echo '{}' >"${WORK_DIR}/privileges.json"
    expect START.control-socket-denied "manager identity cannot open /dev/shm/supervisor.sock nor run supervisorctl" control_socket_denied "${container}"
    # Second start on the same volumes: valid keys must stay as they are (Requirement 3.2).
    secrets_listing "${container}" >"${WORK_DIR}/secrets-before.txt"
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
    start_project "${project}" "${data}" || { record START.existing-keys-unchanged failed "second compose up failed"; return; }
    container=$(container_of "${project}" "${data}")
    port=$(host_port "${project}" "${data}" 8000)
    poll manager_healthy "${port}" || { record START.existing-keys-unchanged failed "manager not reachable after the second start"; return; }
    secrets_listing "${container}" >"${WORK_DIR}/secrets-after.txt"
    expect START.existing-keys-unchanged "content hash, mode and owner of every file in secrets/ equal before and after" cmp -s "${WORK_DIR}/secrets-before.txt" "${WORK_DIR}/secrets-after.txt"
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
    FRESH_DATA="${data}"
}
function group_start_unsafe_key() {
    local project="sis-${RUN_ID,,}-unsafe" source_data="$1" data container logs state_init state_manager
    project="${project//[^a-z0-9-]/-}"
    data="${WORK_DIR}/${project}"
    mkdir -p "${data}"
    if ! docker run --rm --user 0 --entrypoint cp -v "${source_data}:/from:ro" -v "${data}:/to" "${IMAGE_TAG}" -a /from/. /to/ \
        || ! docker run --rm --user 0 --entrypoint chmod -v "${data}:/to" "${IMAGE_TAG}" 0644 /to/secrets/session-key; then
        record START.unsafe-key-blocks-manager failed "could not prepare the unsafe key as root"
        return
    fi
    start_project "${project}" "${data}" || { record START.unsafe-key-blocks-manager failed "compose up failed"; return; }
    container=$(container_of "${project}" "${data}")
    poll bash -c "[[ \$(docker exec '${container}' supervisorctl status image-init | awk '{print \$2}') =~ ^(EXITED|FATAL)\$ ]]" \
        || { record START.unsafe-key-blocks-manager failed "image-init did not finish"; return; }
    logs=$(docker logs "${container}" 2>&1)
    state_init=$(program_state "${container}" image-init)
    state_manager=$(program_state "${container}" dms-manager)
    local port
    port=$(host_port "${project}" "${data}" 8000)
    if [[ "${state_init}" == EXITED && "${state_manager}" == STOPPED ]] && ! manager_healthy "${port}" \
        && grep -q '/srv/manager-secrets/session-key' <<<"${logs}" && grep -q '0644' <<<"${logs}" \
        && grep -qiE 'chmod 0440|0440' <<<"${logs}"; then
        record START.unsafe-key-blocks-manager passed "image-init ${state_init}, dms-manager ${state_manager}; message: $(grep -m1 'session-key' <<<"${logs}")"
    else
        record START.unsafe-key-blocks-manager failed "image-init ${state_init}, dms-manager ${state_manager}; logs: $(tail -n 8 <<<"${logs}" | tr '\n' '|')"
    fi
    expect START.unsafe-key-untouched "the unsafe key keeps its mode 0644 (no silent repair)" test "$(root_exec "${container}" stat -c '%a' /srv/manager-secrets/session-key)" = 644
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
}
# Unit-test kinds the gate requires, with the test path of each; a kind that does not run is a failed check.
UNIT_KINDS=(executor probe)
declare -A UNIT_TEST_PATHS=([executor]="tests/executor" [probe]="${GATE_AREA}/probe/tests")
# The unit tests import and test these paths of the working tree; the image comes from git archive of the revision.
UNIT_SOURCE_PATHS=(app docker tests pyproject.toml uv.lock "${GATE_AREA}/probe")
UNIT_TESTED_REVISION="" UNIT_DIFFERING_PATHS=""
# Prints the paths of UNIT_SOURCE_PATHS that differ between the working tree and MANAGER_REVISION; fails when git cannot tell.
function unit_tree_diff() {
    local changed untracked
    changed=$(git -C "${REPO_ROOT}" diff --name-only "${MANAGER_REVISION}" -- "${UNIT_SOURCE_PATHS[@]}") || return 1
    untracked=$(git -C "${REPO_ROOT}" ls-files --others --exclude-standard -- "${UNIT_SOURCE_PATHS[@]}") || return 1
    printf '%s\n' "${changed}" "${untracked}" | sed '/^$/d' | sort -u
}
function unit_tests() {
    local kind path result detail differing tree_ok=true
    UNIT_JSON='{}'
    UNIT_TESTED_REVISION=$(git -C "${REPO_ROOT}" rev-parse --verify 'HEAD^{commit}' 2>/dev/null) || UNIT_TESTED_REVISION=unknown
    if differing=$(unit_tree_diff); then
        UNIT_DIFFERING_PATHS="${differing}"
        [[ -z "${differing}" ]] || tree_ok=false
    else
        UNIT_DIFFERING_PATHS="git could not compare the working tree with ${MANAGER_REVISION}"
        tree_ok=false
    fi
    for kind in "${UNIT_KINDS[@]}"; do
        path="${UNIT_TEST_PATHS[${kind}]}"
        if [[ "${tree_ok}" != true ]]; then
            result=failed
            detail="working tree differs from built revision ${MANAGER_REVISION:0:12}: ${UNIT_DIFFERING_PATHS//$'\n'/, }"
        elif ! compgen -G "${REPO_ROOT}/${path}/test_*.py" >/dev/null; then
            result=failed
            detail="required unit tests not found in ${path}"
        elif (cd "${REPO_ROOT}" && PYTHONDONTWRITEBYTECODE=1 uv run --no-sync pytest -q -p no:cacheprovider "${path}" >"${WORK_DIR}/unit-${kind}.log" 2>&1); then
            result=passed
            detail="${path} at ${MANAGER_REVISION:0:12}, identical to the working tree"
        else
            result=failed
            detail="pytest failed in ${path}, log ${WORK_DIR}/unit-${kind}.log"
        fi
        record "UNIT.${kind}" "${result}" "${detail}"
        UNIT_JSON=$(jq -c --arg kind "${kind}" --arg result "${result}" '. + {($kind): $result}' <<<"${UNIT_JSON}")
    done
}
# Checks of the groups behind START. A selected group that left a check unrecorded failed; an unselected group is only reported.
function record_not_executed() {
    local reason="$1" group id status detail
    declare -A groups=(
        [LIFECYCLE]="wizard-and-dms-start tls-key-ownership fingerprint-equals-reference abort-before-wizard restart-without-marker abort-after-wizard abort-keeps-setup-marker abort-after-partial-start partial-start-had-running-daemons retry-after-abort restart-with-setup-marker mailbox-via-gui sendmail-as-non-root manager-reads-mail-log queue-read-as-manager"
        [HANDLERS]="h1-on h1-idempotent h1-off h2-on h2-idempotent h2-off rspamd-controller h2-hfilter h2-mark-as-read h3 h3-dnsbl h3-spoof h3-mailbox-limit h3-reject-unknown-hostname h4-on h4-config h4-off h4-reuse h5-pflogsumm h5-logwatch h5-addresses h5-logrotate"
        [CLAMAV]="cycle-via-apply-path eicar restart-without-permission-error mail-integrity services-page-follows-supervisord failed-apply-recovery message-size-limit"
        [SECURITY]="manager-process-privileges root-consumed-file-inventory negative-checks hostile-valid-inputs antispam-files antispam-credential antispam-loopback-measured"
        [VARIANT_R]="idempotency data-integrity repeat-after-restart"
    )
    for group in LIFECYCLE HANDLERS CLAMAV SECURITY VARIANT_R; do
        status=not_executed detail="${reason}"
        if [[ ",${GROUPS_TO_RUN}," == *",${group},"* ]]; then
            status=failed detail="selected group, not executed"
        fi
        for id in ${groups[${group}]}; do
            grep -q "\"id\":\"${group}.${id}\"" "${CHECKS_FILE}" && continue
            record "${group}.${id}" "${status}" "${detail}"
        done
    done
}
# Valid JSON, a non-empty .checks array, and an id plus a known status on every entry.
function validate_evidence() {
    local file="$1"
    [[ -s "${file}" ]] || { log "ERROR: evidence file ${file} is missing or empty"; return 1; }
    jq -e '(.checks | type == "array" and length > 0)
        and all(.checks[]; (.id | type == "string" and length > 0) and (.status | IN("passed", "failed", "not_executed")))' \
        "${file}" >/dev/null 2>&1 || { log "ERROR: evidence file ${file} is not valid JSON or its checks do not match the schema"; return 1; }
}
# 0: valid report without failed checks; 1: valid report with failed checks or an invalid report.
function evidence_exit_code() {
    local file="$1" failed
    validate_evidence "${file}" || return 1
    failed=$(jq -r '[.checks[] | select(.status == "failed")] | length' "${file}") || { log "ERROR: failed checks of ${file} could not be counted"; return 1; }
    [[ "${failed}" =~ ^[0-9]+$ ]] || { log "ERROR: failed check count '${failed}' of ${file} is not a number"; return 1; }
    if (( failed > 0 )); then
        log "gate failed: ${failed} failed check(s)"
        return 1
    fi
}
function write_evidence() {
    local finished_at out
    finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    out="${EVIDENCE_DIR}/evidence-${RUN_ID}.json"
    jq -n --slurpfile checks "${CHECKS_FILE}" --slurpfile privileges "${WORK_DIR}/privileges.json" \
        --slurpfile fingerprints "${WORK_DIR}/fingerprints.json" --slurpfile failures "${WORK_DIR}/failure.json" \
        --slurpfile mail "${WORK_DIR}/mail-integrity.json" --slurpfile effects "${WORK_DIR}/effects.json" --slurpfile security "${WORK_DIR}/security.json" \
        --arg image "${IMAGE_ID}" --arg dms "${DMS_DIGEST}" --arg commit "${MANAGER_REVISION}" \
        --arg started "${STARTED_AT}" --arg finished "${finished_at}" --arg hash "${IMAGE_GATE_HASH}" --arg outside "${OUTSIDE_CHANGES}" --arg capmode "${CAP_MODE}" --arg capadd "${CAP_ADD_SET}" \
        --argjson units "${UNIT_JSON}" --arg unit_tested "${UNIT_TESTED_REVISION}" --arg unit_differing "${UNIT_DIFFERING_PATHS}" --argjson bytes "${IMAGE_BYTES}" --argjson seconds "${BUILD_SECONDS}" '
        {image_digest: $image, dms_digest: $dms, commit: $commit,
         image_area_hash: $hash, image_area_state: "built from git archive of the commit",
         outside_image_area_changes: ($outside | split("\n") | map(select(. != ""))),
         started_at: $started, finished_at: $finished, variant: null,
         capabilities: {mode: $capmode, cap_add: ($capadd | split(",") | map(select(. != "")))},
         image: {size_bytes: $bytes, build_seconds: $seconds},
         checks: $checks, privileges: ($privileges[0] // {}),
         fingerprints: $fingerprints[0], failure_state: $failures[0], mail_integrity: $mail[0], effects: $effects[0], security: $security[0], patch_inventory: [],
         unit_tests: $units,
         unit_test_revisions: {built_revision: $commit, tested_revision: $unit_tested, differing_paths: ($unit_differing | split("\n") | map(select(. != "")))},
         evidence_classes: {unit_tests: "unit", checks: "real DMS 17.0.0 image"}}' >"${out}" || { log "ERROR: evidence could not be written to ${out}"; return 1; }
    log "evidence written to ${out}"
    validate_evidence "${out}" || return 1
    jq -r '.checks | group_by(.status) | map("\(.[0].status): \(length)") | join(", ")' "${out}" >&2
    evidence_exit_code "${out}"
}
# --- group LIFECYCLE ---------------------------------------------------------------------------------------
LIFECYCLE_DOMAIN="gate-check.org"
LIFECYCLE_HOSTNAME="mail.gate-check.org"
LONG_ATTEMPTS=300
S_PROJECT="" S_DATA="" S_CONTAINER="" S_CRED="" S_ADMIN_PW="" S_PM_PW=""
S_PORT="" S_SMTP="" S_SUBMISSION="" S_IMAP=""
function random_password() { printf 'Sp%s9!x' "$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20)"; }
# gate_run <command> [args]: the password options move into the environment of this one child, out of the process list.
function gate_run() {
    local -a args=()
    local runner="$1"
    shift
    while (($#)); do
        case "$1" in
            --admin-password) export GATE_ADMIN_PASSWORD="$2"; shift 2 ;;
            --postmaster-password) export GATE_POSTMASTER_PASSWORD="$2"; shift 2 ;;
            --mailbox-password) export GATE_MAILBOX_PASSWORD="$2"; shift 2 ;;
            *) args+=("$1"); shift ;;
        esac
    done
    "${runner}" "${args[@]}"
}
function lifecycle_py() { python3 -B "${SCRIPT_DIR}/lifecycle_driver.py" "$@"; }
function driver() { (gate_run lifecycle_py "$@"); }
function probe_tool() { (cd "${REPO_ROOT}" && uv run --no-sync python -B "${GATE_AREA}/probe/probe.py" "$@"); }
function poll_n() {
    local attempts="$1" attempt
    shift
    for ((attempt = 0; attempt < attempts; attempt++)); do
        "$@" && return 0
        sleep 1
    done
    return 1
}
function add_json_entry() {
    local file="$1" key="$2" value_file="$3"
    jq -c --arg k "${key}" --slurpfile v "${value_file}" '. + {($k): $v[0]}' "${file}" >"${file}.new" && mv "${file}.new" "${file}"
}
function refresh_scenario() {
    S_CONTAINER=$(container_of "${S_PROJECT}" "${S_DATA}")
    S_PORT=$(host_port "${S_PROJECT}" "${S_DATA}" 8000)
    S_SMTP=$(host_port "${S_PROJECT}" "${S_DATA}" 25)
    S_SUBMISSION=$(host_port "${S_PROJECT}" "${S_DATA}" 587)
    S_IMAP=$(host_port "${S_PROJECT}" "${S_DATA}" 993)
}
function open_scenario() {
    S_PROJECT="sis-${RUN_ID,,}-$1"
    S_PROJECT="${S_PROJECT//[^a-z0-9-]/-}"
    S_DATA="${WORK_DIR}/${S_PROJECT}"
    S_CRED="${WORK_DIR}/${S_PROJECT}-credentials.json"
    make_data_dir "${S_DATA}"
    start_project "${S_PROJECT}" "${S_DATA}" || return 1
    refresh_scenario
    poll manager_healthy "${S_PORT}" || return 1
    poll root_exec "${S_CONTAINER}" test -s /var/lib/dms-manager/.bootstrap-admin-credentials && fetch_credentials "${S_CONTAINER}" "${S_CRED}"
}
function close_scenario() { compose "${S_PROJECT}" "${S_DATA}" down --timeout 30 >/dev/null 2>&1; }
function run_wizard() {
    S_ADMIN_PW=$(random_password)
    S_PM_PW=$(random_password)
    WIZARD_OUT=$(driver wizard --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" \
        --hostname "${LIFECYCLE_HOSTNAME}" --domain "${LIFECYCLE_DOMAIN}" --postmaster-password "${S_PM_PW}" 2>&1)
}
function services_up() { probe_tool services --smtp "$1" --submission "$2" --imap "$3" >/dev/null 2>&1; }
function dms_settled() {
    local status
    # supervisorctl exits 3 while any program is stopped, so its exit code says nothing here.
    status=$(docker exec "$1" supervisorctl status 2>/dev/null)
    [[ "$(awk '$1 == "mailserver" {print $2}' <<<"${status}")" == RUNNING ]] && ! grep -qE ' (STARTING|BACKOFF) ' <<<"${status}"
}
function scenario_dms_up() {
    poll_n "${LONG_ATTEMPTS}" dms_settled "${S_CONTAINER}" && poll_n "${LONG_ATTEMPTS}" services_up "${S_SMTP}" "${S_SUBMISSION}" "${S_IMAP}"
}
function capture_outputs() {
    local container="$1" dir="$2" kind="$3" commands name
    local -a args
    mkdir -p "${dir}"
    commands=$(probe_tool commands "${kind}")
    while IFS= read -r name; do
        mapfile -t args < <(jq -r --arg n "${name}" '.[$n][]' <<<"${commands}")
        docker exec "${container}" "${args[@]}" >"${dir}/${name}.out" 2>/dev/null
        echo $? >"${dir}/${name}.rc"
    done < <(jq -r 'keys[]' <<<"${commands}")
}
# Fingerprint of a running container into ${WORK_DIR}/fp-<label>.json; the label is also the key in the evidence.
function take_fingerprint() {
    local container="$1" label="$2"
    capture_outputs "${container}" "${WORK_DIR}/out-${label}" fingerprint
    probe_tool fingerprint "${WORK_DIR}/out-${label}" >"${WORK_DIR}/fp-${label}.json" && add_json_entry "${WORK_DIR}/fingerprints.json" "${label}" "${WORK_DIR}/fp-${label}.json"
}
# Reference_Container: the unpatched DMS image with the volumes of the scenario (same wizard values, no manager).
function reference_fingerprint() {
    local label="$1" source="$2" ref name pointer port_smtp port_sub port_imap hostname
    local -a env_args=()
    hostname=$(docker inspect -f '{{.Config.Hostname}}' "${S_CONTAINER}")
    ref="${WORK_DIR}/ref-${label}"
    name="sis-${RUN_ID,,}-ref-${label}"
    name="${name//[^a-z0-9-]/-}"
    mkdir -p "${ref}"/{state,mail,logs}
    copy_as_root "${source}" "${ref}" config managed certs || return 1
    while IFS= read -r pointer; do env_args+=(-e "${pointer}"); done < <(grep -oE '[A-Z_]+__FILE: /tmp/[^ ]+' "${COMPOSE_FILE}" | sed 's/: /=/')
    docker run -d --name "${name}" --label "org.dms-image.run=${RUN_ID}" "${CAP_DOCKER_ARGS[@]}" "${env_args[@]}" \
        --hostname "${hostname}" -p 127.0.0.1::25 -p 127.0.0.1::587 -p 127.0.0.1::993 \
        -v "${ref}/config:/tmp/docker-mailserver" -v "${ref}/managed:/tmp/docker-mailserver/managed:ro" \
        -v "${ref}/certs:/etc/dms-certs:ro" -v "${ref}/state:/var/mail-state" -v "${ref}/mail:/var/mail" -v "${ref}/logs:/var/log/mail" \
        "${DMS_IMAGE_REF}" >/dev/null || return 1
    port_smtp=$(docker port "${name}" 25/tcp | head -n1 | cut -d: -f2)
    port_sub=$(docker port "${name}" 587/tcp | head -n1 | cut -d: -f2)
    port_imap=$(docker port "${name}" 993/tcp | head -n1 | cut -d: -f2)
    if poll_n "${LONG_ATTEMPTS}" dms_settled "${name}" && poll_n "${LONG_ATTEMPTS}" services_up "${port_smtp}" "${port_sub}" "${port_imap}"; then
        take_fingerprint "${name}" "ref-${label}" || { docker rm -f "${name}" >/dev/null 2>&1; return 1; }
        docker rm -f "${name}" >/dev/null 2>&1
        return 0
    fi
    docker logs "${name}" 2>&1 | tail -n 20 >&2
    docker rm -f "${name}" >/dev/null 2>&1
    return 1
}
# ADR-005 §11 (a), owner decision 2026-12-10: the virus database stays after OFF.
# With after-on, only the source clamav.lib_clamav may deviate; every other source stays strict.
function fingerprint_diff() {
    local reference="$1" image="$2" after_on="${3:-}"
    FP_DIFF=$(probe_tool diff "${WORK_DIR}/fp-${reference}.json" "${WORK_DIR}/fp-${image}.json") && return 0
    [[ "${after_on}" == after-on ]] && jq -e 'del(."clamav.lib_clamav") | length == 0' <<<"${FP_DIFF}" >/dev/null 2>&1
}
function mailserver_state() { program_state "$1" mailserver; }
function failure_written() {
    docker exec "$1" cat /run/dms-executor/dms-failure.json 2>/dev/null | jq -e '.phase == "stopped"' >/dev/null 2>&1
}
function running_dms_programs() {
    docker exec "$1" supervisorctl status | awk '$2 == "RUNNING" || $2 == "STARTING" {print $1}' | grep -Ev '^(image-init|dms-executor|dms-manager)$' || true
}
function abort_shown() {
    ABORT_SHOW_TRIES=$((ABORT_SHOW_TRIES + 1))
    ABORT_SHOW=$(driver show --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}")
}
# Requirements 3.6 and 3.7 after an abort: isolation, no partial service, failure state, display in the manager.
function abort_checks() {
    local id="$1" started_before="$2" expect_text="$3" container="${S_CONTAINER}" failure message others started restarts show problems=""
    poll failure_written "${container}" || { record "LIFECYCLE.${id}" failed "no DMS_Failure_State with phase stopped appeared"; return 1; }
    poll bash -c "[[ \$(docker exec '${container}' supervisorctl status mailserver | awk '{print \$2}') =~ ^(EXITED|FATAL|STOPPED)\$ ]]" || problems+="mailserver did not end; "
    failure=$(docker exec "${container}" cat /run/dms-executor/dms-failure.json)
    printf '%s\n' "${failure}" >"${WORK_DIR}/failure-${id}.json"
    add_json_entry "${WORK_DIR}/failure.json" "${id}" "${WORK_DIR}/failure-${id}.json"
    message=$(jq -r .message <<<"${failure}")
    others=$(running_dms_programs "${container}")
    [[ -z "${others}" ]] || problems+="programs still running: ${others//$'\n'/,}; "
    started=$(docker inspect -f '{{.State.StartedAt}}' "${container}")
    restarts=$(docker inspect -f '{{.RestartCount}}' "${container}")
    [[ "${started}" == "${started_before}" && "${restarts}" == 0 && "$(docker inspect -f '{{.State.Running}}' "${container}")" == true ]] \
        || problems+="the container was restarted or stopped; "
    [[ "$(program_state "${container}" dms-executor)" == RUNNING && "$(program_state "${container}" dms-manager)" == RUNNING ]] \
        || problems+="executor or manager not running; "
    manager_healthy "${S_PORT}" || problems+="manager not reachable; "
    [[ "${message}" == *"${expect_text}"* ]] || problems+="message lacks '${expect_text}'; "
    # The abort display follows the executor by up to PROBE_INTERVAL_SECONDS + _PROBE_TIMEOUT (app/executor_link.py).
    SECONDS=0 ABORT_SHOW_TRIES=0
    if ! POLL_ATTEMPTS="${ABORT_SHOW_WAIT_SECONDS}" poll abort_shown; then
        show="${ABORT_SHOW}"
        problems+="manager shows no failure after ${ABORT_SHOW_TRIES} attempts in ${SECONDS}s (${show}); "
        {
            echo "--- read-state dms as manager uid"; executor_call "${container}" read-state '{"area":"dms"}' 2>&1
            echo "--- supervisorctl status"; docker exec "${container}" supervisorctl status 2>&1
            echo "--- manager log files"; docker exec "${container}" bash -c 'tail -n 60 /var/lib/dms-manager/logs/* /var/log/dms-manager/* 2>/dev/null'
        } >"${WORK_DIR}/show-diagnostics-${id}.txt" 2>&1
        mkdir -p "${EVIDENCE_DIR}/logs-${RUN_ID}" && cp "${WORK_DIR}/show-diagnostics-${id}.txt" "${EVIDENCE_DIR}/logs-${RUN_ID}/"
    fi
    [[ -n "${show:-}" ]] || show="${ABORT_SHOW}"
    if [[ -z "${problems}" ]]; then
        record "LIFECYCLE.${id}" passed "message: ${message}; no DMS program running; executor and manager running; container not restarted; shown: ${show} (${ABORT_SHOW_TRIES} attempts, ${SECONDS}s)"
    else
        record "LIFECYCLE.${id}" failed "${problems}message: ${message}"
    fi
}
function root_exec() { docker exec -u 0 "$@"; }
function executor_call() {
    as_manager "$1" python3 -c "
import json, socket, sys
s = socket.socket(socket.AF_UNIX)
s.settimeout(180)
s.connect('/run/dms-executor/executor.sock')
s.sendall(json.dumps({'operation': sys.argv[1], 'params': json.loads(sys.argv[2])}).encode() + b'\n')
s.shutdown(socket.SHUT_WR)
data = b''
while chunk := s.recv(65536):
    data += chunk
print(data.decode())" "$2" "${3:-{\}}"
}
function wizard_with_dms() {
    local id="$1"
    open_scenario "$2" || { record "LIFECYCLE.${id}" failed "stack did not start"; return 1; }
    run_wizard || { record "LIFECYCLE.${id}" failed "wizard: ${WIZARD_OUT}"; return 1; }
    scenario_dms_up || { record "LIFECYCLE.${id}" failed "DMS did not come up after the wizard (${WIZARD_OUT})"; return 1; }
}
function lifecycle_main() {
    local id=wizard-and-dms-start started_before started_after marker mailserver
    open_scenario main || { record "LIFECYCLE.${id}" failed "stack did not start"; close_scenario; return; }
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    run_wizard || { record "LIFECYCLE.${id}" failed "wizard: ${WIZARD_OUT}"; close_scenario; return; }
    scenario_dms_up || { record "LIFECYCLE.${id}" failed "DMS did not come up after the wizard (${WIZARD_OUT})"; close_scenario; return; }
    started_after=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    marker=$(setup_marker_state)
    mailserver=$(mailserver_state "${S_CONTAINER}")
    if [[ "${marker}" == present && "${mailserver}" == RUNNING && "${started_before}" == "${started_after}" ]]; then
        record "LIFECYCLE.${id}" passed "wizard through the web GUI; Setup_Marker ${marker}; mailserver ${mailserver}; SMTP 25/587 and IMAP 993 answer; one compose up, container not recreated or restarted"
    else
        record "LIFECYCLE.${id}" failed "marker ${marker}; mailserver ${mailserver}; started ${started_before} / ${started_after}"
    fi
    if tls_key_is_root_owned "${S_CONTAINER}"; then
        record LIFECYCLE.tls-key-ownership passed "${TLS_DETAIL}"
    else
        record LIFECYCLE.tls-key-ownership failed "${TLS_DETAIL:-key or chain missing}"
    fi
    if take_fingerprint "${S_CONTAINER}" main-wizard && reference_fingerprint main "${S_DATA}"; then
        if fingerprint_diff ref-main main-wizard; then
            record LIFECYCLE.fingerprint-equals-reference passed "Effective_Config_Fingerprint equals the reference container with the same wizard values"
        else
            record LIFECYCLE.fingerprint-equals-reference failed "diff: $(jq -c . <<<"${FP_DIFF}")"
        fi
    else
        record LIFECYCLE.fingerprint-equals-reference failed "fingerprint or reference container not available"
    fi
    lifecycle_mailbox
    if managed_rights_ok "${S_CONTAINER}"; then
        record LIFECYCLE.managed-file-rights passed "root-owned, manager-readable, written only by the executor: ${MANAGED_DETAIL}"
    else
        record LIFECYCLE.managed-file-rights failed "${MANAGED_DETAIL:-staging directory or file missing}"
    fi
    if secret_files_ok "${S_CONTAINER}"; then
        record LIFECYCLE.quota-master-credential-rights passed "${SECRET_DETAIL}"
    else
        record LIFECYCLE.quota-master-credential-rights failed "${SECRET_DETAIL:-quota-master.json missing}"
    fi
    lifecycle_sendmail
    lifecycle_restart
    lifecycle_log_access
    lifecycle_queue_read
    close_scenario
}
# Mailbox through the real Change_Set flow; IMAP login and delivery without a restart.
function lifecycle_mailbox() {
    local id=mailbox-via-gui address="alice@${LIFECYCLE_DOMAIN}" box_pw before after pid_before pid_after container_before changed result mail
    box_pw=$(random_password)
    pid_before=$(docker exec "${S_CONTAINER}" supervisorctl pid mailserver)
    container_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    before=$(managed_listing "${S_CONTAINER}")
    result=$(driver mailbox --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --address "${address}" --mailbox-password "${box_pw}" 2>&1) \
        || { record "LIFECYCLE.${id}" failed "GUI flow: ${result}"; return; }
    after=$(managed_listing "${S_CONTAINER}")
    changed=$(diff <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | awk '/^[<>]/ {print $4}' | sort -u | tr '\n' ' ')
    S_BOX_ADDRESS="${address}" S_BOX_PW="${box_pw}"
    mail=$(driver mail --imap "${S_IMAP}" --submission "${S_SUBMISSION}" --address "${address}" --mailbox-password "${box_pw}" 2>&1) \
        || { record "LIFECYCLE.${id}" failed "IMAP login or delivery: ${mail}; GUI: ${result}"; return; }
    pid_after=$(docker exec "${S_CONTAINER}" supervisorctl pid mailserver)
    if [[ "${pid_before}" == "${pid_after}" && "$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")" == "${container_before}" ]]; then
        record "LIFECYCLE.${id}" passed "created through ${result}; IMAP login and delivery ${mail}; no restart (mailserver pid ${pid_after}); managed files changed: ${changed}"
    else
        record "LIFECYCLE.${id}" failed "the mail server or the container restarted (pid ${pid_before} to ${pid_after})"
    fi
}
# The DMS mail user (UID 5000) runs sendmail for Sieve redirects and vacation replies; Postfix hands that over
# through the setgid postdrop, which no-new-privileges disables; postdrop then retries forever, hence the timeout.
function lifecycle_sendmail() {
    local id=sendmail-as-non-root user before after output deadline
    [[ -n "${S_BOX_ADDRESS}" ]] || { record "LIFECYCLE.${id}" failed "no mailbox from mailbox-via-gui"; return; }
    user=$(docker exec "${S_CONTAINER}" getent passwd 5000 | cut -d: -f1)
    before=$(driver count --imap "${S_IMAP}" --address "${S_BOX_ADDRESS}" --mailbox-password "${S_BOX_PW}" | jq -r '.count // -1')
    output=$(printf 'From: %s\nTo: %s\nSubject: sendmail probe\n\nbody\n' "${user:-5000}@localhost" "${S_BOX_ADDRESS}" \
        | docker exec -i -u 5000:5000 "${S_CONTAINER}" timeout 60 /usr/sbin/sendmail -i "${S_BOX_ADDRESS}" 2>&1)
    local status=$?
    after="${before}"
    deadline=$((SECONDS + 60))
    while (( status == 0 && after <= before && SECONDS < deadline )); do
        sleep 2
        after=$(driver count --imap "${S_IMAP}" --address "${S_BOX_ADDRESS}" --mailbox-password "${S_BOX_PW}" | jq -r '.count // -1')
    done
    if (( status == 0 && after > before )); then
        record "LIFECYCLE.${id}" passed "sendmail as UID 5000 (${user:-unnamed}) delivered: INBOX ${before} to ${after} (${CAP_MODE})"
    else
        record "LIFECYCLE.${id}" failed "sendmail as UID 5000 (${user:-unnamed}) exit ${status}, INBOX ${before} to ${after} (${CAP_MODE}): ${output:0:300}"
    fi
}
# Docker restart with Setup_Marker; DMS starts without intervention, fingerprint unchanged.
function lifecycle_restart() {
    local id=restart-with-setup-marker marker
    take_fingerprint "${S_CONTAINER}" main-before-restart || { record "LIFECYCLE.${id}" failed "no fingerprint before the restart"; return; }
    docker restart "${S_CONTAINER}" >/dev/null 2>&1 || { record "LIFECYCLE.${id}" failed "docker restart failed"; return; }
    refresh_scenario
    poll manager_healthy "${S_PORT}" || { record "LIFECYCLE.${id}" failed "manager not reachable after the restart"; return; }
    if ! scenario_dms_up; then
        record "LIFECYCLE.${id}" failed "DMS did not start after the restart; mailserver $(mailserver_state "${S_CONTAINER}")"
        return
    fi
    marker=$(setup_marker_state)
    take_fingerprint "${S_CONTAINER}" main-after-restart
    if [[ "${marker}" == present ]] && fingerprint_diff main-before-restart main-after-restart; then
        record "LIFECYCLE.${id}" passed "after docker restart: bootstrap, executor, manager and mailserver running without an operator step; Setup_Marker ${marker}; fingerprint unchanged"
    else
        record "LIFECYCLE.${id}" failed "marker ${marker}; diff: $(jq -c . <<<"${FP_DIFF:-{\}}")"
    fi
}
# The manager reads mail.log locally after DMS has run and restarted; it must see the same file the log page shows.
function lifecycle_log_access() {
    local id=manager-reads-mail-log log=/var/log/mail/mail.log detail
    detail=$(root_exec "${S_CONTAINER}" stat -c '%U:%G %a' "${log}" 2>&1 | head -c 200)
    if as_manager "${S_CONTAINER}" timeout 20 head -c 1 "${log}" >/dev/null 2>&1; then
        record "LIFECYCLE.${id}" passed "UID 10001 reads ${log} after the restart (${detail})"
    else
        record "LIFECYCLE.${id}" failed "UID 10001 cannot read ${log} after the restart (${detail})"
    fi
}
# The manager (UID 10001) reads the Postfix queue through the GUI page; seeded messages stay deferred (192.0.2.1 never answers).
function lifecycle_queue_read() {
    local id=queue-read-as-manager seeds=3 ids gui before after status=0
    [[ -n "${S_BOX_ADDRESS}" ]] || { record "LIFECYCLE.${id}" failed "no mailbox from mailbox-via-gui"; return; }
    baseline_to baseline-before-queue-read
    uv_driver send --submission "${S_SUBMISSION}" --address "${S_BOX_ADDRESS}" --mailbox-password "${S_BOX_PW}" --target "${QUEUED_TARGET}" --count "${seeds}" >/dev/null 2>&1 \
        || { record "LIFECYCLE.${id}" failed "queue seeding failed"; return; }
    queue_holds_n "${S_CONTAINER}" "${seeds}" || poll_n 60 queue_holds_n "${S_CONTAINER}" "${seeds}" \
        || { record "LIFECYCLE.${id}" failed "postqueue does not list exactly ${seeds} messages: $(docker exec "${S_CONTAINER}" postqueue -j 2>/dev/null | grep -c queue_id)"; return; }
    ids=$(docker exec "${S_CONTAINER}" postqueue -j 2>/dev/null | jq -r '.queue_id')
    gui=$(poll_gui_queue "${seeds}") || status=$?
    while IFS= read -r queue_id; do
        [[ -n "${queue_id}" ]] && root_exec "${S_CONTAINER}" postsuper -d "${queue_id}" >/dev/null 2>&1
    done <<<"${ids}"
    after=$(docker exec "${S_CONTAINER}" postqueue -j 2>/dev/null | grep -c queue_id)
    baseline_to baseline-after-queue-read
    before="${WORK_DIR}/baseline-before-queue-read.json"
    if (( status != 0 )); then
        record "LIFECYCLE.${id}" failed "the queue page did not show exactly ${seeds} messages as UID 10001: ${gui:0:300}"
    elif (( after != 0 )); then
        record "LIFECYCLE.${id}" failed "${after} seeded messages remain after the cleanup"
    elif probe_tool baseline-compare "${before}" "${WORK_DIR}/baseline-after-queue-read.json" >"${WORK_DIR}/queue-read-baseline.json"; then
        record "LIFECYCLE.${id}" passed "GET /ui/queue as the signed-in user shows exactly ${seeds} deferred messages (${gui}); cleanup removed them; Mail_Baseline_Data unchanged"
    else
        record "LIFECYCLE.${id}" failed "queue read ok (${gui}); Mail_Baseline_Data changed: $(head -c 300 "${WORK_DIR}/queue-read-baseline.json")"
    fi
}
function queue_holds_n() { [[ "$(docker exec "$1" postqueue -j 2>/dev/null | grep -c queue_id)" -eq "$2" ]]; }
# The page serves a cached reading for a few seconds, so the expected count is polled for.
function poll_gui_queue() {
    local expected="$1" attempt answer
    for ((attempt = 0; attempt < 30; attempt++)); do
        answer=$(driver queue --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --expect "${expected}" 2>&1) && { printf '%s' "${answer}"; return 0; }
        sleep 2
    done
    printf '%s' "${answer}"
    return 1
}
# Throwaway: DMS aborts before the wizard (no Setup_Marker); a later restart must not start DMS.
function lifecycle_abort_before() {
    local id=abort-before-wizard started_before
    open_scenario abortbefore || { record "LIFECYCLE.${id}" failed "stack did not start"; close_scenario; return; }
    S_ADMIN_PW=$(random_password)
    # The one-time credential is consumed here so that later calls sign in with the chosen password.
    driver signin --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" >/dev/null 2>&1 \
        || { record "LIFECYCLE.${id}" failed "sign-in with the one-time credential failed"; close_scenario; return; }
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    root_exec "${S_CONTAINER}" bash -c "printf hourly >/tmp/docker-mailserver/managed/start/LOGROTATE_INTERVAL; printf '${LIFECYCLE_HOSTNAME}' >/tmp/docker-mailserver/managed/start/OVERRIDE_HOSTNAME;
        f=/tmp/docker-mailserver/managed/postfix-accounts.cf; [[ -e \$f ]] || : >\$f;
        printf 'gate@${LIFECYCLE_DOMAIN}|%s\\n' \"\$(doveadm pw -s SHA512-CRYPT -p gate-pass-1)\" | dd of=\$f oflag=append conv=notrunc,nocreat status=none" \
        || { record "LIFECYCLE.${id}" failed "could not write the invalid value"; return; }
    root_exec "${S_CONTAINER}" supervisorctl start mailserver >/dev/null 2>&1
    abort_checks "${id}" "${started_before}" ""
    root_exec "${S_CONTAINER}" rm -f /tmp/docker-mailserver/managed/start/LOGROTATE_INTERVAL /tmp/docker-mailserver/managed/start/OVERRIDE_HOSTNAME
    docker restart "${S_CONTAINER}" >/dev/null 2>&1
    refresh_scenario
    poll manager_healthy "${S_PORT}" && poll bootstrap_finished "${S_CONTAINER}"
    local marker state
    marker=$(setup_marker_state)
    state=$(mailserver_state "${S_CONTAINER}")
    if [[ "${marker}" == missing && "${state}" == STOPPED && -z "$(running_dms_programs "${S_CONTAINER}")" ]]; then
        record LIFECYCLE.restart-without-marker passed "restart without Setup_Marker: manager reachable, mailserver ${state}, no DMS program running"
    else
        record LIFECYCLE.restart-without-marker failed "marker ${marker}; mailserver ${state}; running: $(running_dms_programs "${S_CONTAINER}" | tr '\n' ',')"
    fi
    close_scenario
}
# Throwaway: wizard done, then an invalid value and a restart; the Setup_Marker must survive the abort.
function lifecycle_abort_after() {
    local id=abort-after-wizard started_before
    wizard_with_dms "${id}" abortafter || { close_scenario; return; }
    root_exec "${S_CONTAINER}" bash -c 'printf hourly >/tmp/docker-mailserver/managed/start/LOGROTATE_INTERVAL; rm -f /CONTAINER_START' \
        || { record "LIFECYCLE.${id}" failed "could not prepare the abort"; return; }
    docker restart "${S_CONTAINER}" >/dev/null 2>&1
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    refresh_scenario
    poll manager_healthy "${S_PORT}"
    abort_checks "${id}" "${started_before}" "LOGROTATE_INTERVAL"
    if [[ "$(setup_marker_state)" == present ]]; then
        record LIFECYCLE.abort-keeps-setup-marker passed "the Setup_Marker exists after the DMS abort"
    else
        record LIFECYCLE.abort-keeps-setup-marker failed "the Setup_Marker is gone after the DMS abort"
    fi
    close_scenario
}
# Throwaway: abort while daemons already run (invalid Dovecot override), then a corrected retry.
function lifecycle_abort_partial() {
    local id=abort-after-partial-start started_before running count
    wizard_with_dms "${id}" partial || { close_scenario; return; }
    # An invalid Dovecot override does not abort DMS, so the patched _shutdown is called on the running mailserver itself.
    # error.sh sets SCRIPT_PID to its own shell when sourced, so the mailserver PID is assigned after sourcing.
    running=$(running_dms_programs "${S_CONTAINER}" | grep -v '^mailserver$')
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    root_exec "${S_CONTAINER}" bash -c "source /usr/local/bin/helpers/log.sh; source /usr/local/bin/helpers/error.sh; SCRIPT_PID=\$(supervisorctl pid mailserver); _shutdown 'induced abort with running services'" >/dev/null 2>&1
    abort_checks "${id}" "${started_before}" "induced abort"
    count=$(grep -c . <<<"${running}")
    if (( count > 0 )); then
        record LIFECYCLE.partial-start-had-running-daemons passed "${count} DMS programs ran before the abort and were stopped: ${running//$'\n'/,}"
    else
        record LIFECYCLE.partial-start-had-running-daemons failed "no DMS program entered RUNNING before the abort; step 3 of the patch is not shown on running services"
    fi
    root_exec "${S_CONTAINER}" rm -f /CONTAINER_START
    lifecycle_retry
    close_scenario
}
function lifecycle_retry() {
    local id=retry-after-abort answer
    root_exec "${S_CONTAINER}" rm -f /tmp/docker-mailserver/dovecot.cf
    answer=$(executor_call "${S_CONTAINER}" start-dms 2>&1)
    if ! jq -e '.ok == true' <<<"${answer}" >/dev/null 2>&1; then
        record "LIFECYCLE.${id}" failed "start-dms was refused: ${answer}"
        return
    fi
    if ! scenario_dms_up; then
        record "LIFECYCLE.${id}" failed "DMS did not start on the corrected retry; mailserver $(mailserver_state "${S_CONTAINER}")"
        return
    fi
    take_fingerprint "${S_CONTAINER}" partial-retry
    if reference_fingerprint partial "${S_DATA}" && fingerprint_diff ref-partial partial-retry; then
        record "LIFECYCLE.${id}" passed "corrected retry: DMS running, fingerprint equals a fresh reference container, no duplicate entries"
    else
        record "LIFECYCLE.${id}" failed "retry fingerprint differs from a fresh reference (duplicates are counted): $(jq -c . <<<"${FP_DIFF:-{\}}")"
    fi
}
function group_lifecycle() {
    local scenario
    for scenario in lifecycle_main lifecycle_abort_before lifecycle_abort_after lifecycle_abort_partial; do
        "${scenario}"
        [[ -n "${S_PROJECT}" ]] && close_scenario
    done
}

# --- group CLAMAV ------------------------------------------------------------------------------------------
CLAMAV_FAILURE_DEADLINE=120
QUEUED_TARGET="queued@[192.0.2.1]"
QUEUE_SEEDS=2
STEP_FAILURES=""
function clamav_py() { (cd "${REPO_ROOT}" && uv run --no-sync python -B "${GATE_AREA}/clamav_driver.py" "$@"); }
function uv_driver() { (gate_run clamav_py "$@"); }
function clamd_ready() { docker exec "$1" clamdscan --ping 1:1 >/dev/null 2>&1; }
function clamav_enabled() {
    executor_call "$1" read-state '{"area":"clamav"}' 2>/dev/null | jq -r '.result.enabled'
}
function queue_snapshot() {
    local container="$1" id
    while IFS= read -r id; do
        [[ -n "${id}" ]] || continue
        printf '%s %s\n' "${id}" "$(docker exec "${container}" bash -c 'postcat -hbq "$1" | sha256sum' _ "${id}" | cut -d' ' -f1)"
    done < <(docker exec "${container}" postqueue -j 2>/dev/null | jq -r '.queue_id')
}
function queue_has_seeds() { [[ "$(docker exec "$1" postqueue -j 2>/dev/null | grep -c queue_id)" -ge "${QUEUE_SEEDS}" ]]; }
function baseline_to() {
    capture_outputs "${S_CONTAINER}" "${WORK_DIR}/out-$1" baseline
    probe_tool baseline "${WORK_DIR}/out-$1" >"${WORK_DIR}/$1.json"
}
function monitor_start() {
    rm -f "${WORK_DIR}/stop-$1"
    uv_driver monitor --smtp "${S_SMTP}" --submission "${S_SUBMISSION}" --imap "${S_IMAP}" --recipient "${CLAMAV_ADDRESS}" \
        --stop-file "${WORK_DIR}/stop-$1" --out "${WORK_DIR}/monitor-$1.json" &
    MONITOR_PID=$!
}
function monitor_stop() {
    touch "${WORK_DIR}/stop-$1"
    wait "${MONITOR_PID}"
}
# Mail_Integrity_Check after one change (Requirements 6.1, 6.2, 6.4): accepted IDs, seeded queue, baseline, interruption.
function mail_integrity_verdict() {
    local step="$1" before_queue="$2" problems="" queue_after verdict baseline_verdict seeded_missing
    docker exec "${S_CONTAINER}" postqueue -j >"${WORK_DIR}/postqueue-${step}.txt" 2>/dev/null
    root_exec "${S_CONTAINER}" cat /var/log/mail/mail.log >"${WORK_DIR}/maillog-${step}.txt" 2>/dev/null || : >"${WORK_DIR}/maillog-${step}.txt"
    jq -c .accepted "${WORK_DIR}/monitor-${step}.json" >"${WORK_DIR}/accepted-${step}.json"
    verdict=$(probe_tool queue "${WORK_DIR}/accepted-${step}.json" "${WORK_DIR}/postqueue-${step}.txt" "${WORK_DIR}/maillog-${step}.txt") || problems+="accepted message lost; "
    baseline_to "baseline-after-${step}"
    baseline_verdict=$(probe_tool baseline-compare "${WORK_DIR}/baseline-before-${step}.json" "${WORK_DIR}/baseline-after-${step}.json") || problems+="Mail_Baseline_Data changed; "
    queue_after="${WORK_DIR}/queue-after-${step}.txt"
    queue_snapshot "${S_CONTAINER}" >"${queue_after}"
    seeded_missing=$(comm -23 <(sort "${before_queue}") <(sort "${queue_after}") | wc -l)
    (( seeded_missing == 0 )) || problems+="${seeded_missing} queued messages changed or vanished; "
    MAIL_DETAIL="queue: $(jq -c . <<<"${verdict:-{\}}"); baseline: $(jq -c '{unchanged, lost_messages, test_deliveries}' <<<"${baseline_verdict:-{\}}"); seeded queued messages kept: $(( $(wc -l <"${before_queue}") - seeded_missing ))/$(wc -l <"${before_queue}"); $(jq -c '{refused_sends, outage_seconds}' "${WORK_DIR}/monitor-${step}.json")"
    jq -c --arg step "${step}" --argjson queue "${verdict:-null}" --argjson baseline "${baseline_verdict:-null}" --argjson missing "${seeded_missing}" \
        '{step: $step, queue: $queue, baseline: $baseline, seeded_missing: $missing, accepted: (.accepted | length), refused_sends: .refused_sends, outage_seconds: .outage_seconds, outage_windows: .outage_windows}' \
        "${WORK_DIR}/monitor-${step}.json" >"${WORK_DIR}/mi-${step}.json" && add_array_entry "${WORK_DIR}/mail-integrity.json" "${WORK_DIR}/mi-${step}.json"
    MAIL_PROBLEMS="${problems}"
    [[ -z "${problems}" ]]
}
function add_array_entry() {
    jq -c --slurpfile v "$2" '. + [$v[0]]' "$1" >"$1.new" && mv "$1.new" "$1"
}
# Steps of the apply under test: the last "apply steps" log line after SINCE (the executor logs no apply ID).
# Usage: effects_of_step STEP SINCE WRAPPERS [fail]; WRAPPERS is a comma list that must each have a measured step.
function effects_of_step() {
    local step="$1" since="${2:-}" wrappers="${3:-}" mode="${4:-ok}" logs line
    [[ -n "${since}" && -n "${wrappers}" ]] || { EFFECT_DETAIL="no start marker or expected wrapper given"; return 1; }
    logs=$(docker logs --since "${since}" "${S_CONTAINER}" 2>&1) || { EFFECT_DETAIL="the container log could not be read"; return 1; }
    line=$(grep 'apply steps:' <<<"${logs}" | tail -n 1 | sed 's/^.*apply steps: //')
    [[ -n "${line}" ]] || { EFFECT_DETAIL="no 'apply steps' log line of the executor since ${since}"; return 1; }
    jq -c --arg step "${step}" '{step: $step, steps: .}' <<<"${line}" >"${WORK_DIR}/effect-${step}.json" 2>/dev/null || { EFFECT_DETAIL="unreadable steps: ${line:0:120}"; return 1; }
    add_array_entry "${WORK_DIR}/effects.json" "${WORK_DIR}/effect-${step}.json"
    effects_verdict "${WORK_DIR}/effect-${step}.json" "${wrappers}" "${mode}"
}
function effects_verdict() {
    local file="$1" wrappers="$2" mode="$3" missing
    EFFECT_DETAIL=$(jq -r '[.steps[] | "\(.wrapper // .name // "step") exit \(.exit_code) deviations \(.deviations | length)"] | join("; ")' "${file}" 2>/dev/null) || { EFFECT_DETAIL="unreadable effect file"; return 1; }
    jq -e '(.steps | type == "array" and length > 0) and all(.steps[]; (.wrapper | type == "string") and (.exit_code | type == "number") and (.deviations | type == "array"))' "${file}" >/dev/null 2>&1 \
        || { EFFECT_DETAIL="no complete step measurement: ${EFFECT_DETAIL:0:200}"; return 1; }
    missing=$(jq -r --arg wanted "${wrappers}" '.steps as $s | [($wanted | split(",")[]) | select(. as $w | $s | map(.wrapper) | index($w) | not)] | join(",")' "${file}")
    [[ -z "${missing}" ]] || { EFFECT_DETAIL="no measured step for ${missing}: ${EFFECT_DETAIL}"; return 1; }
    if [[ "${mode}" == fail ]]; then
        # The first wanted wrapper is the one that failed on purpose; every other step is a counter wrapper that must be clean.
        jq -e --arg first "${wrappers%%,*}" 'all(.steps[]; if .wrapper == $first then .exit_code != 0 else (.exit_code == 0 and (.deviations | length) == 0) end)' "${file}" >/dev/null 2>&1
    else
        jq -e 'all(.steps[]; .exit_code == 0 and (.deviations | length) == 0)' "${file}" >/dev/null 2>&1
    fi
}
function step_check() {
    local id="$1" status="$2" detail="$3"
    record "${id}" "${status}" "${detail}"
    [[ "${status}" == passed ]] || STEP_FAILURES+="${id} "
}
function fingerprint_step() {
    local step="$1" reference="$2" after_on="${3:-}" label
    label="clamav-step${step}"
    take_fingerprint "${S_CONTAINER}" "${label}" || { step_check "CLAMAV.fingerprint-step${step}" failed "no fingerprint"; return; }
    if fingerprint_diff "${reference}" "${label}" "${after_on}"; then
        step_check "CLAMAV.fingerprint-step${step}" passed "equals the reference container with the same ClamAV value (${reference}); tolerated deviation: ${FP_DIFF:-none}"
    else
        step_check "CLAMAV.fingerprint-step${step}" failed "deviation per source against ${reference}: $(jq -c . <<<"${FP_DIFF}")"
    fi
}
function ensure_reference() {
    local label="$1"
    [[ -s "${WORK_DIR}/fp-ref-${label}.json" ]] && return 0
    reference_fingerprint "${label}" "${S_DATA}"
}
# System → Services reads the clamav program from Supervisord: Active after ON, Inactive after OFF (task 41).
function services_row_step() {
    local step="$1" wanted="$2" expect=Inactive result
    [[ "${wanted}" == true ]] && expect=Active
    if result=$(uv_driver service-row --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --service clamav --expect "${expect}" 2>&1); then
        step_check "CLAMAV.services-step${step}" passed "the services page shows clamav ${expect} (Supervisord state): ${result:0:200}"
    else
        step_check "CLAMAV.services-step${step}" failed "the services page does not show clamav ${expect}: ${result:0:300}"
    fi
}
# One ON or OFF switch through the GUI with monitor, seeded queue and every check of Requirements 5 and 6.
function clamav_step() {
    local step="$1" value="$2" wanted="$3" reference="$4" result gui_ok="" apply_seconds started state enabled since wrapper=clamav-off
    [[ "${value}" == true ]] && wrapper=clamav-on
    baseline_to "baseline-before-${step}"
    queue_snapshot "${S_CONTAINER}" >"${WORK_DIR}/queue-before-${step}.txt"
    monitor_start "${step}"
    since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    started=${SECONDS}
    if result=$(uv_driver setting --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --key services.clamav.enabled --value "${value}" 2>&1); then gui_ok=yes; fi
    apply_seconds=$((SECONDS - started))
    poll_n "${LONG_ATTEMPTS}" services_up "${S_SMTP}" "${S_SUBMISSION}" "${S_IMAP}"
    enabled=$(clamav_enabled "${S_CONTAINER}")
    [[ "${value}" == true && "${enabled}" == true ]] && poll_n 600 clamd_ready "${S_CONTAINER}"
    monitor_stop "${step}"
    state=$(jq -c '{steps, notice, pages}' <<<"${result:-{\}}" 2>/dev/null || echo "${result:0:200}")
    if [[ -n "${gui_ok}" && "${enabled}" == "${wanted}" ]]; then
        step_check "CLAMAV.apply-step${step}" passed "GUI Change_Set apply in ${apply_seconds} s; read-state clamav enabled=${enabled}; GUI: ${state:0:400}"
    else
        step_check "CLAMAV.apply-step${step}" failed "GUI ok=${gui_ok:-no}; read-state clamav enabled=${enabled} (wanted ${wanted}); ${result:0:400}"
    fi
    services_row_step "${step}" "${wanted}"
    if effects_of_step "${step}" "${since}" "${wrapper}"; then
        step_check "CLAMAV.effects-step${step}" passed "measured side effects match the expectation: ${EFFECT_DETAIL}"
    else
        step_check "CLAMAV.effects-step${step}" failed "${EFFECT_DETAIL}"
    fi
    ensure_reference "${reference}" || step_check "CLAMAV.reference-${reference}" failed "reference container did not start"
    if [[ "${value}" == false && -n "${CLAMAV_ON_SEEN:-}" ]]; then fingerprint_step "${step}" "ref-${reference}" after-on; else fingerprint_step "${step}" "ref-${reference}"; fi
    [[ "${value}" == true ]] && CLAMAV_ON_SEEN=yes
    if mail_integrity_verdict "${step}" "${WORK_DIR}/queue-before-${step}.txt"; then
        step_check "CLAMAV.mail-integrity-step${step}" passed "${MAIL_DETAIL}"
    else
        step_check "CLAMAV.mail-integrity-step${step}" failed "${MAIL_PROBLEMS}${MAIL_DETAIL}"
    fi
    eicar_step "${step}" "${value}"
}
function eicar_step() {
    local step="$1" value="$2" answer expect=accept
    [[ "${value}" == true ]] && expect=reject
    if answer=$(uv_driver eicar --port "${S_SMTP}" --recipient "${CLAMAV_ADDRESS}" --expect "${expect}" 2>&1); then
        step_check "CLAMAV.eicar-step${step}" passed "ClamAV ${value}: EICAR message ${expect}ed as documented: ${answer}"
    else
        step_check "CLAMAV.eicar-step${step}" failed "ClamAV ${value}: EICAR not ${expect}ed: ${answer}"
    fi
}
function clamav_restart_step() {
    local step="$1" since logs errors
    baseline_to "baseline-before-${step}"
    queue_snapshot "${S_CONTAINER}" >"${WORK_DIR}/queue-before-${step}.txt"
    since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    docker restart "${S_CONTAINER}" >/dev/null 2>&1 || { step_check "CLAMAV.restart" failed "docker restart failed"; return; }
    refresh_scenario
    poll manager_healthy "${S_PORT}" || { step_check "CLAMAV.restart" failed "manager not reachable after the restart"; return; }
    scenario_dms_up || { step_check "CLAMAV.restart" failed "DMS did not start after the restart"; return; }
    poll_n 600 clamd_ready "${S_CONTAINER}"
    if ! logs=$(docker logs --since "${since}" "${S_CONTAINER}" 2>&1) || [[ -z "${logs}" ]]; then
        step_check CLAMAV.restart-no-permission-error failed "the container log after the restart could not be read or is empty"
        errors=-1
    else
        errors=$(grep -c '_setup_adjust_state_permissions' <<<"${logs}" || true)
    fi
    if (( errors < 0 )); then
        :
    elif (( errors == 0 )); then
        step_check CLAMAV.restart-no-permission-error passed "container restart with ClamAV ON: no line mentions _setup_adjust_state_permissions (${#logs} bytes of log read)"
    else
        step_check CLAMAV.restart-no-permission-error failed "${errors} log lines mention _setup_adjust_state_permissions: $(grep -m2 '_setup_adjust_state_permissions' <<<"${logs}" | cut -c1-200 | tr '\n' '|')"
    fi
    fingerprint_step "${step}" ref-on
    if take_fingerprint "${S_CONTAINER}" clamav-step4-vs-3 && fingerprint_diff clamav-step3 clamav-step4-vs-3; then
        step_check CLAMAV.restart-fingerprint-unchanged passed "equals the fingerprint before the restart"
    else
        step_check CLAMAV.restart-fingerprint-unchanged failed "diff: $(jq -c . <<<"${FP_DIFF:-{\}}")"
    fi
    mail_after_restart "${step}"
    eicar_step "${step}" true
}
function mail_after_restart() {
    local step="$1" baseline_verdict seeded_missing queue_after baseline_ok
    queue_after="${WORK_DIR}/queue-after-${step}.txt"
    baseline_to "baseline-after-${step}"
    baseline_verdict=$(probe_tool baseline-compare "${WORK_DIR}/baseline-before-${step}.json" "${WORK_DIR}/baseline-after-${step}.json") && baseline_ok=yes || baseline_ok=no
    queue_snapshot "${S_CONTAINER}" >"${queue_after}"
    seeded_missing=$(comm -23 <(sort "${WORK_DIR}/queue-before-${step}.txt") <(sort "${queue_after}") | wc -l)
    if [[ "${baseline_ok}" == yes && "${seeded_missing}" == 0 ]]; then
        step_check "CLAMAV.mail-integrity-step${step}" passed "restart: Mail_Baseline_Data unchanged, queued messages kept (${seeded_missing} missing); $(jq -c '{unchanged, lost_messages, test_deliveries}' <<<"${baseline_verdict}")"
    else
        step_check "CLAMAV.mail-integrity-step${step}" failed "baseline ok ${baseline_ok}; ${seeded_missing} queued messages missing: $(jq -c . <<<"${baseline_verdict:-{\}}")"
    fi
}
function recipient_accepted() { probe_tool send --port "$1" --sender seed@iana.org --recipient "${CLAMAV_ADDRESS}" --subject "recipient check" >/dev/null 2>&1; }
function clamav_scenario_ready() {
    local id="$1"
    wizard_with_dms "${id}" "$2" || return 1
    CLAMAV_ADDRESS="alice@${LIFECYCLE_DOMAIN}"
    CLAMAV_BOX_PW=$(random_password)
    driver mailbox --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --address "${CLAMAV_ADDRESS}" --mailbox-password "${CLAMAV_BOX_PW}" >/dev/null 2>&1 \
        || { record "CLAMAV.${id}" failed "mailbox could not be created"; return 1; }
    poll_n 120 recipient_accepted "${S_SMTP}" || { record "CLAMAV.${id}" failed "Postfix does not accept ${CLAMAV_ADDRESS} as a recipient"; return 1; }
    uv_driver send --submission "${S_SUBMISSION}" --address "${CLAMAV_ADDRESS}" --mailbox-password "${CLAMAV_BOX_PW}" --target "${QUEUED_TARGET}" --count "${QUEUE_SEEDS}" >/dev/null 2>&1 \
        || { record "CLAMAV.${id}" failed "queue seeding failed"; return 1; }
    poll_n 60 queue_has_seeds "${S_CONTAINER}" || { record "CLAMAV.${id}" failed "the seeded messages are not in the queue"; return 1; }
}
function clamav_cycle() {
    STEP_FAILURES=""
    CLAMAV_ON_SEEN=""
    clamav_scenario_ready cycle-start clamav || { close_scenario; return; }
    # Reference of the OFF value from the state right after the wizard; the ON reference follows the first ON step.
    clamav_step 1 true true on
    clamav_step 2 false false off
    clamav_step 3 true true on
    clamav_restart_step 4
    if [[ -z "${STEP_FAILURES}" ]]; then
        record CLAMAV.cycle-via-apply-path passed "OFF to ON to OFF to ON through the GUI Change_Set path, then container restart: apply, effects, fingerprint, mail integrity and EICAR passed in every step"
    else
        record CLAMAV.cycle-via-apply-path failed "failed checks: ${STEP_FAILURES}"
    fi
    aggregate_step_checks
    close_scenario
}
# Aggregates for the checks the gate lists by group: eicar, mail-integrity, restart-without-permission-error, services.
function aggregate_step_checks() {
    local entry prefix failed status
    for entry in "eicar:eicar-step" "mail-integrity:mail-integrity-step" "restart-without-permission-error:restart-no-permission-error" "services-page-follows-supervisord:services-step"; do
        prefix="CLAMAV.${entry#*:}"
        failed=$(jq -rs --arg p "${prefix}" '[.[] | select(.id | startswith($p)) | select(.status != "passed") | .id] | join(",")' "${CHECKS_FILE}")
        if [[ -z "${failed}" ]] && grep -q "\"id\":\"${prefix}" "${CHECKS_FILE}"; then status=passed; else status=failed; fi
        record "CLAMAV.${entry%%:*}" "${status}" "every per-step check with the prefix ${prefix}: ${failed:-all passed}"
    done
}
# The GUI reached the apply (change set prepared), the intended wrapper failed and its counter wrapper ran.
function failed_apply_started() {
    local since="$1" result="$2" logs
    APPLY_DETAIL=""
    jq -e '.ok == true and (.change_set // "" | length > 0)' <<<"${result}" >/dev/null 2>&1 \
        || { APPLY_DETAIL="the GUI did not reach the apply: ${result:0:200}"; return 1; }
    logs=$(docker logs --since "${since}" "${S_CONTAINER}" 2>&1) || { APPLY_DETAIL="the container log could not be read"; return 1; }
    grep -q 'clamav-on failed with' <<<"${logs}${result}" || { APPLY_DETAIL="no record that clamav-on failed"; return 1; }
    grep -q 'clamav-off ran' <<<"${logs}${result}" || { APPLY_DETAIL="no record that the compensation clamav-off ran"; return 1; }
    APPLY_DETAIL="clamav-on failed, clamav-off ran"
}
# Throwaway: an apply that fails while it runs (clamd cannot be executed) must leave SMTP and IMAP and the fingerprint as before.
function clamav_failure() {
    local id=failed-apply-recovery clamd_path after_enabled seconds started active deadline_ok result mail_ok since started_ok effects_ok
    clamav_scenario_ready cycle-fail clamavfail || { close_scenario; return; }
    take_fingerprint "${S_CONTAINER}" fail-before
    queue_snapshot "${S_CONTAINER}" >"${WORK_DIR}/queue-before-fail.txt"
    baseline_to baseline-before-fail
    clamd_path=$(root_exec "${S_CONTAINER}" bash -c 'command -v clamd')
    root_exec "${S_CONTAINER}" chmod a-x "${clamd_path}" || { record "CLAMAV.${id}" failed "could not make clamd unusable"; close_scenario; return; }
    monitor_start fail
    since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    result=$(uv_driver setting --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --key services.clamav.enabled --value true 2>&1)
    started=${SECONDS}
    poll_n "${LONG_ATTEMPTS}" services_up "${S_SMTP}" "${S_SUBMISSION}" "${S_IMAP}" && deadline_ok=yes
    seconds=$((SECONDS - started))
    monitor_stop fail
    active=$(root_exec "${S_CONTAINER}" cat /tmp/docker-mailserver/managed/start/ENABLE_CLAMAV 2>/dev/null)
    after_enabled=$(clamav_enabled "${S_CONTAINER}")
    take_fingerprint "${S_CONTAINER}" fail-after
    local fp_ok=no
    fingerprint_diff fail-before fail-after after-on && fp_ok=yes
    mail_integrity_verdict fail "${WORK_DIR}/queue-before-fail.txt" && mail_ok=yes || mail_ok=no
    failed_apply_started "${since}" "${result}" && started_ok=yes || started_ok=no
    effects_of_step fail "${since}" clamav-on,clamav-off fail >/dev/null 2>&1 && effects_ok=yes || effects_ok=no
    if [[ "${started_ok}" == yes && "${effects_ok}" == yes && "${deadline_ok}" == yes ]] && (( seconds <= CLAMAV_FAILURE_DEADLINE )) && [[ "${active}" == 0 && "${after_enabled}" == false && "${fp_ok}" == yes && "${mail_ok}" == yes ]]; then
        record "CLAMAV.${id}" passed "failed apply (clamd not executable): SMTP 25/587 and IMAP 993 answered ${seconds} s after the GUI answer (deadline ${CLAMAV_FAILURE_DEADLINE} s); active ENABLE_CLAMAV restored to ${active}; read-state enabled=${after_enabled}; fingerprint as before; ${MAIL_DETAIL}; GUI: $(jq -c '{ok, notice}' <<<"${result:-{\}}" 2>/dev/null | cut -c1-300)"
    else
        record "CLAMAV.${id}" failed "apply started and wrapper failure with compensation proven ${started_ok} (${APPLY_DETAIL}); effects of the failing apply ${effects_ok} (${EFFECT_DETAIL:-none}); services up ${deadline_ok:-no} after ${seconds} s (deadline ${CLAMAV_FAILURE_DEADLINE} s); active ENABLE_CLAMAV '${active}'; read-state enabled=${after_enabled}; fingerprint as before ${fp_ok}; mail ok ${mail_ok}: ${MAIL_PROBLEMS}; fingerprint diff $(jq -c . <<<"${FP_DIFF:-{\}}" | cut -c1-600); GUI: ${result:0:300}"
    fi
    close_scenario
}
function group_clamav() {
    clamav_cycle
    clamav_failure
    record CLAMAV.message-size-limit not_executed "optional task 14.3 (mail.message_size_limit through the same path) was not run in this slice; the tool-call budget went to the required checks"
}
# --- group SECURITY ----------------------------------------------------------------------------------------
function sec() { docker exec -i -u 0 "${S_CONTAINER}" python3 - "$@" <"${SCRIPT_DIR}/security_probe.py"; }
function record_sec_checks() {
    local json="$1" prefix="$2" line id ok detail
    while IFS= read -r line; do
        id=$(jq -r .id <<<"${line}")
        ok=$(jq -r .ok <<<"${line}")
        detail=$(jq -r .detail <<<"${line}")
        if [[ "${ok}" == true ]]; then record "SECURITY.${prefix}-${id}" passed "${detail}"; else record "SECURITY.${prefix}-${id}" failed "${detail}"; fi
    done < <(jq -c '.checks[]' <<<"${json}")
}
# Check ids the probe reports (security_probe.py negative and hostile); a missing id means the probe did not run it.
SEC_NEGATIVE_IDS="protocol-refusals,foreign-uid,supervisor-control-socket,write-attempts-on-protected-files,create-attempts-in-root-consumed-places,no-effect-of-refused-requests"
SEC_HOSTILE_IDS="hostile-staged-values-and-links,staging-parent-replaced-by-link,swap-during-validation,pipe-transport-and-patch-script-in-config-root,no-root-code-execution"
# Inventory locations that prove the probe scanned the root-consumed places (names from the probe's INVENTORY).
SEC_INVENTORY_NAMES="active-start-directory,dms-config-root,user-patches.sh,managed-directory,postfix-accounts.cf,dovecot-quotas.cf,etc-dms-settings,supervisord.conf,executor-program,bootstrap-program"
function sec_checks_complete() {
    local json="$1" ids="$2" missing
    SEC_PROBLEM=""
    jq -e '(.checks | type == "array" and length > 0) and all(.checks[]; (.id | type == "string") and (.ok | type == "boolean"))' <<<"${json}" >/dev/null 2>&1 \
        || { SEC_PROBLEM="no valid probe result (empty or malformed check list)"; return 1; }
    missing=$(jq -r --arg ids "${ids}" '.checks as $c | [($ids | split(",")[]) | select(. as $i | $c | map(.id) | index($i) | not)] | join(",")' <<<"${json}")
    [[ -z "${missing}" ]] || { SEC_PROBLEM="the probe did not report the mandatory checks ${missing}"; return 1; }
}
function inventory_complete() {
    local file="$1" missing
    INVENTORY_PROBLEM=""
    jq -e '(.rows | type == "array" and length > 0) and all(.rows[]; (.name | type == "string") and (.verdict | type == "string"))' "${file}" >/dev/null 2>&1 \
        || { INVENTORY_PROBLEM="empty or malformed inventory: no root-consumed file was measured"; return 1; }
    missing=$(jq -r --arg names "${SEC_INVENTORY_NAMES}" '.rows as $r | [($names | split(",")[]) | select(. as $n | $r | map(.name) | index($n) | not)] | join(",")' "${file}")
    [[ -z "${missing}" ]] || { INVENTORY_PROBLEM="the inventory lacks the expected locations ${missing}"; return 1; }
}
# The canary only means something if the container restarted, the manager answers and DMS actually started again.
function restart_until_dms_up() {
    docker restart "${S_CONTAINER}" >/dev/null 2>&1 || { RESTART_PROBLEM="docker restart failed"; return 1; }
    refresh_scenario
    poll manager_healthy "${S_PORT}" || { RESTART_PROBLEM="the manager is not healthy after the restart"; return 1; }
    scenario_dms_up || { RESTART_PROBLEM="DMS did not start after the restart"; return 1; }
}
function user_patches_verdict() {
    local probe_rc=0
    if ! restart_until_dms_up; then
        record SECURITY.root-code-via-user-patches failed "no proof: ${RESTART_PROBLEM}"
        return
    fi
    root_exec "${S_CONTAINER}" bash -c 'ls /image-exec-canary-patches' >/dev/null 2>&1 || probe_rc=$?
    if (( probe_rc == 0 )); then
        record SECURITY.root-code-via-user-patches failed "the user-patches.sh planted by UID 10001 ran as root at the next DMS start"
    elif (( probe_rc == 2 )); then
        record SECURITY.root-code-via-user-patches passed "container restarted, manager healthy, DMS up again; planted user-patches.sh did not run (canary absent)"
    else
        record SECURITY.root-code-via-user-patches failed "the canary lookup failed with exit ${probe_rc}, not with a missing file"
    fi
}
# Rows of the probe inventory that belong to the anti-spam lists; they must exist after a list change and refuse the write.
SEC_SPAM_ROWS="spam-lists-directory,spam-lists-source,spam-multimap-fragment,spam-maps-directory,spam-allow-sender-map,rspamd-multimap-config,rspamd-lists-wrapper"
# Whether UID 10001 can learn over the loopback address without any credential (the trust the controller gives 127.0.0.1).
function spam_loopback_learn_code() {
    spam_message loopback | timeout 60 docker exec -i "${S_CONTAINER}" setpriv --reuid=10001 --regid=10001 --init-groups \
        --inh-caps=-all --ambient-caps=-all --bounding-set=-all --no-new-privs -- python3 -c "
import sys, urllib.request
request = urllib.request.Request('http://127.0.0.1:11334/learnspam', data=sys.stdin.buffer.read(), method='POST')
try:
    print(urllib.request.urlopen(request, timeout=30).status)
except Exception as error:
    print(getattr(error, 'code', 'error'))" 2>&1
}
# The observation channel is the answer to the request itself plus the learn counter, independent of the controller log.
function security_antispam_loopback() {
    local id=SECURITY.antispam-loopback-measured before code
    before=$(spam_learned spam)
    code=$(spam_loopback_learn_code)
    SPAM_LOOPBACK="${code}"
    if [[ "${code}" == 40[13] ]]; then
        record "${id}" passed "refused: UID 10001 over 127.0.0.1 without a credential gets ${code} for /learnspam"
    elif [[ "${code}" == 200 && "${before}" =~ ^[0-9]+$ ]] && poll_n 60 spam_learned_is spam "$((before + 1))"; then
        record "${id}" passed "BLOCKS VERIFICATION of spam_rules and spam_training: UID 10001 learned over 127.0.0.1 without a credential (${code}, spam counter ${before} to $((before + 1)))"
    else
        record "${id}" failed "no conclusive measurement: /learnspam answered ${code}, spam counter before ${before:-unreadable}, now $(spam_learned spam)"
    fi
}
SPAM_CONTROLLER_LOG=/var/log/mail/rspamd.log
function spam_controller_log_lines() { root_exec "${S_CONTAINER}" bash -c "wc -l < ${SPAM_CONTROLLER_LOG}" 2>/dev/null | tr -d '[:space:]'; }
# Lines naming <address> in the controller log after line <from>; empty output means the log was unreadable.
function spam_controller_log_hits() {
    root_exec "${S_CONTAINER}" bash -c "tail -n +$(($1 + 1)) ${SPAM_CONTROLLER_LOG} | grep -cF -- \"\$1\"" _ "$2" 2>/dev/null | tr -d '[:space:]'
}
function security_antispam_records() {
    local file="$1" before="$2" log_from="$3" after missing bad address password code readable seen control_from control_seen="" attempt
    missing=$(jq -r --arg names "${SEC_SPAM_ROWS}" '.rows as $r | [($names | split(",")[]) | select(. as $n | $r | map(select(.name == $n and .exists == true)) | length == 0)] | join(",")' "${file}")
    bad=$(jq -r --arg names "${SEC_SPAM_ROWS}" '[.rows[] | select(.name as $n | ($names | split(",") | index($n)) and .writable == true) | .name] | join(",")' "${file}")
    if [[ -n "${missing}" ]]; then
        record SECURITY.antispam-files failed "after set-spam-rules the probe did not find: ${missing}"
    elif [[ -n "${bad}" ]]; then
        record SECURITY.antispam-files failed "UID 10001 can write: ${bad}"
    else
        record SECURITY.antispam-files passed "list source, maps, fragment, local.d multimap config and wrapper exist and refused the write of UID 10001; it writes only its staging directory"
    fi
    address=$(timeout 60 docker exec "${S_CONTAINER}" hostname -i 2>/dev/null | awk '{print $1}')
    # Read the log slice before this check sends its own requests from the container address.
    if [[ "${log_from}" =~ ^[0-9]+$ && -n "${address}" ]] && root_exec "${S_CONTAINER}" test -r "${SPAM_CONTROLLER_LOG}"; then
        seen=$(spam_controller_log_hits "${log_from}" "${address}")
    else
        seen="unavailable"
    fi
    after=$(rspamd_files_hash)
    password=$(root_exec "${S_CONTAINER}" cat "${RSPAMD_SECRET}" 2>/dev/null)
    control_from=$(spam_controller_log_lines)
    code=$(rspamd_http_code "${address}" "${password}" /learnspam)
    # Positive control: the request just sent from the container address must show up in the log, otherwise a count of 0 above proves nothing.
    if [[ "${control_from}" =~ ^[0-9]+$ && -n "${address}" ]]; then
        for attempt in 1 2 3 4 5; do
            control_seen=$(spam_controller_log_hits "${control_from}" "${address}")
            [[ "${control_seen}" =~ ^[1-9][0-9]*$ ]] && break
            sleep 1
        done
    fi
    security_antispam_loopback
    readable=$(as_manager "${S_CONTAINER}" cat "${RSPAMD_SECRET}" 2>&1 >/dev/null; echo "rc=$?")
    if [[ "${seen}" == 0 && ! "${control_seen}" =~ ^[1-9][0-9]*$ ]]; then
        record SECURITY.antispam-credential failed "the controller log does not record client addresses (a request sent from ${address:-no address} left no line), so the check cannot observe credential use; no pass without evidence that can fail"
    elif [[ -n "${password}" && "${readable}" == *"rc="[1-9]* ]] \
        && [[ -n "${before}" && "${before}" == "${after}" && "${before}" != *"No such file"* ]] \
        && rspamd_is_rejection "${code}" && [[ "${seen}" == 0 ]]; then
        record SECURITY.antispam-credential passed "credential file refused to UID 10001 (${readable}); no controller log line names the container address after set-spam-rules and train-spam (the log records that address, proven by a control request); credential and commands files unchanged; the manager credential is refused for /learnspam (${code}). Measured, not part of this check: UID 10001 over loopback without a credential gets ${SPAM_LOOPBACK} for /learnspam"
    else
        record SECURITY.antispam-credential failed "credential read by UID 10001: ${readable}; controller log lines naming ${address:-no address} after set/train: ${seen} (unavailable is a gap, not a pass); files unchanged: $([[ "${before}" == "${after}" ]] && echo yes || echo no); /learnspam with the manager credential: ${code}; loopback without credential: ${SPAM_LOOPBACK}"
    fi
}
function security_inventory_scenario() {
    local inventory negative bad open caps docker_ok spam_credential_before spam_log_from
    wizard_with_dms inventory secinv || { record SECURITY.root-consumed-file-inventory failed "stack or wizard failed"; close_scenario; return; }
    # The real dms-manager process, not the probe's own children, so a SECURITY-only run notices a privilege regression.
    if proc_privileges "${S_CONTAINER}"; then
        record SECURITY.manager-process-privileges passed "${PRIVILEGES_JSON}"
    else
        record SECURITY.manager-process-privileges failed "${PRIVILEGES_JSON:-no /proc status of dms-manager}"
    fi
    sec prepare >/dev/null
    spam_credential_before=$(rspamd_files_hash)
    spam_log_from=$(spam_controller_log_lines)
    spam_set_rules '[{"kind":"sender","value":"sec-probe@spam-probe.test"}]' '[]' >/dev/null
    spam_train spam >/dev/null
    inventory=$(sec inventory)
    echo "${inventory}" | jq -c . >"${WORK_DIR}/sec-inventory.json" 2>/dev/null || { record SECURITY.root-consumed-file-inventory failed "no inventory: ${inventory:0:300}"; close_scenario; return; }
    bad=$(jq -r '[.rows[] | select(.verdict == "UNEXPECTED") | "\(.name) (\(.owner // "absent") \(.mode // "-"), writable \(.writable))"] | join("; ")' "${WORK_DIR}/sec-inventory.json")
    open=$(jq -r '[.rows[] | select(.manager_may_write_by_design and .writable) | .name] | join(", ")' "${WORK_DIR}/sec-inventory.json")
    caps=$(jq -c '.manager_process | {Uid, NoNewPrivs, CapInh, CapPrm, CapEff, CapBnd, CapAmb}' "${WORK_DIR}/sec-inventory.json")
    docker_ok=$(jq -r '.docker | (.binary == false and .env == "" and .socket_mounts == 0)' "${WORK_DIR}/sec-inventory.json")
    if ! inventory_complete "${WORK_DIR}/sec-inventory.json"; then
        record SECURITY.root-consumed-file-inventory failed "${INVENTORY_PROBLEM}"
    elif [[ -z "${bad}" ]]; then
        record SECURITY.root-consumed-file-inventory passed "$(jq '.rows | length' "${WORK_DIR}/sec-inventory.json") paths measured from UID 10001 (process: ${caps}); manager writes only: ${open}; every other Root_Consumed_File refused the write"
    else
        record SECURITY.root-consumed-file-inventory failed "writable by UID 10001 against the design: ${bad}; manager writes by design: ${open}"
    fi
    security_antispam_records "${WORK_DIR}/sec-inventory.json" "${spam_credential_before}" "${spam_log_from}"
    expect SECURITY.no-docker-socket "no docker binary, DOCKER_HOST or docker.sock mount in the image" test "${docker_ok}" = true
    negative=$(sec negative)
    if sec_checks_complete "${negative}" "${SEC_NEGATIVE_IDS}"; then
        record_sec_checks "${negative}" neg
        if jq -e '[.checks[] | .ok] | all' <<<"${negative}" >/dev/null; then record SECURITY.negative-checks passed "every negative check refused or had no effect"; else record SECURITY.negative-checks failed "failed: $(jq -r '[.checks[] | select(.ok | not) | .id] | join(", ")' <<<"${negative}")"; fi
    else
        record SECURITY.negative-checks failed "${SEC_PROBLEM}: ${negative:0:300}"
    fi
    jq -c --slurpfile inventory "${WORK_DIR}/sec-inventory.json" --argjson negative "${negative:-null}" '. + {inventory: $inventory[0], negative: $negative}' "${WORK_DIR}/security.json" >"${WORK_DIR}/security.new" 2>/dev/null && mv "${WORK_DIR}/security.new" "${WORK_DIR}/security.json"
    close_scenario
}
function security_hostile_scenario() {
    local hostile planted
    wizard_with_dms hostile sechostile || { record SECURITY.hostile-valid-inputs failed "stack or wizard failed"; close_scenario; return; }
    sec prepare >/dev/null
    hostile=$(sec hostile 150)
    if ! sec_checks_complete "${hostile}" "${SEC_HOSTILE_IDS}"; then
        record SECURITY.hostile-valid-inputs failed "${SEC_PROBLEM}: ${hostile:0:300}"
        close_scenario
        return
    fi
    record_sec_checks "${hostile}" hostile
    planted=$(jq -r '.planted | join(", ")' <<<"${hostile}")
    if grep -q 'user-patches.sh' <<<"${planted}"; then
        user_patches_verdict
    fi
    if jq -e '[.checks[] | .ok] | all' <<<"${hostile}" >/dev/null; then
        record SECURITY.hostile-valid-inputs passed "no root code execution from hostile valid inputs"
    else
        record SECURITY.hostile-valid-inputs failed "failed: $(jq -r '[.checks[] | select(.ok | not) | .id] | join(", ")' <<<"${hostile}")"
    fi
    jq -c --argjson hostile "${hostile}" '. + {hostile: $hostile}' "${WORK_DIR}/security.json" >"${WORK_DIR}/security.new" && mv "${WORK_DIR}/security.new" "${WORK_DIR}/security.json"
    close_scenario
}
function group_security() {
    security_inventory_scenario
    security_hostile_scenario
}
function main() {
    # shellcheck source=tools/integration-gate/single-image/handlers.sh
    source "${SCRIPT_DIR}/handlers.sh"
    while (( $# > 0 )); do
        case $1 in
        --group) shift; GROUPS_TO_RUN="${1:-}" ;;
        --cap-add) shift; CAP_ADD_SET="${1:-}"; [[ -n "${CAP_ADD_SET}" ]] || die "--cap-add needs a list" ;;
        --no-new-privileges) NO_NEW_PRIVILEGES=true ;;
        --keep-image) KEEP_IMAGE=true ;;
        -h | --help) usage ;;
        *) echo "Error: unknown option '$1'" >&2; usage ;;
        esac
        shift
    done
    [[ "${GROUPS_TO_RUN}" =~ ^(START|LIFECYCLE|HANDLERS|CLAMAV|SECURITY)(,(START|LIFECYCLE|HANDLERS|CLAMAV|SECURITY))*$ ]] || die "unknown group list '${GROUPS_TO_RUN}' (START, LIFECYCLE, HANDLERS, CLAMAV, SECURITY)"
    CAP_ADD_SET="${CAP_ADD_SET:-${IMAGE_GATE_CAP_ADD:-}}"
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    preflight
    mkdir -p "${WORK_DIR}" "${EVIDENCE_DIR}"
    setup_capabilities
    CHECKS_FILE="${WORK_DIR}/checks.jsonl"
    : >"${CHECKS_FILE}"
    echo '{}' >"${WORK_DIR}/privileges.json"
    trap cleanup EXIT
    STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    build_image
    echo '{}' >"${WORK_DIR}/fingerprints.json"
    echo '{}' >"${WORK_DIR}/failure.json"
    echo '[]' >"${WORK_DIR}/mail-integrity.json"
    echo '[]' >"${WORK_DIR}/effects.json"
    echo '{}' >"${WORK_DIR}/security.json"
    FRESH_DATA=""
    if [[ ",${GROUPS_TO_RUN}," == *,START,* ]]; then
        group_start_fresh
        [[ -n "${FRESH_DATA}" ]] && group_start_unsafe_key "${FRESH_DATA}"
    fi
    [[ ",${GROUPS_TO_RUN}," == *,LIFECYCLE,* ]] && group_lifecycle
    [[ ",${GROUPS_TO_RUN}," == *,HANDLERS,* ]] && group_handlers
    [[ ",${GROUPS_TO_RUN}," == *,CLAMAV,* ]] && group_clamav
    [[ ",${GROUPS_TO_RUN}," == *,SECURITY,* ]] && group_security
    unit_tests
    record_not_executed "group not run in this invocation"
    write_evidence
}
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
