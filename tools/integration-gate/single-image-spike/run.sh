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
GROUPS_TO_RUN="START,LIFECYCLE"
PROJECTS=()
CHECKS_FILE=""
STARTED_AT=""
function usage() {
    cat <<EOM
Builds the spike image and runs the gate groups against it. Evidence goes to ${EVIDENCE_DIR}/.
usage: tools/run-limited.sh ${GATE_AREA}/run.sh [options]
options:
    --group <list>    Comma-separated gate groups: START, LIFECYCLE (default both; later groups are reported as not executed)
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
    DMS_IMAGE_REF="${dms_image}"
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
        [LIFECYCLE]="wizard-and-dms-start fingerprint-equals-reference abort-before-wizard restart-without-marker abort-after-wizard abort-keeps-setup-marker abort-after-partial-start partial-start-had-running-daemons retry-after-abort restart-with-setup-marker mailbox-via-gui"
        [CLAMAV]="cycle-via-apply-path eicar restart-without-permission-error mail-integrity failed-apply-recovery"
        [SECURITY]="root-consumed-file-inventory negative-checks hostile-valid-inputs"
        [VARIANT_R]="idempotency data-integrity repeat-after-restart"
    )
    for group in LIFECYCLE CLAMAV SECURITY VARIANT_R; do
        for id in ${groups[${group}]}; do
            grep -q "\"id\":\"${group}.${id}\"" "${CHECKS_FILE}" && continue
            record "${group}.${id}" not_executed "${reason}"
        done
    done
}
function write_evidence() {
    local finished_at out
    finished_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    out="${EVIDENCE_DIR}/evidence-${RUN_ID}.json"
    jq -n --slurpfile checks "${CHECKS_FILE}" --slurpfile privileges "${WORK_DIR}/privileges.json" \
        --slurpfile fingerprints "${WORK_DIR}/fingerprints.json" --slurpfile failures "${WORK_DIR}/failure.json" \
        --arg image "${IMAGE_ID}" --arg dms "${DMS_DIGEST}" --arg commit "${MANAGER_REVISION}" \
        --arg started "${STARTED_AT}" --arg finished "${finished_at}" --arg hash "${SPIKE_HASH}" --arg outside "${OUTSIDE_CHANGES}" \
        --argjson units "${UNIT_JSON}" --argjson bytes "${IMAGE_BYTES}" --argjson seconds "${BUILD_SECONDS}" '
        {image_digest: $image, dms_digest: $dms, commit: $commit,
         spike_area_hash: $hash, spike_area_state: "uncommitted; built from git archive of the commit plus the spike area",
         outside_spike_area_changes: ($outside | split("\n") | map(select(. != ""))),
         started_at: $started, finished_at: $finished, variant: null,
         image: {size_bytes: $bytes, build_seconds: $seconds},
         checks: $checks, privileges: ($privileges[0] // {}),
         fingerprints: $fingerprints[0], failure_state: $failures[0], mail_integrity: [], effects: [], patch_inventory: [],
         unit_tests: $units, evidence_classes: {unit_tests: "unit", checks: "real DMS 17.0.0 image"}}' >"${out}"
    log "evidence written to ${out}"
    jq -r '.checks | group_by(.status) | map("\(.[0].status): \(length)") | join(", ")' "${out}" >&2
    ! jq -e '.checks | map(select(.status == "failed")) | length > 0' "${out}" >/dev/null
}
# --- group LIFECYCLE ---------------------------------------------------------------------------------------
LIFECYCLE_DOMAIN="gate-check.org"
LIFECYCLE_HOSTNAME="mail.gate-check.org"
LONG_ATTEMPTS=300
S_PROJECT="" S_DATA="" S_CONTAINER="" S_CRED="" S_ADMIN_PW="" S_PM_PW=""
S_PORT="" S_SMTP="" S_SUBMISSION="" S_IMAP=""
function random_password() { printf 'Sp%s9!x' "$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 20)"; }
function driver() { python3 -B "${SCRIPT_DIR}/lifecycle_driver.py" "$@"; }
function probe_tool() { (cd "${REPO_ROOT}" && uv run --no-sync python -B "${SPIKE_AREA}/probe/probe.py" "$@"); }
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
    poll test -s "${S_DATA}/data/.bootstrap-admin-credentials" && cp "${S_DATA}/data/.bootstrap-admin-credentials" "${S_CRED}"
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
    local label="$1" source="$2" ref name pointer port_smtp port_sub port_imap
    local -a env_args=()
    ref="${WORK_DIR}/ref-${label}"
    name="sis-${RUN_ID,,}-ref-${label}"
    name="${name//[^a-z0-9-]/-}"
    mkdir -p "${ref}"/{state,mail,logs}
    cp -a "${source}/config" "${ref}/config" && cp -a "${source}/managed" "${ref}/managed" && cp -a "${source}/certs" "${ref}/certs" || return 1
    while IFS= read -r pointer; do env_args+=(-e "${pointer}"); done < <(grep -oE '[A-Z_]+__FILE: /tmp/[^ ]+' "${COMPOSE_FILE}" | sed 's/: /=/')
    docker run -d --name "${name}" --label "org.dms-spike.run=${RUN_ID}" "${env_args[@]}" \
        --hostname "$(docker inspect -f '{{.Config.Hostname}}' "${S_CONTAINER}")" -p 127.0.0.1::25 -p 127.0.0.1::587 -p 127.0.0.1::993 \
        -v "${ref}/config:/tmp/docker-mailserver" -v "${ref}/managed:/tmp/docker-mailserver/managed:ro" \
        -v "${ref}/certs:/etc/dms-certs:ro" -v "${ref}/state:/var/mail-state" -v "${ref}/mail:/var/mail" -v "${ref}/logs:/var/log/mail" \
        "${DMS_IMAGE_REF}" >/dev/null || return 1
    port_smtp=$(docker port "${name}" 25/tcp | head -n1 | cut -d: -f2)
    port_sub=$(docker port "${name}" 587/tcp | head -n1 | cut -d: -f2)
    port_imap=$(docker port "${name}" 993/tcp | head -n1 | cut -d: -f2)
    if poll_n "${LONG_ATTEMPTS}" dms_settled "${name}" && poll_n "${LONG_ATTEMPTS}" services_up "${port_smtp}" "${port_sub}" "${port_imap}"; then
        take_fingerprint "${name}" "ref-${label}"
        docker rm -f "${name}" >/dev/null 2>&1
        return 0
    fi
    docker logs "${name}" 2>&1 | tail -n 20 >&2
    docker rm -f "${name}" >/dev/null 2>&1
    return 1
}
function fingerprint_diff() {
    local reference="$1" spike="$2"
    FP_DIFF=$(probe_tool diff "${WORK_DIR}/fp-${reference}.json" "${WORK_DIR}/fp-${spike}.json")
}
function mailserver_state() { program_state "$1" mailserver; }
function failure_written() {
    docker exec "$1" cat /run/dms-spike/dms-failure.json 2>/dev/null | jq -e '.phase == "stopped"' >/dev/null 2>&1
}
function running_dms_programs() {
    docker exec "$1" supervisorctl status | awk '$2 == "RUNNING" || $2 == "STARTING" {print $1}' | grep -Ev '^(spike-init|dms-executor|dms-manager)$' || true
}
# Requirements 3.6 and 3.7 after an abort: isolation, no partial service, failure state, display in the manager.
function abort_checks() {
    local id="$1" started_before="$2" expect_text="$3" container="${S_CONTAINER}" failure message others started restarts show problems=""
    poll failure_written "${container}" || { record "LIFECYCLE.${id}" failed "no DMS_Failure_State with phase stopped appeared"; return 1; }
    poll bash -c "[[ \$(docker exec '${container}' supervisorctl status mailserver | awk '{print \$2}') =~ ^(EXITED|FATAL|STOPPED)\$ ]]" || problems+="mailserver did not end; "
    failure=$(docker exec "${container}" cat /run/dms-spike/dms-failure.json)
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
    if show=$(driver show --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}"); then
        :
    else
        problems+="manager shows no failure (${show}); "
    fi
    if [[ -z "${problems}" ]]; then
        record "LIFECYCLE.${id}" passed "message: ${message}; no DMS program running; executor and manager running; container not restarted; shown: ${show}"
    else
        record "LIFECYCLE.${id}" failed "${problems}message: ${message}"
    fi
}
function root_exec() { docker exec -u 0 "$@"; }
function executor_call() {
    as_manager "$1" python3 -c "
import json, socket, sys
s = socket.socket(socket.AF_UNIX)
s.connect('/run/dms-spike/executor.sock')
s.sendall(json.dumps({'operation': sys.argv[1], 'params': {}}).encode() + b'\n')
s.shutdown(socket.SHUT_WR)
data = b''
while chunk := s.recv(65536):
    data += chunk
print(data.decode())" "$2"
}
function wizard_with_dms() {
    local id="$1"
    open_scenario "$2" || { record "LIFECYCLE.${id}" failed "stack did not start"; return 1; }
    run_wizard || { record "LIFECYCLE.${id}" failed "wizard: ${WIZARD_OUT}"; return 1; }
    scenario_dms_up || { record "LIFECYCLE.${id}" failed "DMS did not come up after the wizard (${WIZARD_OUT})"; return 1; }
}
function lifecycle_main() {
    local id=wizard-and-dms-start started_before started_after marker mailserver
    open_scenario main || { record "LIFECYCLE.${id}" failed "stack did not start"; return; }
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    run_wizard || { record "LIFECYCLE.${id}" failed "wizard: ${WIZARD_OUT}"; return; }
    scenario_dms_up || { record "LIFECYCLE.${id}" failed "DMS did not come up after the wizard (${WIZARD_OUT})"; return; }
    started_after=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    marker=$(test -f "${S_DATA}/data/spike-setup-complete" && echo present || echo missing)
    mailserver=$(mailserver_state "${S_CONTAINER}")
    if [[ "${marker}" == present && "${mailserver}" == RUNNING && "${started_before}" == "${started_after}" ]]; then
        record "LIFECYCLE.${id}" passed "wizard through the web GUI; Setup_Marker ${marker}; mailserver ${mailserver}; SMTP 25/587 and IMAP 993 answer; one compose up, container not recreated or restarted"
    else
        record "LIFECYCLE.${id}" failed "marker ${marker}; mailserver ${mailserver}; started ${started_before} / ${started_after}"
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
    lifecycle_restart
    close_scenario
}
# Task 10.4: mailbox through the real Change_Set flow; IMAP login and delivery without a restart.
function lifecycle_mailbox() {
    local id=mailbox-via-gui address="alice@${LIFECYCLE_DOMAIN}" box_pw before after pid_before pid_after container_before changed result mail
    box_pw=$(random_password)
    pid_before=$(docker exec "${S_CONTAINER}" supervisorctl pid mailserver)
    container_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    before=$(cd "${S_DATA}/managed" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum)
    result=$(driver mailbox --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" --address "${address}" --mailbox-password "${box_pw}" 2>&1) \
        || { record "LIFECYCLE.${id}" failed "GUI flow: ${result}"; return; }
    after=$(cd "${S_DATA}/managed" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum)
    changed=$(diff <(printf '%s\n' "${before}") <(printf '%s\n' "${after}") | awk '/^[<>]/ {print $4}' | sort -u | tr '\n' ' ')
    mail=$(driver mail --imap "${S_IMAP}" --submission "${S_SUBMISSION}" --address "${address}" --mailbox-password "${box_pw}" 2>&1) \
        || { record "LIFECYCLE.${id}" failed "IMAP login or delivery: ${mail}; GUI: ${result}"; return; }
    pid_after=$(docker exec "${S_CONTAINER}" supervisorctl pid mailserver)
    if [[ "${pid_before}" == "${pid_after}" && "$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")" == "${container_before}" ]]; then
        record "LIFECYCLE.${id}" passed "created through ${result}; IMAP login and delivery ${mail}; no restart (mailserver pid ${pid_after}); managed files changed: ${changed}"
    else
        record "LIFECYCLE.${id}" failed "the mail server or the container restarted (pid ${pid_before} to ${pid_after})"
    fi
}
# Task 10.3: docker restart with Setup_Marker; DMS starts without intervention, fingerprint unchanged.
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
    marker=$(test -f "${S_DATA}/data/spike-setup-complete" && echo present || echo missing)
    take_fingerprint "${S_CONTAINER}" main-after-restart
    if [[ "${marker}" == present ]] && fingerprint_diff main-before-restart main-after-restart; then
        record "LIFECYCLE.${id}" passed "after docker restart: bootstrap, executor, manager and mailserver running without an operator step; Setup_Marker ${marker}; fingerprint unchanged"
    else
        record "LIFECYCLE.${id}" failed "marker ${marker}; diff: $(jq -c . <<<"${FP_DIFF:-{\}}")"
    fi
}
# Throwaway: DMS aborts before the wizard (no Setup_Marker); a later restart must not start DMS.
function lifecycle_abort_before() {
    local id=abort-before-wizard started_before
    open_scenario abortbefore || { record "LIFECYCLE.${id}" failed "stack did not start"; return; }
    S_ADMIN_PW=$(random_password)
    # The one-time credential is consumed here so that later calls sign in with the chosen password.
    driver signin --base "http://127.0.0.1:${S_PORT}" --credentials "${S_CRED}" --admin-password "${S_ADMIN_PW}" >/dev/null 2>&1 \
        || { record "LIFECYCLE.${id}" failed "sign-in with the one-time credential failed"; close_scenario; return; }
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    root_exec "${S_CONTAINER}" bash -c "printf hourly >/srv/dms-managed/start/LOGROTATE_INTERVAL; printf '${LIFECYCLE_HOSTNAME}' >/srv/dms-managed/start/OVERRIDE_HOSTNAME;
        f=/srv/dms-managed/postfix-accounts.cf; [[ -e \$f ]] || : >\$f;
        printf 'spike@${LIFECYCLE_DOMAIN}|%s\\n' \"\$(doveadm pw -s SHA512-CRYPT -p spike-pass-1)\" | dd of=\$f oflag=append conv=notrunc,nocreat status=none" \
        || { record "LIFECYCLE.${id}" failed "could not write the invalid value"; return; }
    root_exec "${S_CONTAINER}" supervisorctl start mailserver >/dev/null 2>&1
    abort_checks "${id}" "${started_before}" ""
    root_exec "${S_CONTAINER}" rm -f /srv/dms-managed/start/LOGROTATE_INTERVAL /srv/dms-managed/start/OVERRIDE_HOSTNAME
    docker restart "${S_CONTAINER}" >/dev/null 2>&1
    refresh_scenario
    poll manager_healthy "${S_PORT}" && poll bootstrap_finished "${S_CONTAINER}"
    local marker state
    marker=$(test -f "${S_DATA}/data/spike-setup-complete" && echo present || echo missing)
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
    root_exec "${S_CONTAINER}" bash -c 'printf hourly >/srv/dms-managed/start/LOGROTATE_INTERVAL; rm -f /CONTAINER_START' \
        || { record "LIFECYCLE.${id}" failed "could not prepare the abort"; return; }
    docker restart "${S_CONTAINER}" >/dev/null 2>&1
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    refresh_scenario
    poll manager_healthy "${S_PORT}"
    abort_checks "${id}" "${started_before}" "LOGROTATE_INTERVAL"
    if [[ -f "${S_DATA}/data/spike-setup-complete" ]]; then
        record LIFECYCLE.abort-keeps-setup-marker passed "the Setup_Marker exists after the DMS abort"
    else
        record LIFECYCLE.abort-keeps-setup-marker failed "the Setup_Marker is gone after the DMS abort"
    fi
    close_scenario
}
# Throwaway: abort while daemons already run (invalid Dovecot override), then a corrected retry.
function lifecycle_abort_partial() {
    local id=abort-after-partial-start started_before running started count
    wizard_with_dms "${id}" partial || { close_scenario; return; }
    # An invalid Dovecot override does not abort DMS, so the patched _shutdown is called on the running mailserver itself.
    running=$(running_dms_programs "${S_CONTAINER}" | grep -v '^mailserver$')
    started_before=$(docker inspect -f '{{.State.StartedAt}}' "${S_CONTAINER}")
    root_exec "${S_CONTAINER}" bash -c "SCRIPT_PID=\$(supervisorctl pid mailserver); source /usr/local/bin/helpers/log.sh; source /usr/local/bin/helpers/error.sh; _shutdown 'induced abort with running services'" >/dev/null 2>&1
    abort_checks "${id}" "${started_before}" "induced abort"
    count=$(grep -c . <<<"${running}")
    started="${running}"
    if (( count > 0 )); then
        record LIFECYCLE.partial-start-had-running-daemons passed "${count} DMS programs ran before the abort and were stopped: ${started//$'\n'/,}"
    else
        record LIFECYCLE.partial-start-had-running-daemons failed "no DMS program entered RUNNING before the abort; step 3 of the patch is not shown on running services"
    fi
    root_exec "${S_CONTAINER}" rm -f /CONTAINER_START
    lifecycle_retry
    close_scenario
}
function lifecycle_retry() {
    local id=retry-after-abort answer
    rm -f "${S_DATA}/config/dovecot.cf"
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
    [[ "${GROUPS_TO_RUN}" =~ ^(START|LIFECYCLE)(,(START|LIFECYCLE))*$ ]] || die "unknown group list '${GROUPS_TO_RUN}' (START, LIFECYCLE)"
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    preflight
    mkdir -p "${WORK_DIR}" "${EVIDENCE_DIR}"
    CHECKS_FILE="${WORK_DIR}/checks.jsonl"
    : >"${CHECKS_FILE}"
    echo '{}' >"${WORK_DIR}/privileges.json"
    trap cleanup EXIT
    STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    build_image
    echo '{}' >"${WORK_DIR}/fingerprints.json"
    echo '{}' >"${WORK_DIR}/failure.json"
    FRESH_DATA=""
    if [[ ",${GROUPS_TO_RUN}," == *,START,* ]]; then
        group_start_fresh
        [[ -n "${FRESH_DATA}" ]] && group_start_unsafe_key "${FRESH_DATA}"
    fi
    [[ ",${GROUPS_TO_RUN}," == *,LIFECYCLE,* ]] && group_lifecycle
    unit_tests
    record_not_executed "group not run in this invocation"
    write_evidence
}
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
fi
