#!/usr/bin/env bash
# Script: run.sh
# Description: Gate script of the single-image spike; builds the spike image and checks it against the real DMS image.
# Start it only through tools/run-limited.sh, never next to a browser run or another Docker-backed run.
DEPENDENCIES=(docker git jq curl tar sha256sum pgrep uv stat awk)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../../.." && pwd)"
SPIKE_AREA="tools/spike/single-image"
GATE_AREA="tools/integration-gate/single-image-spike"
EVIDENCE_DIR="${REPO_ROOT}/.agents/tasks/single-image-spike"
COMPOSE_FILE="${REPO_ROOT}/${SPIKE_AREA}/compose.yml"
# The compared revision (hours.md baseline); the image is built from git archive of it, not from the working tree.
MANAGER_REVISION="${SPIKE_MANAGER_REVISION:-758ba07d68416c74681410a919d9fa946d45294e}"
ALLOWED_PATHS='^(tools/spike/single-image/|tools/integration-gate/single-image-spike/)'
POLL_ATTEMPTS=120
EXPECTED_ZERO_CAPS=0000000000000000
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
WORK_DIR="/tmp/single-image-spike/${RUN_ID}"
IMAGE_TAG=""
KEEP_IMAGE=false
GROUPS_TO_RUN="START"
PROJECTS=()
CHECKS_FILE=""
STARTED_AT=""
function usage() {
    cat <<EOM
Builds the spike image and runs the gate groups against it. Evidence goes to ${EVIDENCE_DIR}/.
usage: tools/run-limited.sh ${GATE_AREA}/run.sh [options]
options:
    --group <START>   Gate group to run (default START; later groups are reported as not executed)
    --keep-image      Keep the built image after the run
    -h|--help         Show this help message
environment:
    SPIKE_BUILD_NO_CACHE  Set to any value for a cold build (build time measurement)
    RELEASE_TOKEN     Token for the private library repository (BuildKit secret); falls back to 'gh auth token'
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
}
function expect() {
    local id="$1" detail="$2"
    shift 2
    if "$@"; then record "${id}" passed "${detail}"; else record "${id}" failed "${detail}"; fi
}
function compose() {
    local project="$1" data="$2"
    shift 2
    SPIKE_IMAGE="${IMAGE_TAG}" SPIKE_DATA="${data}" SPIKE_RUN_ID="${RUN_ID}" \
        docker compose -p "${project}" -f "${COMPOSE_FILE}" "$@"
}
function cleanup() {
    local project
    for project in "${PROJECTS[@]}"; do
        SPIKE_IMAGE="${IMAGE_TAG:-unused}" SPIKE_DATA="${WORK_DIR}/${project}" SPIKE_RUN_ID="${RUN_ID}" \
            docker compose -p "${project}" -f "${COMPOSE_FILE}" down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1
    done
    local leftovers
    leftovers=$(docker ps -aq --filter "label=org.dms-spike.run=${RUN_ID}")
    if [[ -n "${leftovers}" ]]; then
        # shellcheck disable=SC2086 # container ids, one word each
        docker rm -f ${leftovers} >/dev/null 2>&1
    fi
    if [[ "${KEEP_IMAGE}" == false && -n "${IMAGE_TAG}" ]]; then
        docker image rm "${IMAGE_TAG}" >/dev/null 2>&1
    fi
    rm -rf "${WORK_DIR}"
}
function preflight() {
    [[ -n "${DMS_MANAGER_RUN_LIMITED:-}" ]] || die "start this script through tools/run-limited.sh"
    local others
    others=$(docker ps --format '{{.Names}}' | grep -v '^buildx_buildkit' || true)
    [[ -z "${others}" ]] || die "another container is running (${others//$'\n'/, }); Docker-backed runs never overlap"
    if pgrep -f '(^|/)(chrome|chromium|firefox|headless_shell|WebKitWebProcess|playwright)' >/dev/null; then
        die "a browser or Playwright process is running; the gate network would break it"
    fi
    git -C "${REPO_ROOT}" cat-file -e "${MANAGER_REVISION}^{commit}" || die "revision ${MANAGER_REVISION} is unknown"
    # Another claimed session (task 20) may edit app/ meanwhile; the image comes from git archive, so it cannot leak in.
    OUTSIDE_CHANGES=$(git -C "${REPO_ROOT}" status --porcelain --untracked-files=all | cut -c4- | grep -Ev "${ALLOWED_PATHS}" || true)
    [[ -z "${OUTSIDE_CHANGES}" ]] || log "WARNING: changes outside the spike area, recorded in the evidence: ${OUTSIDE_CHANGES//$'\n'/, }"
}
# Content hash of the (uncommitted) spike area; caches and bytecode do not count.
function spike_area_hash() {
    (
        cd "${REPO_ROOT}" || exit 1
        find "${SPIKE_AREA}" "${GATE_AREA}" -type f -not -path '*/__pycache__/*' -not -name '*.pyc' \
            -not -path '*/.pytest_cache/*' -not -path '*/.ruff_cache/*' -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
    )
}
function release_token() {
    if [[ -z "${RELEASE_TOKEN:-}" ]] && command -v gh >/dev/null 2>&1; then
        RELEASE_TOKEN=$(gh auth token 2>/dev/null)
    fi
    [[ -n "${RELEASE_TOKEN:-}" ]] || die "set RELEASE_TOKEN for the private library repository"
    export RELEASE_TOKEN
}
function build_image() {
    local context="${WORK_DIR}/context" dms_image digest area_hash started finished
    mkdir -p "${context}"
    git -C "${REPO_ROOT}" archive "${MANAGER_REVISION}" app pyproject.toml uv.lock .agents/contracts | tar -x -C "${context}"
    mkdir -p "${context}/${SPIKE_AREA}"
    tar -C "${REPO_ROOT}/${SPIKE_AREA}" --exclude=tests --exclude=__pycache__ -c . | tar -x -C "${context}/${SPIKE_AREA}"
    digest=$(jq -r .digest "${context}/app/adapters/dms_release.json")
    dms_image="$(jq -r .image "${context}/app/adapters/dms_release.json")@${digest}"
    DMS_DIGEST="${digest}"
    area_hash=$(spike_area_hash)
    SPIKE_HASH="${area_hash}"
    IMAGE_TAG="single-image-spike:${area_hash:0:12}-${RUN_ID,,}"
    release_token
    started=$(date +%s)
    DOCKER_BUILDKIT=1 docker build --quiet ${SPIKE_BUILD_NO_CACHE:+--no-cache} --file "${context}/${SPIKE_AREA}/Dockerfile" --tag "${IMAGE_TAG}" \
        --secret id=release_token,env=RELEASE_TOKEN --build-arg "DMS_IMAGE=${dms_image}" \
        --build-arg "MANAGER_REVISION=${MANAGER_REVISION}" --build-arg "SPIKE_AREA_HASH=${area_hash}" \
        "${context}" >"${WORK_DIR}/build.log" 2>&1 || { tail -n 40 "${WORK_DIR}/build.log" >&2; die "image build failed"; }
    finished=$(date +%s)
    BUILD_SECONDS=$((finished - started))
    IMAGE_ID=$(docker image inspect "${IMAGE_TAG}" --format '{{.Id}}')
    IMAGE_BYTES=$(docker image inspect "${IMAGE_TAG}" --format '{{.Size}}')
    record BUILD.image-built passed "id ${IMAGE_ID}; ${IMAGE_BYTES} bytes; ${BUILD_SECONDS} s; dms ${digest}"
    image_runtime_checks "${dms_image}"
    # The saved layers must not contain the token in any file; the token is read from a descriptor, not an argument.
    if docker save "${IMAGE_TAG}" | grep -a -q -F -f <(printf '%s\n' "${RELEASE_TOKEN}"); then
        record BUILD.no-token-in-layers failed "the token string occurs in the saved image"
    else
        record BUILD.no-token-in-layers passed "token string absent from all saved layers; secret mounted only for uv sync"
    fi
}
function image_runtime_checks() {
    local dms_image="$1" base own system manager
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
    compose "$1" "$2" port spike "$3" | cut -d: -f2
}
function manager_healthy() {
    curl -fsS --max-time 3 "http://127.0.0.1:$1/health" >/dev/null 2>&1
}
function container_of() {
    compose "$1" "$2" ps -q spike
}
function program_state() {
    docker exec "$1" supervisorctl status "$2" 2>/dev/null | awk '{print $2}'
}
function bootstrap_finished() {
    [[ "$(program_state "$1" spike-init)" == EXITED ]]
}
function make_data_dir() {
    mkdir -p "$1"/{config,managed,certs,secrets,data,backups,logs,state,mail}
}
function secrets_listing() {
    (cd "$1/secrets" && find . -type f -print0 | sort -z | xargs -0 -r stat -c '%n %a %u:%g' && find . -type f -print0 | sort -z | xargs -0 -r sha256sum)
}
function start_project() {
    local project="$1" data="$2"
    PROJECTS+=("${project}")
    compose "${project}" "${data}" up -d >"${WORK_DIR}/${project}-up.log" 2>&1 || { cat "${WORK_DIR}/${project}-up.log" >&2; return 1; }
}
function check_published_ports() {
    local project="$1" data="$2" port bound=true
    for port in 8000 25 465 587 993; do
        compose "${project}" "${data}" port spike "${port}" | grep -q '^127\.0\.0\.1:[0-9]\+$' || bound=false
    done
    [[ "${bound}" == true ]]
}
function proc_privileges() {
    local container="$1" pid status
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
    local container="$1" managed_start staging run_dir
    managed_start=$(docker exec "${container}" stat -c '%u:%g %a' /srv/dms-managed/start)
    staging=$(docker exec "${container}" stat -c '%u:%g %a' /var/lib/dms-manager/spike-staging/start)
    run_dir=$(docker exec "${container}" stat -c '%u:%g %a' /run/dms-spike)
    LAYOUT_DETAIL="managed/start ${managed_start}; staging ${staging}; /run/dms-spike ${run_dir}"
    [[ "${managed_start}" == "0:0 755" && "${staging}" == "10001:10001 700" && "${run_dir}" == "0:10001 750" ]]
}
function keys_are_secure() {
    local data="$1" name mode owner
    for name in session-key backup-key; do
        mode=$(stat -c '%a' "${data}/secrets/${name}") || return 1
        owner=$(stat -c '%u:%g' "${data}/secrets/${name}")
        [[ "${mode}" == 400 && "${owner}" == 10001:10001 ]] || return 1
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
        record START.manager-reachable failed "no /health answer on 127.0.0.1:${port}; spike-init: $(program_state "${container}" spike-init)"
        docker logs "${container}" 2>&1 | tail -n 30 >&2
        return
    fi
    record START.manager-reachable passed "127.0.0.1:${port} answers /health"
    expect START.ports-loopback "all five published ports bind 127.0.0.1 with a dynamic host port" check_published_ports "${project}" "${data}"
    expect START.keys-created "session-key and backup-key exist with mode 400 and owner 10001:10001" keys_are_secure "${data}"
    if directory_layout_ok "${container}"; then record START.directory-layout passed "${LAYOUT_DETAIL}"; else record START.directory-layout failed "${LAYOUT_DETAIL}"; fi
    local wizard
    if wizard=$(python3 -B "${SCRIPT_DIR}/wizard_probe.py" "http://127.0.0.1:${port}" "${data}/data/.bootstrap-admin-credentials"); then
        record START.wizard-served passed "${wizard}"
    else
        record START.wizard-served failed "${wizard}"
    fi
    local mailserver others states
    # The bootstrap ends only after supervisord reports both programs as started, so wait for its state.
    poll bootstrap_finished "${container}"
    states="spike-init $(program_state "${container}" spike-init), dms-executor $(program_state "${container}" dms-executor), dms-manager $(program_state "${container}" dms-manager)"
    if [[ "${states}" == "spike-init EXITED, dms-executor RUNNING, dms-manager RUNNING" ]]; then
        record START.programs-registered passed "${states}"
    else
        record START.programs-registered failed "${states}"
    fi
    mailserver=$(program_state "${container}" mailserver)
    others=$(docker exec "${container}" supervisorctl status | awk '$2 == "RUNNING" || $2 == "STARTING" {print $1}' | grep -Ev '^(spike-init|dms-executor|dms-manager)$' || true)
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
    secrets_listing "${data}" >"${WORK_DIR}/secrets-before.txt"
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
    start_project "${project}" "${data}" || { record START.existing-keys-unchanged failed "second compose up failed"; return; }
    container=$(container_of "${project}" "${data}")
    port=$(host_port "${project}" "${data}" 8000)
    poll manager_healthy "${port}" || { record START.existing-keys-unchanged failed "manager not reachable after the second start"; return; }
    secrets_listing "${data}" >"${WORK_DIR}/secrets-after.txt"
    expect START.existing-keys-unchanged "content hash, mode and owner of every file in secrets/ equal before and after" cmp -s "${WORK_DIR}/secrets-before.txt" "${WORK_DIR}/secrets-after.txt"
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
    FRESH_DATA="${data}"
}
function group_start_unsafe_key() {
    local project="sis-${RUN_ID,,}-unsafe" source_data="$1" data container logs state_init state_manager
    project="${project//[^a-z0-9-]/-}"
    data="${WORK_DIR}/${project}"
    cp -a "${source_data}" "${data}"
    chmod 0644 "${data}/secrets/session-key"
    start_project "${project}" "${data}" || { record START.unsafe-key-blocks-manager failed "compose up failed"; return; }
    container=$(container_of "${project}" "${data}")
    poll bash -c "[[ \$(docker exec '${container}' supervisorctl status spike-init | awk '{print \$2}') =~ ^(EXITED|FATAL)\$ ]]" \
        || { record START.unsafe-key-blocks-manager failed "spike-init did not finish"; return; }
    logs=$(docker logs "${container}" 2>&1)
    state_init=$(program_state "${container}" spike-init)
    state_manager=$(program_state "${container}" dms-manager)
    local port
    port=$(host_port "${project}" "${data}" 8000)
    if [[ "${state_init}" == EXITED && "${state_manager}" == STOPPED ]] && ! manager_healthy "${port}" \
        && grep -q '/srv/manager-secrets/session-key' <<<"${logs}" && grep -q '0644' <<<"${logs}" \
        && grep -qiE 'chmod 0400|0400' <<<"${logs}"; then
        record START.unsafe-key-blocks-manager passed "spike-init ${state_init}, dms-manager ${state_manager}; message: $(grep -m1 'session-key' <<<"${logs}")"
    else
        record START.unsafe-key-blocks-manager failed "spike-init ${state_init}, dms-manager ${state_manager}; logs: $(tail -n 8 <<<"${logs}" | tr '\n' '|')"
    fi
    expect START.unsafe-key-untouched "the unsafe key keeps its mode 0644 (no silent repair)" test "$(stat -c '%a' "${data}/secrets/session-key")" = 644
    compose "${project}" "${data}" down --timeout 30 >/dev/null 2>&1
}
function unit_tests() {
    local kind dir result
    UNIT_JSON='{}'
    for kind in executor probe overlay; do
        dir="${SPIKE_AREA}/${kind}/tests"
        if compgen -G "${REPO_ROOT}/${dir}/test_*.py" >/dev/null; then
            if (cd "${REPO_ROOT}" && PYTHONDONTWRITEBYTECODE=1 uv run --no-sync pytest -q -p no:cacheprovider "${dir}" >"${WORK_DIR}/unit-${kind}.log" 2>&1); then
                result=passed
            else
                result=failed
            fi
        else
            result=not_run
        fi
        UNIT_JSON=$(jq -c --arg kind "${kind}" --arg result "${result}" '. + {($kind): $result}' <<<"${UNIT_JSON}")
    done
}
# Checks of the groups behind START; reported, never counted as passed.
function record_not_executed() {
    local reason="$1" group id
    declare -A groups=(
        [LIFECYCLE]="wizard-and-dms-start abort-before-wizard abort-after-wizard abort-after-partial-start retry-after-abort restart-with-setup-marker mailbox-via-gui"
        [CLAMAV]="cycle-via-apply-path eicar restart-without-permission-error mail-integrity failed-apply-recovery"
        [SECURITY]="root-consumed-file-inventory negative-checks hostile-valid-inputs"
        [VARIANT_R]="idempotency data-integrity repeat-after-restart"
    )
    for group in LIFECYCLE CLAMAV SECURITY VARIANT_R; do
        for id in ${groups[${group}]}; do
            record "${group}.${id}" not_executed "${reason}"
        done
    done
}
function write_evidence() {
    local finished_at out
    finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    out="${EVIDENCE_DIR}/evidence-${RUN_ID}.json"
    jq -n --slurpfile checks "${CHECKS_FILE}" --slurpfile privileges "${WORK_DIR}/privileges.json" \
        --arg image "${IMAGE_ID}" --arg dms "${DMS_DIGEST}" --arg commit "${MANAGER_REVISION}" \
        --arg started "${STARTED_AT}" --arg finished "${finished_at}" --arg hash "${SPIKE_HASH}" --arg outside "${OUTSIDE_CHANGES}" \
        --argjson units "${UNIT_JSON}" --argjson bytes "${IMAGE_BYTES}" --argjson seconds "${BUILD_SECONDS}" '
        {image_digest: $image, dms_digest: $dms, commit: $commit,
         spike_area_hash: $hash, spike_area_state: "uncommitted; built from git archive of the commit plus the spike area",
         outside_spike_area_changes: ($outside | split("\n") | map(select(. != ""))),
         started_at: $started, finished_at: $finished, variant: null,
         image: {size_bytes: $bytes, build_seconds: $seconds},
         checks: $checks, privileges: ($privileges[0] // {}),
         fingerprints: {}, failure_state: {}, mail_integrity: [], effects: [], patch_inventory: [],
         unit_tests: $units, evidence_classes: {unit_tests: "unit", checks: "real DMS 17.0.0 image"}}' >"${out}"
    log "evidence written to ${out}"
    jq -r '.checks | group_by(.status) | map("\(.[0].status): \(length)") | join(", ")' "${out}" >&2
    ! jq -e '.checks | map(select(.status == "failed")) | length > 0' "${out}" >/dev/null
}
function main() {
    while (( $# > 0 )); do
        case $1 in
        --group) shift; GROUPS_TO_RUN="${1:-}" ;;
        --keep-image) KEEP_IMAGE=true ;;
        -h | --help) usage ;;
        *) echo "Error: unknown option '$1'" >&2; usage ;;
        esac
        shift
    done
    [[ "${GROUPS_TO_RUN}" == START ]] || die "only the group START exists in this slice"
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    preflight
    mkdir -p "${WORK_DIR}" "${EVIDENCE_DIR}"
    CHECKS_FILE="${WORK_DIR}/checks.jsonl"
    : >"${CHECKS_FILE}"
    echo '{}' >"${WORK_DIR}/privileges.json"
    trap cleanup EXIT
    STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    build_image
    FRESH_DATA=""
    group_start_fresh
    [[ -n "${FRESH_DATA}" ]] && group_start_unsafe_key "${FRESH_DATA}"
    unit_tests
    record_not_executed "group not run in this invocation"
    write_evidence
}
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
