#!/usr/bin/env bash
#
# tools/integration-gate/start-settings/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Start_Settings proof against the pinned DMS image (.kiro/specs/dms-parameter, gate SS-xx). Uses valid values
# only; the gate may use Docker, the manager never does. Prints PASS/FAIL/NOT_RUN lines and writes a result file.
# SS-01, SS-02 and SS-09 run against a plain DMS container; SS-11 uses both; SS-12 runs two plain containers and a state volume; SS-13 and SS-15A run a plain container and the sink. SS-03 to SS-08, SS-10, SS-15B and SS-16 run against a throwaway
# compose stack (copy of docker/docker-compose.yml) and drive the manager's Management_API; the gate tool, never
# the manager, recreates the mail server. Needs the local manager image (GATE_MANAGER_IMAGE overrides its tag; GATE_EVIDENCE_CLASS labels the result files).
# Usage: tools/integration-gate/start-settings/run.sh <dms-version> [check ...]   (checks: SS-01 .. SS-13, SS-15A, SS-15B, SS-16); unselected checks are recorded not_run and the result file is rewritten, so the evidence run is the full set

DEPENDENCIES=(docker uv timeout)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../../.." && pwd)"
KNOWN_CHECKS=(SS-01 SS-02 SS-03 SS-04 SS-05 SS-06 SS-07 SS-08 SS-09 SS-10 SS-11 SS-12 SS-13 SS-15A SS-15B SS-16)
START="/tmp/docker-mailserver/managed/start"
WORK="" ; NET="start-settings-gate-$$" ; NAME="start-settings-gate-$$" ; IMAGE="" ; OUTPUT=""
RESULTS=()
FAILED=0
FIRST_START="$REPO/tools/integration-gate/first-start"
GATE_HOSTNAME="mail.gate-check.org" ; GATE_DOMAIN="gate-check.org"
STACK="" ; PROJECT="" ; STACK_STATE="" ; STACK_REASON="" ; STACK_VERDICT=failed ; ADMIN_USER="" ; ADMIN_PASSWORD="" ; SECOND_USER=""
GATE_VERSION="" ; MESSAGE_FILE="POSTFIX_MESSAGE_SIZE_LIMIT" ; MAILBOX_FILE="POSTFIX_MAILBOX_SIZE_LIMIT"
MESSAGE_KEY="mail.message_size_limit" ; MAILBOX_KEY="mail.mailbox_size_limit"

function usage() {
    printf 'Usage: %s <dms-version> [check ...]\n' "${0##*/}"
    printf 'Runs the Start_Settings gate checks (default: all of %s) against the image pinned in\n' "${KNOWN_CHECKS[*]}"
    printf 'app/adapters/dms_release.json. SS-03 to SS-08, SS-10, SS-15B and SS-16 need the local manager image and build a throwaway\n'
    printf 'compose stack. Set START_SETTINGS_GATE_OUTPUT to override the result file.\n'
}
function cleanup() {
    [[ -n "$PROJECT" ]] && mc down --volumes --remove-orphans >/dev/null 2>&1
    docker rm -f "$NAME" "$NAME-sink" >/dev/null 2>&1
    docker volume rm "$NAME-state-a" "$NAME-state-b" >/dev/null 2>&1
    docker network rm "$NET" >/dev/null 2>&1
    [[ -n "$WORK" ]] && rm -rf "$WORK"
}
# record <check> <passed|failed|not_run> <detail>
function record() {
    RESULTS+=("$1" "$2" "$3")
    printf '%s %s: %s\n' "$(tr '[:lower:]_' '[:upper:] ' <<<"$2")" "$1" "$3"
    [[ "$2" == failed ]] && FAILED=1
}
function pinned_image() {
    uv run --no-sync python - "$REPO/app/adapters/dms_release.json" "$1" <<'PY'
import json, sys
release = json.load(open(sys.argv[1], encoding="utf-8"))
if release["version"] != sys.argv[2]:
    sys.exit(f"requested {sys.argv[2]}, pinned {release['version']}")
print(f"{release['image']}:{release['version']}@{release['digest']}")
PY
}
# start_dms <value-name=text ...>: value files below managed/start; every listed name also gets its __FILE pointer.
# GATE_CONFIG replaces the config directory and GATE_DOCKER_ARGS adds docker options (a state volume) for one check.
GATE_CONFIG="" ; GATE_DOCKER_ARGS=()
function start_dms() {
    local managed="$WORK/managed-$RANDOM" pointer=() entry name
    mkdir -p "$managed/start"
    for entry in "$@"; do
        name="${entry%%=*}"
        pointer+=(-e "${name}__FILE=$START/$name")
        [[ "$entry" == *=* ]] && printf '%s' "${entry#*=}" >"$managed/start/$name"
    done
    docker rm -f "$NAME" >/dev/null 2>&1
    docker run -d --name "$NAME" --network "$NET" -h mail.example.test \
        -v "${GATE_CONFIG:-$WORK/config}:/tmp/docker-mailserver" -v "$managed:/tmp/docker-mailserver/managed:ro" "${GATE_DOCKER_ARGS[@]}" \
        -e ENABLE_RSPAMD=0 -e ENABLE_CLAMAV=0 -e ENABLE_AMAVIS=0 -e ENABLE_SPAMASSASSIN=0 -e ENABLE_OPENDKIM=0 \
        -e ENABLE_OPENDMARC=0 -e ENABLE_POLICYD_SPF=0 -e ENABLE_POSTGREY=0 -e ENABLE_FAIL2BAN=0 \
        "${pointer[@]}" "$IMAGE" >/dev/null
}
function wait_up() {
    local _ container="${1:-$NAME}"
    for _ in $(seq 1 90); do
        docker logs "$container" 2>&1 | grep -q 'is up and running' && return 0
        [[ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null)" == true ]] || return 1
        sleep 2
    done
    return 1
}
# ehlo <port>: the EHLO reply lines of a client on the gate network that waits for the full greeting first.
function ehlo() {
    local address; address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    docker run --rm --network "$NET" --entrypoint timeout "$IMAGE" 30 bash -c '
        exec 3<>"/dev/tcp/$0/$1" || exit 2
        cr="$(printf "\r")"
        while IFS= read -r line <&3; do [[ "$line" == "220 "* ]] && break; [[ "$line" == 220-* ]] || exit 3; done
        [[ "$line" == "220 "* ]] || exit 3
        printf "EHLO gate.example.test\r\n" >&3
        while IFS= read -r line <&3; do
            printf "%s\n" "${line%"$cr"}"
            [[ "$line" == "250 "* ]] && break
            [[ "$line" == 250-* ]] || exit 4
        done
        [[ "$line" == "250 "* ]] || exit 4
        printf "QUIT\r\n" >&3' "$address" "$1" 2>/dev/null
}
function size_lines() { grep -E '^250[- ]SIZE( |$)' <<<"$1"; }
function check_ss01() {
    start_dms POSTFIX_MESSAGE_SIZE_LIMIT POSTFIX_MAILBOX_SIZE_LIMIT
    if ! wait_up; then record SS-01 failed "DMS did not start with pointers but no value files"; return; fi
    local logs reply missing=0 name
    logs="$(docker logs "$NAME" 2>&1)"
    for name in POSTFIX_MESSAGE_SIZE_LIMIT POSTFIX_MAILBOX_SIZE_LIMIT; do
        grep -Fq "$START/$name" <<<"$logs" && grep -F "$START/$name" <<<"$logs" | grep -qi 'does not exist' || missing=1
    done
    reply="$(ehlo 587)"
    if [[ "$missing" == 0 && "$(size_lines "$reply")" == "250-SIZE 10240000" ]]; then
        record SS-01 passed "started; one missing-file warning per pointer; EHLO 587 SIZE 10240000 (DMS default)"
    else
        record SS-01 failed "warning per pointer: $((1 - missing)); EHLO 587 SIZE lines: $(size_lines "$reply" | paste -sd'|')"
    fi
}
function check_ss02() {
    start_dms POSTFIX_MESSAGE_SIZE_LIMIT=52428800
    if ! wait_up; then record SS-02 failed "DMS did not start with POSTFIX_MESSAGE_SIZE_LIMIT=52428800"; return; fi
    local port reply lines detail="" ok=""
    for port in 25 587; do
        reply="$(ehlo "$port")"; lines="$(size_lines "$reply")"
        detail+="port $port: $(grep -c . <<<"$lines") SIZE line(s) [${lines//$'\n'/|}]; "
        [[ -z "$ok" && "$lines" =~ ^250[-\ ]SIZE\ 52428800$ ]] && ok="$port"
    done
    detail+="LONG_BIT $(docker exec "$NAME" getconf LONG_BIT 2>/dev/null), $(docker exec "$NAME" uname -m 2>/dev/null)"
    if [[ -n "$ok" ]]; then record SS-02 passed "observation port $ok; $detail"; else record SS-02 failed "$detail"; fi
}
function check_ss09() {
    start_dms POSTFIX_MESSAGE_SIZE_LIMIT=0 POSTFIX_MAILBOX_SIZE_LIMIT
    if ! wait_up; then record SS-09 failed "DMS did not start with POSTFIX_MESSAGE_SIZE_LIMIT=0"; return; fi
    local postconf reply expected
    expected=$'0\n0\n0'
    if ! postconf="$(docker exec "$NAME" postconf -h message_size_limit mailbox_size_limit virtual_mailbox_limit 2>&1)"; then
        record SS-09 failed "could not read effective size limits: $(brief "$postconf")"; return
    fi
    if ! reply="$(ehlo 587)"; then
        record SS-09 failed "EHLO 587 failed while checking the unlimited size advertisement"; return
    fi
    if [[ "$postconf" == "$expected" && "$(size_lines "$reply")" =~ ^250[-\ ]SIZE$ ]]; then
        record SS-09 passed "started; all three effective size limits are 0; EHLO 587 advertises SIZE without a limit"
    else
        record SS-09 failed "effective limits [$(brief "$postconf")]; EHLO 587 SIZE lines [$(size_lines "$reply" | paste -sd'|')]"
    fi
}
# field <name> <text>: the value of the first "name=value" line of an api.py answer.
function field() { sed -n "s/^$1=//p" <<<"$2" | head -n1; }
function brief() { tr '\n' ';' <<<"$1" | cut -c1-400; }
function mc() {
    docker compose --project-name "$PROJECT" --file "$STACK/docker-compose.yml" --file "$STACK/compose.override.yaml" \
        --file "$STACK/compose.measure.yaml" "$@"
}
function wait_healthy() {
    local service="$1" deadline container status
    deadline=$((SECONDS + $2))
    while ((SECONDS < deadline)); do
        container="$(mc ps --all --quiet "$service" 2>/dev/null | head -n1)"
        if [[ -n "$container" ]]; then
            status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null)"
            [[ "$status" == healthy ]] && return 0
        fi
        sleep 3
    done
    return 1
}
# The throwaway manager receives scaffolding for start settings and coupled batches so the gate can measure them.
# The copied scaffolding is not integration evidence and does not change the repository contracts.
function measurement_contracts() {
    local target="$STACK/contracts"
    cp -r "$REPO/.agents/contracts" "$target" && chmod -R a+rX "$target" || return 1
    uv run --no-sync python - "$target" "$GATE_VERSION" <<'PY'
import json, pathlib, sys
root, version = pathlib.Path(sys.argv[1]), sys.argv[2]
matrix_path = root / "integration" / "capability-matrix.json"
matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
for entry in matrix["functions"]:
    if entry["id"] == "start_settings":
        entry["evidence"], entry["tested_versions"], entry["unverified_parts"] = "verified", [version], []
matrix_path.write_text(json.dumps(matrix, indent=2) + "\n", encoding="utf-8")
scaffold = {"schema_version": 1, "dms_version": version, "image": "gate-measurement-scaffold", "finished_at": "n/a",
            "checks": [{"id": "SS-10", "status": "passed", "detail": "scaffold of the throwaway manager, not evidence"}]}
(root / "integration" / f"start-settings-gate-{version}.json").write_text(json.dumps(scaffold) + "\n", encoding="utf-8")
PY
    cat >"$STACK/compose.measure.yaml" <<'MEASURE'
services:
  manager:
    environment:
      DMS_MANAGER_CONTRACTS_DIR: /gate-contracts
    volumes:
      - ./contracts:/gate-contracts:ro
MEASURE
}
function build_stack() {
    PROJECT="start-settings-gate-stack-$$" ; STACK="$WORK/docker"
    mkdir -p "$STACK/mailserver/managed" && chmod 0755 "$STACK/mailserver/managed" || return 1
    cp "$REPO/docker/docker-compose.yml" "$STACK/docker-compose.yml" &&
        cp "$FIRST_START/compose.override.yaml" "$STACK/compose.override.yaml" || return 1
    if [[ -n "${GATE_MANAGER_IMAGE:-}" ]]; then
        [[ "$GATE_MANAGER_IMAGE" =~ ^[A-Za-z0-9._/:@-]+$ ]] || return 1
        sed -i -E "s#^( *image: |x-manager-image: &manager-image )([^ ]*/)?dms-manager:[^ ]+\$#\\1$GATE_MANAGER_IMAGE#" "$STACK/docker-compose.yml" || return 1
    fi
    measurement_contracts
}
# ensure_stack: bring the stack up once (compose up, setup wizard, running mail server); later calls reuse it.
function ensure_stack() {
    [[ "$STACK_STATE" == ready ]] && return 0
    [[ -z "$STACK_STATE" ]] || return 1
    STACK_STATE=failed
    build_stack || { STACK_REASON="the compose stack could not be prepared"; return 1; }
    local image out
    while read -r image; do
        [[ -z "$image" ]] || docker image inspect "$image" >/dev/null 2>&1 || { STACK_REASON="image $image is not available locally"; STACK_VERDICT=not_run; return 1; }
    done < <(mc config --images 2>/dev/null)
    if ! { mc up --detach --no-build >&2 && wait_healthy manager 180; }; then
        STACK_REASON="the manager did not become healthy"; return 1
    fi
    ADMIN_USER="$(mc run --rm --no-deps -T manager python -c 'import json; print(json.load(open("/var/lib/dms-manager/.bootstrap-admin-credentials"))["username"])' 2>/dev/null)"
    [[ -n "$ADMIN_USER" ]] || { STACK_REASON="no bootstrap administrator found"; return 1; }
    ADMIN_PASSWORD="Admin-$(cat /proc/sys/kernel/random/uuid)-Bb2"
    out="$WORK/wizard.out"
    WIZARD_PASSWORD="Gate-$(cat /proc/sys/kernel/random/uuid)-Aa1" WIZARD_ADMIN_PASSWORD="$ADMIN_PASSWORD" \
        mc run --rm --no-deps -T -e WIZARD_BASE=http://manager:8000 -e "WIZARD_HOSTNAME=$GATE_HOSTNAME" \
        -e "WIZARD_DOMAIN=$GATE_DOMAIN" -e WIZARD_TIMEOUT=420 -e WIZARD_PASSWORD -e WIZARD_ADMIN_PASSWORD \
        manager python - <"$FIRST_START/wizard.py" >"$out" 2>"$out.err"
    if ! { grep -q "^wizard-finished"$'\t'"pass" "$out" && grep -q "^wizard-mail-server-running"$'\t'"pass" "$out"; }; then
        STACK_REASON="the setup wizard did not finish with a running mail server"; return 1
    fi
    wait_healthy mailserver 420 || { STACK_REASON="the mail server did not become healthy after the wizard"; return 1; }
    STACK_STATE=ready
}
# need_stack <check>: a missing local image is a prerequisite gap (not_run); a stack that came up wrong is a failure.
function need_stack() {
    ensure_stack && return 0
    record "$1" "$STACK_VERDICT" "compose stack unavailable: $STACK_REASON"
    return 1
}
function api() {
    API_PASSWORD="$ADMIN_PASSWORD" mc run --rm --no-deps -T -e API_BASE=http://manager:8000 -e "API_USER=$ADMIN_USER" \
        -e API_PASSWORD manager python - "$@" <"$SCRIPT_DIR/api.py" 2>>"$WORK/api.err"
}
# settle: after a restart or recreate the manager reports written and running as unknown for a while although the
# container is healthy; an apply in that window is refused as unreadable. Polls until written is read and running is known (max 150 s).
function settle() {
    local deadline=$((SECONDS + 150)) states
    while ((SECONDS < deadline)); do
        states="$(api states "$MESSAGE_KEY")"
        [[ -n "$states" && "$(field written "$states")" != unknown:* && "$(field running "$states")" == known:* ]] && return 0
        sleep 5
    done
    return 1
}
# The mail server recreation the operator would run in the docker/ directory of the project; never the manager.
function dms_recreate() {
    (cd "$STACK" && mc up --detach --no-build --no-deps --force-recreate mailserver >&2) && wait_healthy mailserver 300 &&
        { settle || true; }
}
function stack_size_text() {
    mc run --rm --no-deps -T manager python - 2>>"$WORK/api.err" <<'PY'
import smtplib, time
for _ in range(5):
    for port in (25, 587):
        try:
            with smtplib.SMTP("mailserver", port, timeout=30) as client:
                client.ehlo("gate.example.test")
                lines = [x.strip() for x in client.ehlo_resp.decode().splitlines() if x.split(" ")[0].upper() == "SIZE"]
        except (OSError, smtplib.SMTPException):
            continue
        if len(lines) == 1:
            print(lines[0])
            raise SystemExit(0)
    time.sleep(3)
print("none")
PY
}
function start_value() { cat "$STACK/mailserver/managed/start/$1" 2>/dev/null || printf '<absent>'; }
# wait_adoption <key> <state>: polls the manager until the adoption state of the key is the given one.
function wait_adoption() {
    local deadline=$((SECONDS + 90)) states
    while ((SECONDS < deadline)); do
        states="$(api states "$1")"
        [[ "$(field adoption "$states")" == "$2" ]] && return 0
        sleep 5
    done
    return 1
}
# set_limits <spec>...: one Change_Set through the Management_API; the answer is left in APPLY_OUT.
APPLY_OUT=""
function set_limits() {
    APPLY_OUT="$(api apply "$@")"
    [[ "$(field status "$APPLY_OUT")" == succeeded ]]
}
# baseline: no message or mailbox size limit written, mail server recreated, DMS default in the EHLO reply.
function baseline() {
    local entry dirty=0
    for entry in "$MESSAGE_FILE:$MESSAGE_KEY" "$MAILBOX_FILE:$MAILBOX_KEY"; do
        [[ -e "$STACK/mailserver/managed/start/${entry%%:*}" ]] || continue
        set_limits "${entry##*:}=@reset" || return 1
        dirty=1
    done
    [[ "$dirty" == 0 ]] || dms_recreate || return 1
    [[ "$(stack_size_text)" == "SIZE 10240000" ]]
}
function check_ss03() {
    need_stack SS-03 || return
    baseline || { record SS-03 failed "baseline (default SIZE 10240000) not reached"; return; }
    set_limits "$MESSAGE_KEY=52428800" || { record SS-03 failed "apply failed: $(brief "$APPLY_OUT")"; return; }
    if ! { mc restart mailserver >&2 && wait_healthy mailserver 300; }; then
        record SS-03 failed "mail server did not return after restart"; return
    fi
    settle || true
    local size states adoption summary file
    size="$(stack_size_text)"; file="$(start_value "$MESSAGE_FILE")"
    states="$(api states "$MESSAGE_KEY")"; adoption="$(field adoption "$states")"
    summary="$(api adoption)"
    if [[ "$size" == "SIZE 10240000" && "$file" == 52428800 && "$adoption" == recreate_pending && "$(field operator_step "$summary")" == shown ]]; then
        record SS-03 passed "after restart: $size, value file $file, adoption $adoption, operator step shown"
    else
        record SS-03 failed "after restart: $size, value file $file, adoption $adoption, operator step $(field operator_step "$summary")"
    fi
}
function check_ss04() {
    need_stack SS-04 || return
    baseline || { record SS-04 failed "baseline (default SIZE 10240000) not reached"; return; }
    set_limits "$MESSAGE_KEY=52428800" || { record SS-04 failed "apply failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-04 failed "mail server did not return after docker compose up -d --force-recreate mailserver"; return; }
    local size summary
    size="$(stack_size_text)"
    wait_adoption "$MESSAGE_KEY" effective; summary="$(api adoption)"
    if [[ "$size" == "SIZE 52428800" && "$(field "adoption.$MESSAGE_KEY" "$summary")" == effective &&
        "$(field recreate_evidence "$summary")" == None && "$(field reported_recreate "$summary")" == none ]]; then
        record SS-04 passed "after recreate: $size, adoption effective, recreate_evidence None, no recreation reported by the manager"
    else
        record SS-04 failed "after recreate: $size, adoption $(field "adoption.$MESSAGE_KEY" "$summary"), recreate_evidence $(field recreate_evidence "$summary"), reported $(field reported_recreate "$summary")"
    fi
}
function check_ss05() {
    need_stack SS-05 || return
    baseline || { record SS-05 failed "baseline (default SIZE 10240000) not reached"; return; }
    if ! { set_limits "$MESSAGE_KEY=52428800" && dms_recreate && [[ "$(stack_size_text)" == "SIZE 52428800" ]]; }; then
        record SS-05 failed "the value to reset was not in effect first: $(brief "$APPLY_OUT")"; return
    fi
    set_limits "$MESSAGE_KEY=@reset" || { record SS-05 failed "reset failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-05 failed "mail server did not return after the reset"; return; }
    local size states file
    size="$(stack_size_text)"; file="$(start_value "$MESSAGE_FILE")"
    wait_adoption "$MESSAGE_KEY" effective; states="$(api states "$MESSAGE_KEY")"
    if [[ "$file" == "<absent>" && "$(field value_source "$states")" == never_set && "$size" == "SIZE 10240000" &&
        "$(field adoption "$states")" == effective ]]; then
        record SS-05 passed "after reset and recreate: value file absent, value_source never_set, $size, adoption effective"
    else
        record SS-05 failed "after reset and recreate: value file $file, value_source $(field value_source "$states"), $size, adoption $(field adoption "$states")"
    fi
}
function check_ss06() {
    need_stack SS-06 || return
    set_limits spam.greylisting.enabled=true spam.learning.auto.enabled=true ||
        { record SS-06 failed "apply failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-06 failed "mail server did not return after the recreate"; return; }
    local detail="" ok=1 key states
    for key in spam.greylisting.enabled spam.learning.auto.enabled; do
        wait_adoption "$key" applied_unverified
        states="$(api states "$key")"
        detail+="$key: written $(field written "$states"), adoption $(field adoption "$states"), note [$(field adoption_note "$states")]; "
        [[ "$(field written "$states")" == known:True && "$(field adoption "$states")" == applied_unverified &&
            "$(field adoption_note "$states")" != none && -n "$(field adoption_note "$states")" ]] || ok=0
    done
    if [[ "$ok" == 1 ]]; then record SS-06 passed "$detail"; else record SS-06 failed "$detail"; fi
    set_limits spam.greylisting.enabled=@reset spam.learning.auto.enabled=@reset >/dev/null || true
}
# SS-07: only the pointer set of the mailserver service changes; the manager (and its schema) stays untouched.
function check_ss07() {
    need_stack SS-07 || return
    baseline || { record SS-07 failed "baseline (default SIZE 10240000) not reached"; return; }
    if ! { set_limits "$MESSAGE_KEY=52428800" && dms_recreate; }; then
        record SS-07 failed "value file could not be written first"; return
    fi
    local original="$WORK/docker-compose.original" manager_before manager_after dms_before dms_after size logs ok=0
    cp "$STACK/docker-compose.yml" "$original"
    if [[ "$(grep -c "${MAILBOX_FILE}__FILE" "$original")" != 1 ]]; then
        record SS-07 failed "the compose file does not carry exactly one ${MAILBOX_FILE}__FILE pointer"; return
    fi
    sed -i "/${MAILBOX_FILE}__FILE/d" "$STACK/docker-compose.yml"
    manager_before="$(mc ps --quiet manager)"
    (cd "$STACK" && mc up --detach --no-build >&2) && wait_healthy mailserver 300 || ok=2
    dms_before="$(mc ps --quiet mailserver)"
    cp "$original" "$STACK/docker-compose.yml"
    if [[ "$ok" == 0 ]] && (cd "$STACK" && mc up --detach --no-build >&2) && wait_healthy mailserver 300; then
        settle || true
        dms_after="$(mc ps --quiet mailserver)"; manager_after="$(mc ps --quiet manager)"
        size="$(stack_size_text)"; logs="$(docker logs "$(mc ps --quiet mailserver)" 2>&1)"
        if [[ "$dms_before" != "$dms_after" && "$manager_before" == "$manager_after" && "$size" == "SIZE 52428800" ]] &&
            grep -F "start/$MAILBOX_FILE" <<<"$logs" | grep -qi 'does not exist'; then
            ok=1
        fi
    fi
    if [[ "$ok" == 1 ]]; then
        record SS-07 passed "pointer set changed with an unchanged manager: mail server recreated, started with the existing value file ($size) and a warning for the new pointer without a file"
    else
        record SS-07 failed "mail server recreate with changed pointers did not hold (state $ok, size ${size:-unknown})"
    fi
    cp "$original" "$STACK/docker-compose.yml"
}
function add_second_mailbox() {
    [[ -n "$SECOND_USER" ]] && return 0
    local user="second@$GATE_DOMAIN" hash
    hash="$(mc exec -T mailserver doveadm pw -s SHA512-CRYPT -p "$(cat /proc/sys/kernel/random/uuid)" 2>/dev/null)"
    [[ "$hash" == "{SHA512-CRYPT}"* ]] || return 1
    # nocreat: with fs.protected_regular=2 a root O_CREAT open of the manager's file in the sticky managed/ is refused.
    printf '%s|%s\n' "$user" "$hash" |
        dd of="$STACK/mailserver/managed/postfix-accounts.cf" oflag=append conv=notrunc,nocreat status=none || return 1
    SECOND_USER="$user"
}
function quota_limit() {
    mc exec -T mailserver doveadm quota get -u "$1" 2>/dev/null |
        awk '{for (i = 1; i <= NF; i++) if ($i == "STORAGE") { print $(i + 2); exit }}'
}
function check_ss08() {
    need_stack SS-08 || return
    baseline || { record SS-08 failed "baseline (default SIZE 10240000) not reached"; return; }
    add_second_mailbox || { record SS-08 failed "the second mailbox could not be added"; return; }
    local plain="postmaster@$GATE_DOMAIN" own="$SECOND_USER" plain_kb own_kb states adoption detail
    set_limits "$MAILBOX_KEY=104857600" || { record SS-08 failed "mailbox limit apply failed: $(brief "$APPLY_OUT")"; return; }
    set_limits "mailbox.$own.quota=20971520" || { record SS-08 failed "quota apply failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-08 failed "mail server did not return after the recreate"; return; }
    plain_kb="$(quota_limit "$plain")"; own_kb="$(quota_limit "$own")"
    wait_adoption "$MAILBOX_KEY" applied_unverified
    states="$(api states "$MAILBOX_KEY")"; adoption="$(field adoption "$states")"
    detail="mailbox without own entry $plain: limit ${plain_kb:-none} kB; mailbox with own entry $own: limit ${own_kb:-none} kB; $MAILBOX_KEY adoption $adoption, running $(field running "$states")"
    # Observed on DMS 17.0.0: 104857600 B becomes 104 "M" (decimal MB read as MiB) = 106496 kB; exact MiB would be 102400.
    local description running
    description="$(cd "$REPO" && uv run --no-sync python -c 'from app.settings.registry import default_registry; print(default_registry().lookup("mail.mailbox_size_limit")[0].description)' 2>/dev/null)"
    running="$(field running "$states")"
    if [[ "$own_kb" == 20480 && "${plain_kb:-0}" -ge 102400 && "${plain_kb:-0}" -le 106496 && "$adoption" == applied_unverified &&
        "$running" == not_observable* && "$description" == *"keeps its own limit"* &&
        "$description" == *"effect on running mail is not observable"* ]]; then
        record SS-08 passed "own entry wins, default quota applies to the mailbox without one, running state not observable; registry description matches; $detail"
    else
        record SS-08 failed "the registry description or the observed quota facts do not match; $detail"
    fi
}
# wait_program <supervisor program> <status> [seconds]: polls the mail server's supervisor until the program shows the status.
function wait_program() {
    local deadline=$((SECONDS + ${3:-180}))
    while ((SECONDS < deadline)); do
        mc exec -T mailserver supervisorctl status "$1" 2>/dev/null | grep -Eq "^$1 +$2( |$)" && return 0
        sleep 5
    done
    return 1
}
# service_probe <switch> <key> <program> <process pattern>: one switched service after the recreate; the details are left in SERVICE_DETAIL.
SERVICE_DETAIL=""
function service_probe() {
    local switch="$1" key="$2" program="$3" states running processes
    SERVICE_DETAIL=""
    wait_adoption "$key" applied_unverified
    states="$(api states "$key")"
    running=0; wait_program "$program" RUNNING && running=1
    processes="$(mc exec -T mailserver pgrep -c -f "$4" 2>/dev/null || true)"
    SERVICE_DETAIL="$switch=true: start value $(start_value "$5"), written $(field written "$states"), adoption $(field adoption "$states"), supervisor $program $(mc exec -T mailserver supervisorctl status "$program" 2>/dev/null | awk '{print $2}'), processes ${processes:-0}"
    [[ "$(start_value "$5")" == 1 && "$(field written "$states")" == known:True && "$(field adoption "$states")" == applied_unverified &&
        "$running" == 1 && "${processes:-0}" -ge 1 ]]
}
# SS-16: each released service switch is written, the mail server is recreated, the service runs and its dependencies hold;
# a switch without a sound path stays refused. The switches are reset afterwards.
function check_ss16() {
    need_stack SS-16 || return
    local detail="" ok=1 refused postgrey_policy
    set_limits services.clamav.enabled=true services.postgrey.enabled=true ||
        { record SS-16 failed "apply failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-16 failed "mail server did not return after the recreate"; return; }
    service_probe services.clamav.enabled services.clamav.enabled clamav clamd ENABLE_CLAMAV || ok=0
    detail+="$SERVICE_DETAIL; "
    service_probe services.postgrey.enabled services.postgrey.enabled postgrey postgrey ENABLE_POSTGREY || ok=0
    detail+="$SERVICE_DETAIL; "
    # Dependencies: Postgrey is wired into Postfix's policy service chain; Rspamd, which the wizard started, still runs.
    postgrey_policy="$(mc exec -T mailserver postconf -h smtpd_recipient_restrictions 2>/dev/null | grep -c 'check_policy_service inet:127.0.0.1:10023')"
    wait_program rspamd RUNNING 30 || ok=0
    [[ "$postgrey_policy" -ge 1 ]] || ok=0
    detail+="postgrey policy service in the Postfix restrictions: ${postgrey_policy:-0}, rspamd $(mc exec -T mailserver supervisorctl status rspamd 2>/dev/null | awk '{print $2}'); "
    # A switch without a sound path is refused and writes nothing.
    # Only the manager's own refusal counts: a login failure, timeout or server error must not pass as a refusal.
    refused="$(api apply services.fail2ban.enabled=true 2>&1; true)"
    if [[ "$refused" != *unsupported_setting* || "$(field ready "$refused")" == true || "$(field status "$refused")" == succeeded ||
        -e "$STACK/mailserver/managed/start/ENABLE_FAIL2BAN" ]]; then
        ok=0
    fi
    detail+="services.fail2ban.enabled refused: $(brief "$refused")"
    if [[ "$ok" == 1 ]]; then record SS-16 passed "$detail"; else record SS-16 failed "$detail"; fi
    set_limits services.clamav.enabled=@reset services.postgrey.enabled=@reset >/dev/null || true
}
# SS-11 helpers. The plain container carries SSL_TYPE=self-signed so submission offers STARTTLS and AUTH.
GATE_SENDER="sender@example.test" ; GATE_ALIAS="alias@example.test" ; GATE_SENDER_PASSWORD=""
# gate_sender_account: a second account with a known password and one alias for it in the plain-container config.
function gate_sender_account() {
    [[ -n "$GATE_SENDER_PASSWORD" ]] && return 0
    local password hash
    password="Send-$(cat /proc/sys/kernel/random/uuid)-Cc3"
    hash="$(docker run --rm --entrypoint doveadm "$IMAGE" pw -s SHA512-CRYPT -p "$password" 2>/dev/null)"
    [[ "$hash" == "{SHA512-CRYPT}"* ]] || return 1
    printf '%s|%s\n' "$GATE_SENDER" "$hash" >>"$WORK/config/postfix-accounts.cf" || return 1
    printf '%s %s\n' "$GATE_ALIAS" "$GATE_SENDER" >"$WORK/config/postfix-virtual.cf" || return 1
    GATE_SENDER_PASSWORD="$password"
}
# submit_probe <envelope sender>: authenticated MAIL FROM on port 587 after STARTTLS; prints "auth=<235|other> mail=<reply code>".
function submit_probe() {
    local address token output
    address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    token="$(printf '\0%s\0%s' "$GATE_SENDER" "$GATE_SENDER_PASSWORD" | base64 -w0)"
    output="$(docker run --rm --network "$NET" --entrypoint timeout "$IMAGE" 90 bash -c '
        { sleep 3; printf "EHLO gate.example.test\r\n"; sleep 2; printf "AUTH PLAIN %s\r\n" "$2"; sleep 2
          printf "MAIL FROM:<%s>\r\n" "$3"; sleep 2; printf "QUIT\r\n"; sleep 1; } |
            openssl s_client -starttls smtp -connect "$0:587" -quiet 2>/dev/null' "$address" 587 "$token" "$1" 2>/dev/null | tr -d '\r')"
    printf 'auth=%s mail=%s' "$(awk '/^(235|535|5[0-9][0-9]) /{print $1; exit}' <<<"$output")" \
        "$(awk '/^235 /{seen = 1; next} seen && /^[2-5][0-9][0-9][ -]/{print $1; exit}' <<<"$output")"
}
# digest_of <command...>: the SHA-256 of a command's output inside the plain container, or "absent" for a failing command.
function digest_of() {
    local out
    out="$(docker exec "$NAME" bash -c "$1" 2>/dev/null)" || { printf absent; return; }
    sha256sum <<<"$out" | cut -c1-16
}
function tls_digest() {
    digest_of "{ postconf -n | grep -E '^(smtpd|smtp)_tls_.*(cipher|protocol)|^tls_.*cipherlist'; doveconf -n 2>/dev/null | grep -E '^ssl_(min_protocol|cipher_list)'; }"
}
# SS-11: the stage-3 start settings and the spoof protection, each observed at the service that owns it, against a
# changed and an unchanged start. The plain container carries no Rspamd, so the two Rspamd options use the compose stack.
function check_ss11() {
    gate_sender_account || { record SS-11 failed "the sender account could not be prepared"; return; }
    local own alias foreign plus before_foreign tls_default tls_changed detail="" ok=1 greet dnsbl sites
    start_dms SSL_TYPE=self-signed; wait_up || { record SS-11 failed "DMS did not start with the unchanged stage-3 defaults"; return; }
    before_foreign="$(submit_probe "foreign@other.test")"; tls_default="$(tls_digest)"
    greet="$(docker exec "$NAME" postconf -h postscreen_greet_action 2>/dev/null)"
    sites="$(docker exec "$NAME" postconf -h postscreen_dnsbl_sites 2>/dev/null)"
    detail+="defaults: foreign sender [$before_foreign], postscreen_greet_action [$greet], dnsbl sites [${sites:-none}]; "
    [[ "$before_foreign" == *mail=250 && "$greet" == enforce && -z "$sites" ]] || ok=0
    start_dms SSL_TYPE=self-signed SPOOF_PROTECTION=1 TLS_LEVEL=intermediate ENABLE_DNSBL=1 POSTSCREEN_ACTION=drop
    wait_up || { record SS-11 failed "DMS did not start with the stage-3 values: $detail"; return; }
    own="$(submit_probe "$GATE_SENDER")"; alias="$(submit_probe "$GATE_ALIAS")"
    foreign="$(submit_probe "foreign@other.test")"; plus="$(submit_probe "sender+gate@example.test")"
    detail+="spoof protection: own [$own], alias [$alias], foreign [$foreign], plus address [$plus] (documented, not asserted); "
    [[ "$own" == auth=235\ mail=250 && "$alias" == auth=235\ mail=250 && "$foreign" == auth=235\ mail=5* ]] || ok=0
    tls_changed="$(tls_digest)"
    detail+="tls.level: Postfix and Dovecot cipher or protocol settings $tls_default -> $tls_changed; "
    [[ "$tls_default" != "$tls_changed" && "$tls_changed" != absent ]] || ok=0
    greet="$(docker exec "$NAME" postconf -h postscreen_greet_action 2>/dev/null)"
    dnsbl="$(docker exec "$NAME" postconf -h postscreen_dnsbl_action 2>/dev/null)"
    sites="$(docker exec "$NAME" postconf -h postscreen_dnsbl_sites 2>/dev/null)"
    detail+="postscreen action drop: greet [$greet], dnsbl action [$dnsbl]; dnsbl sites [${sites:-none}]; "
    [[ "$greet" == drop && "$dnsbl" == drop && -n "$sites" ]] || ok=0
    check_ss11_rspamd || ok=0
    detail+="$SERVICE_DETAIL"
    if [[ "$ok" == 1 ]]; then record SS-11 passed "$detail"; else record SS-11 failed "$detail"; fi
}
# check_ss11_rspamd: spam.move_to_junk.enabled=false and spam.check_authenticated.enabled=true change what the stack's
# mail server installs for them; the observation is a digest of the owning file before and after, details in SERVICE_DETAIL.
function check_ss11_rspamd() {
    SERVICE_DETAIL=""
    ensure_stack || { SERVICE_DETAIL="compose stack unavailable: $STACK_REASON"; return 1; }
    local sieve='/usr/lib/dovecot/sieve-global/after/spam_to_junk.sieve' settings='/etc/rspamd/local.d/settings.conf'
    local junk_before auth_before junk_after auth_after ok=1
    junk_before="$(mc exec -T mailserver bash -c "sha256sum $sieve 2>/dev/null | cut -c1-16 || true")"
    auth_before="$(mc exec -T mailserver bash -c "sha256sum $settings 2>/dev/null | cut -c1-16 || true")"
    set_limits spam.move_to_junk.enabled=false spam.check_authenticated.enabled=true ||
        { SERVICE_DETAIL="apply failed: $(brief "$APPLY_OUT")"; return 1; }
    dms_recreate || { SERVICE_DETAIL="mail server did not return after the recreate"; return 1; }
    junk_after="$(mc exec -T mailserver bash -c "sha256sum $sieve 2>/dev/null | cut -c1-16 || true")"
    auth_after="$(mc exec -T mailserver bash -c "sha256sum $settings 2>/dev/null | cut -c1-16 || true")"
    wait_program rspamd RUNNING 60 || ok=0
    SERVICE_DETAIL="rspamd after recreate $(mc exec -T mailserver supervisorctl status rspamd 2>/dev/null | awk '{print $2}'); move_to_junk file [${junk_before:-absent}] -> [${junk_after:-absent}]; check_authenticated file [${auth_before:-absent}] -> [${auth_after:-absent}]"
    [[ "$junk_before" != "$junk_after" && "$auth_before" != "$auth_after" ]] || ok=0
    set_limits spam.move_to_junk.enabled=@reset spam.check_authenticated.enabled=@reset >/dev/null || true
    [[ "$ok" == 1 ]]
}
# SS-12 helpers. The sink is a second plain DMS container that owns external.test; the container under test forwards to it
# through a texthash transport map, so no DNS and no real external server is involved.
SINK_ADDRESS="sink@external.test"
SINK_SECOND="sink2@external.test"
function srs_secret_digest() {
    docker exec "$NAME" bash -c 'sha256sum /etc/postsrsd.secret | cut -c1-16' 2>/dev/null || printf absent
}
# start_sink: the receiving DMS container with one mailbox; prints nothing, returns 1 when it does not come up.
function start_sink() {
    local config="$WORK/config-sink" password hash
    mkdir -p "$config"
    password="Sink-$(cat /proc/sys/kernel/random/uuid)-Cc3"
    hash="$(docker run --rm --entrypoint doveadm "$IMAGE" pw -s SHA512-CRYPT -p "$password" 2>/dev/null)"
    [[ "$hash" == "{SHA512-CRYPT}"* ]] || return 1
    printf '%s|%s\n%s|%s\n' "$SINK_ADDRESS" "$hash" "$SINK_SECOND" "$hash" >"$config/postfix-accounts.cf"
    docker rm -f "$NAME-sink" >/dev/null 2>&1
    docker run -d --name "$NAME-sink" --network "$NET" -h mail.external.test -v "$config:/tmp/docker-mailserver" \
        -e ENABLE_RSPAMD=0 -e ENABLE_CLAMAV=0 -e ENABLE_AMAVIS=0 -e ENABLE_SPAMASSASSIN=0 -e ENABLE_OPENDKIM=0 \
        -e ENABLE_OPENDMARC=0 -e ENABLE_POLICYD_SPF=0 -e ENABLE_POSTGREY=0 -e ENABLE_FAIL2BAN=0 \
        -e POSTSCREEN_ACTION=ignore "$IMAGE" >/dev/null && wait_up "$NAME-sink"
}
# srs_config <ip of the sink>: config directory of the container under test; fwd@ forwards to the sink's mailbox.
function srs_config() {
    local config="$WORK/config-srs"
    mkdir -p "$config"
    cp "$WORK/config/postfix-accounts.cf" "$config/postfix-accounts.cf"
    printf 'fwd@example.test %s\n' "$SINK_ADDRESS" >"$config/postfix-virtual.cf"
    printf 'external.test smtp:[%s]:25\n' "$1" >"$config/gate-transport"
    printf 'transport_maps = texthash:/tmp/docker-mailserver/gate-transport\n' >"$config/postfix-main.cf"
    GATE_CONFIG="$config"
}
# inject_mail <envelope sender> <subject>: one message from the gate network to fwd@example.test on port 25.
function inject_mail() {
    local address; address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    docker run --rm --network "$NET" --entrypoint timeout "$IMAGE" 60 bash -c '
        exec 3<>"/dev/tcp/$0/25" || exit 2
        cr="$(printf "\r")"
        reply() { local line; while IFS= read -r line <&3; do line="${line%"$cr"}"; [[ "$line" == "$1"* ]] || exit 3; [[ "${line:3:1}" == "-" ]] || return 0; done; exit 3; }
        say() { printf "%s\r\n" "$1" >&3; }
        reply 220; say "EHLO gate.example.test"; reply 250
        say "MAIL FROM:<$1>"; reply 250; say "RCPT TO:<fwd@example.test>"; reply 250
        say DATA; reply 354
        say "From: <$1>"; say "To: <fwd@example.test>"; say "Subject: $2"; say ""; say "gate message"; say "."; reply 250
        say QUIT' "$address" "$1" "$2" >/dev/null 2>&1
}
# sink_return_path <subject>: the Return-Path line of the delivered message, after waiting up to 90 s for it.
function sink_return_path() {
    local _ out
    for _ in $(seq 1 30); do
        out="$(docker exec "$NAME-sink" bash -c "grep -l -s 'Subject: $1' /var/mail/external.test/sink/new/* /var/mail/external.test/sink/cur/* 2>/dev/null | head -n1 | xargs -r grep -m1 '^Return-Path:'" 2>/dev/null | tr -d '\r')"
        [[ -n "$out" ]] && { printf '%s' "$out"; return 0; }
        sleep 3
    done
    return 1
}
# SS-12: SRS on forwarded mail. Rewritten envelope, excluded domain left alone, sender classes in Postfix, and the SRS
# secret across a recreate of the container (new container, same /var/mail-state volume); an empty state volume must give another secret.
function check_ss12() {
    local ip detail="" ok=1 secret_one secret_two secret_fresh rp_rewritten rp_excluded rp_other classes
    start_sink || { record SS-12 failed "the receiving sink container did not start"; return; }
    ip="$(docker inspect "$NAME-sink" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    srs_config "$ip"
    GATE_DOCKER_ARGS=(-v "$NAME-state-a:/var/mail-state")
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore ENABLE_SRS=1 SRS_SENDER_CLASSES=envelope_sender,header_sender
    wait_up || { record SS-12 failed "DMS did not start with ENABLE_SRS=1"; GATE_CONFIG="" ; GATE_DOCKER_ARGS=(); return; }
    secret_one="$(srs_secret_digest)"
    classes="$(docker exec "$NAME" postconf -h sender_canonical_classes 2>/dev/null)"
    inject_mail "outsider@origin.test" "srs-first" || ok=0
    rp_rewritten="$(sink_return_path srs-first)" || ok=0
    detail+="envelope sender rewritten: [${rp_rewritten:-no message}], sender_canonical_classes [$classes], secret $secret_one; "
    [[ "$rp_rewritten" == "Return-Path: <SRS"[01][=+]* && "$classes" == *header_sender* && "$secret_one" != absent ]] || ok=0
    # A new container on the same state volume; SRS_EXCLUDE_DOMAINS is added to show that the list acts.
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore ENABLE_SRS=1 SRS_EXCLUDE_DOMAINS=origin.test
    wait_up || { record SS-12 failed "DMS did not start after the recreate: $detail"; GATE_CONFIG="" ; GATE_DOCKER_ARGS=(); return; }
    secret_two="$(srs_secret_digest)"
    inject_mail "outsider@origin.test" "srs-excluded" || ok=0
    inject_mail "other@elsewhere.test" "srs-other" || ok=0
    rp_excluded="$(sink_return_path srs-excluded)" || ok=0
    rp_other="$(sink_return_path srs-other)" || ok=0
    detail+="after the recreate: secret $secret_two, excluded domain [${rp_excluded:-no message}], other domain [${rp_other:-no message}]; "
    [[ "$secret_two" == "$secret_one" && "$rp_excluded" == "Return-Path: <outsider@origin.test>" && "$rp_other" == "Return-Path: <SRS"[01][=+]* ]] || ok=0
    # Control: an empty state volume makes DMS generate another secret, so the equality above can fail.
    GATE_DOCKER_ARGS=(-v "$NAME-state-b:/var/mail-state")
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore ENABLE_SRS=1
    wait_up || { record SS-12 failed "DMS did not start on an empty state volume: $detail"; GATE_CONFIG="" ; GATE_DOCKER_ARGS=(); return; }
    secret_fresh="$(srs_secret_digest)"
    detail+="empty state volume: secret $secret_fresh"
    [[ "$secret_fresh" != absent && "$secret_fresh" != "$secret_one" ]] || ok=0
    GATE_CONFIG="" ; GATE_DOCKER_ARGS=()
    if [[ "$ok" == 1 ]]; then record SS-12 passed "$detail"; else record SS-12 failed "$detail"; fi
}
# submit_mail <subject>: an authenticated message from GATE_SENDER to the sink mailbox on port 587 after STARTTLS; prints the reply to DATA.
function submit_mail() {
    local address token
    address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    token="$(printf '\0%s\0%s' "$GATE_SENDER" "$GATE_SENDER_PASSWORD" | base64 -w0)"
    docker run --rm --network "$NET" --entrypoint timeout "$IMAGE" 90 bash -c '
        { sleep 3; printf "EHLO gate.example.test\r\n"; sleep 2; printf "AUTH PLAIN %s\r\n" "$2"; sleep 2
          printf "MAIL FROM:<%s>\r\n" "$3"; sleep 1; printf "RCPT TO:<%s>\r\n" "$4"; sleep 1; printf "DATA\r\n"; sleep 1
          printf "From: <%s>\r\nTo: <%s>\r\nSubject: %s\r\n\r\ngate message\r\n.\r\n" "$3" "$4" "$5"; sleep 3; printf "QUIT\r\n"; sleep 1; } |
            openssl s_client -starttls smtp -connect "$0:587" -quiet 2>/dev/null' "$address" 587 "$token" "$GATE_SENDER" "$SINK_ADDRESS" "$1" 2>/dev/null |
        tr -d '\r' | grep -m1 -E '^(250 .*queued|[45][0-9][0-9] )'
}
# sink_has <subject>: whether the sink mailbox holds the message right now, without waiting.
function sink_has() {
    docker exec "$NAME-sink" bash -c "grep -l -s 'Subject: $1' /var/mail/external.test/sink/new/* /var/mail/external.test/sink/cur/* 2>/dev/null | head -n1 | grep -q ." 2>/dev/null
}
# SS-13: DEFAULT_RELAY_HOST without credentials. Without it the message never reaches the sink (no DNS on the gate network);
# with [sink ip]:25 Postfix relays it there; without it again, relayhost is empty and the default is back.
function check_ss13() {
    local ip detail="" ok=1 relay relayhost reply returned
    gate_sender_account || { record SS-13 failed "the sender account could not be prepared"; return; }
    start_sink || { record SS-13 failed "the receiving sink container did not start"; return; }
    ip="$(docker inspect "$NAME-sink" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    relay="[$ip]:25"
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore
    wait_up || { record SS-13 failed "DMS did not start without a relay host"; return; }
    relayhost="$(docker exec "$NAME" postconf -h relayhost 2>/dev/null)"
    reply="$(submit_mail relay-control)"
    sleep 15
    detail+="without a relay: relayhost [${relayhost:-empty}], submission [${reply:-no reply}], sink received it [$(sink_has relay-control && echo yes || echo no)]; "
    [[ -z "$relayhost" && "$reply" == 250* ]] && ! sink_has relay-control || ok=0
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore "DEFAULT_RELAY_HOST=$relay"
    wait_up || { record SS-13 failed "DMS did not start with the relay host: $detail"; return; }
    relayhost="$(docker exec "$NAME" postconf -h relayhost 2>/dev/null)"
    reply="$(submit_mail relay-delivered)"
    returned="$(sink_return_path relay-delivered)" || returned=""
    detail+="with DEFAULT_RELAY_HOST=$relay: relayhost [${relayhost:-empty}], submission [${reply:-no reply}], Return-Path at the sink [${returned:-none}]; "
    [[ "$relayhost" == "$relay" && "$reply" == 250* && "$returned" == "Return-Path: <$GATE_SENDER>" ]] || ok=0
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore
    wait_up || { record SS-13 failed "DMS did not start after the withdrawal: $detail"; return; }
    relayhost="$(docker exec "$NAME" postconf -h relayhost 2>/dev/null)"
    detail+="after the withdrawal: relayhost [${relayhost:-empty}]"
    [[ -z "$relayhost" ]] || ok=0
    if [[ "$ok" == 1 ]]; then record SS-13 passed "$detail"; else record SS-13 failed "$detail"; fi
}
# SS-15A helpers. The report scripts are written at start from the report variables; running them by hand replaces waiting
# for the cron or log rotation trigger. The cron file names and the way the scripts read the recipient list are from memory of DMS.
# report_round <tag> <variable=text ...>: start DMS with the variables, run the generated daily report scripts, print the sink
# mailboxes that received a message from the round's sender (1, 2, both or none).
function report_round() {
    local tag="$1" got="" user mailbox; shift
    start_dms SSL_TYPE=self-signed POSTSCREEN_ACTION=ignore "PFLOGSUMM_SENDER=p-$tag@example.test" \
        "LOGWATCH_SENDER=w-$tag@example.test" "$@"
    wait_up || { printf 'no-start'; return; }
    docker exec "$NAME" bash -c "for f in \$(grep -rlE 'postfix-summary|logwatch' /etc/cron.daily 2>/dev/null); do bash \"\$f\"; done" >/dev/null 2>&1
    sleep 45
    for user in "$SINK_ADDRESS:1" "$SINK_SECOND:2"; do
        mailbox="${user%%:*}"
        docker exec "$NAME-sink" bash -c "grep -l -s -E '(From|Sender): .*[pw]-$tag@example.test' /var/mail/external.test/${mailbox%@*}/new/* /var/mail/external.test/${mailbox%@*}/cur/* 2>/dev/null | head -n1 | grep -q ." 2>/dev/null &&
            got+="${user##*:}"
    done
    printf '%s' "${got:-none}"
}
# SS-15A: which separator of a recipient list reaches every address, before the registry carries the lists (Requirement 10.2).
# The registry and the start set use the comma. REPORT_RECIPIENT is a single address in the registry; a list is only measured.
function check_ss15A() {
    local ip detail="" ok=1 separator pair result both
    start_sink || { record SS-15A failed "the receiving sink container did not start"; return; }
    ip="$(docker inspect "$NAME-sink" --format "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}")"
    srs_config "$ip"
    for separator in "," ";"; do
        pair="$SINK_ADDRESS$separator$SINK_SECOND"
        result="$(report_round "pf$RANDOM" "PFLOGSUMM_TRIGGER=daily_cron" "PFLOGSUMM_RECIPIENT=$pair")"
        detail+="PFLOGSUMM_RECIPIENT separator [$separator]: delivered to [$result]; "
        [[ "$separator" != "," || "$result" == 12 ]] || ok=0
        result="$(report_round "lw$RANDOM" "LOGWATCH_INTERVAL=daily" "LOGWATCH_RECIPIENT=$pair")"
        detail+="LOGWATCH_RECIPIENT separator [$separator]: delivered to [$result]; "
        [[ "$separator" != "," || "$result" == 12 ]] || ok=0
    done
    result="$(report_round "rs$RANDOM" "LOGWATCH_INTERVAL=daily" "REPORT_RECIPIENT=$SINK_ADDRESS")"
    detail+="REPORT_RECIPIENT single address: delivered to [$result]; "
    [[ "$result" == 1 ]] || ok=0
    both="$(report_round "rl$RANDOM" "LOGWATCH_INTERVAL=daily" "REPORT_RECIPIENT=$SINK_ADDRESS,$SINK_SECOND")"
    detail+="REPORT_RECIPIENT as a comma list (measured only): delivered to [$both]"
    GATE_CONFIG=""
    if [[ "$ok" == 1 ]]; then record SS-15A passed "$detail"; else record SS-15A failed "$detail"; fi
}
# SS-15B: reports and log rotation set through the manager. The rotation settings show in the rotation configuration and a
# forced rotation, the report reaches a local mailbox, and a reset brings the DMS defaults back.
function rotation_config() {
    mc exec -T mailserver bash -c 'grep -rhE "^[[:space:]]*(daily|weekly|monthly|rotate [0-9]+)[[:space:]]*$" /etc/logrotate.d/maillog 2>/dev/null | tr -s " " | paste -sd,'
}
function check_ss15B() {
    need_stack SS-15B || return
    local recipient="postmaster@$GATE_DOMAIN" sender="reports@$GATE_DOMAIN" detail="" ok=1 config rotated delivered key
    local keys=(reports.pflogsumm.trigger reports.pflogsumm.recipient reports.pflogsumm.sender reports.logwatch.interval
        reports.logwatch.recipient logs.rotation.interval logs.rotation.count)
    set_limits reports.pflogsumm.trigger=daily_cron "reports.pflogsumm.recipient=list:$recipient" "reports.pflogsumm.sender=$sender" \
        reports.logwatch.interval=daily "reports.logwatch.recipient=list:$recipient" logs.rotation.interval=daily logs.rotation.count=2 ||
        { record SS-15B failed "apply failed: $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-15B failed "mail server did not return after the recreate"; return; }
    config="$(rotation_config)"
    mc exec -T mailserver bash -c 'logrotate -f /etc/logrotate.d/maillog' >/dev/null 2>&1
    rotated="$(mc exec -T mailserver bash -c 'ls /var/log/mail/ 2>/dev/null | grep -cE "^mail\.log\.[0-9]+"' 2>/dev/null)"
    mc exec -T mailserver bash -c "for f in \$(grep -rlE 'postfix-summary|logwatch' /etc/cron.daily 2>/dev/null); do bash \"\$f\"; done" >/dev/null 2>&1
    sleep 45
    delivered="$(mc exec -T mailserver bash -c "grep -l -s -E '(From|Sender): .*$sender' /var/mail/$GATE_DOMAIN/postmaster/new/* /var/mail/$GATE_DOMAIN/postmaster/cur/* 2>/dev/null | wc -l")"
    detail+="rotation config [$config], rotated files [${rotated:-0}], report messages from $sender in the mailbox [${delivered:-0}]; "
    [[ "$config" == *daily* && "$config" == *"rotate 2"* && "${rotated:-0}" -ge 1 && "${delivered:-0}" -ge 1 ]] || ok=0
    for key in "${keys[@]}"; do
        wait_adoption "$key" applied_unverified || { detail+="$key adoption not applied_unverified; "; ok=0; }
    done
    set_limits "${keys[@]/%/=@reset}" || { record SS-15B failed "reset failed: $detail $(brief "$APPLY_OUT")"; return; }
    dms_recreate || { record SS-15B failed "mail server did not return after the reset: $detail"; return; }
    config="$(rotation_config)"
    detail+="after the reset: rotation config [$config], value files $(find "$STACK/mailserver/managed/start" -maxdepth 1 -type f \( -name 'PFLOGSUMM_*' -o -name 'LOGWATCH_*' -o -name 'LOGROTATE_*' \) | wc -l) of the report group"
    [[ "$config" == *weekly* && "$config" == *"rotate 4"* ]] || ok=0
    if [[ "$ok" == 1 ]]; then record SS-15B passed "$detail"; else record SS-15B failed "$detail"; fi
}
# SS-10: a host-side sampler reads both value files while coupled batches are written in both directions.
function check_ss10() {
    need_stack SS-10 || return
    baseline || { record SS-10 failed "baseline (default SIZE 10240000) not reached"; return; }
    local low=("$MESSAGE_KEY=10240000" "$MAILBOX_KEY=20480000") high=("$MESSAGE_KEY=52428800" "$MAILBOX_KEY=104857600")
    set_limits "${low[@]}" || { record SS-10 failed "initial pair could not be staged: $(brief "$APPLY_OUT")"; return; }
    local stop="$WORK/sampler.stop" samples="$WORK/sampler.out" pid
    rm -f "$stop"
    sampler >"$samples" &
    pid=$!
    # One api.py process signs in once and runs all six applies; a login per apply hits the manager's login rate limit.
    APPLY_OUT="$(api apply-rounds 3 "${high[*]}" "${low[*]}")" || {
        touch "$stop"; wait "$pid"
        record SS-10 failed "coupled batches: $(brief "$APPLY_OUT")"; return
    }
    touch "$stop"; wait "$pid"
    local total invalid pairs
    total="$(awk '{n += $3} END {print n + 0}' "$samples")"
    invalid="$(awk '!($1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/) || !($2 == 0 || ($1 > 0 && $2 >= $1)) {print $1 "/" $2 " x" $3}' "$samples" | paste -sd'|')"
    pairs="$(awk '{print $1 "/" $2 " x" $3}' "$samples" | paste -sd'|')"
    if ! dms_recreate; then record SS-10 failed "mail server did not return with the final pair"; return; fi
    local effective
    effective="$(mc exec -T mailserver postconf -h message_size_limit mailbox_size_limit 2>/dev/null | paste -sd'/')"
    if [[ -z "$invalid" && "$total" -ge 100 && "$effective" == "10240000/20480000" ]] &&
        grep -q '^10240000 20480000 ' "$samples" && grep -q '^52428800 104857600 ' "$samples"; then
        record SS-10 passed "6 coupled batches, $total stable samples, no invalid pair seen [$pairs]; DMS reads $effective (sampling, not exhaustive)"
    else
        record SS-10 failed "invalid pairs [${invalid:-none}], $total samples, pairs [$pairs], DMS reads ${effective:-unknown}"
    fi
}
# sampler: prints "<message> <mailbox> <count>" per distinct stable pair until the stop file exists.
function sampler() {
    uv run --no-sync python - "$STACK/mailserver/managed/start" "$WORK/sampler.stop" "$MESSAGE_FILE" "$MAILBOX_FILE" <<'PY'
import pathlib, sys, time
start, stop = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
message_name, mailbox_name = sys.argv[3:5]
def read(name, default):
    try:
        text = (start / name).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return default
    return int(text) if text.isascii() and text.isdecimal() else text
seen = {}
while not stop.exists():
    # b1 m1 b2 m2: a pair counts only when each value held across its two reads, so both held at one moment.
    b1, m1, b2, m2 = (read(mailbox_name, 0), read(message_name, 10240000), read(mailbox_name, 0), read(message_name, 10240000))
    if b1 == b2 and m1 == m2:
        seen[(m1, b1)] = seen.get((m1, b1), 0) + 1
    time.sleep(0.0005)
for (message, mailbox), count in seen.items():
    print(message, mailbox, count)
PY
}
function write_results() {
    local manager="${GATE_MANAGER_IMAGE:-the release image of the Compose file}" class="${GATE_EVIDENCE_CLASS:-}"
    [[ -n "$class" ]] || class="real DMS $1; manager: $manager"
    # The manager image tag is mutable; the source revision and the image id pin what was actually measured.
    local revision image_id
    revision="$(git -C "$REPO" rev-parse HEAD 2>/dev/null || printf unknown)"
    [[ -z "$(git -C "$REPO" status --porcelain 2>/dev/null)" ]] || revision+="+uncommitted"
    image_id="$(docker image inspect --format '{{.Id}}' "${GATE_MANAGER_IMAGE:-}" 2>/dev/null || printf unknown)"
    uv run --no-sync python - "$OUTPUT" "$1" "$IMAGE" "${START_SETTINGS_GATE_OUTPUT:+custom}" "$manager" "$class" "$revision" "$image_id" "${RESULTS[@]}" <<'PY'
import datetime, json, pathlib, sys
target, version, image, custom, manager, evidence, revision, image_id, *flat = sys.argv[1:]
checks = [{"id": flat[i], "status": flat[i + 1], "detail": flat[i + 2]} for i in range(0, len(flat), 3)]
document = {"schema_version": 1, "dms_version": version, "image": image,
            "manager_image": manager, "manager_image_id": image_id, "manager_revision": revision, "evidence_class": evidence,
            "finished_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"), "checks": checks}
pathlib.Path(target).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
# The evaluated gate result carries the same document as its start_settings section (evaluate.py rewrites that file).
summary = pathlib.Path(target).with_name(f"gate-result-{version}.json")
if not custom and summary.is_file():
    result = json.loads(summary.read_text(encoding="utf-8"))
    result["start_settings"] = document
    summary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
}
function main() {
    [[ "${1:-}" == -h || "${1:-}" == --help ]] && { usage; return 0; }
    [[ $# -ge 1 ]] || { usage >&2; return 2; }
    local version="$1" tool check selected=(); shift
    GATE_VERSION="$version"
    for tool in "${DEPENDENCIES[@]}"; do command -v "$tool" >/dev/null || { printf 'missing: %s\n' "$tool" >&2; return 2; }; done
    for check in "${@:-${KNOWN_CHECKS[@]}}"; do
        [[ " ${KNOWN_CHECKS[*]} " == *" $check "* ]] || { printf 'unknown check: %s\n' "$check" >&2; return 2; }
        selected+=("$check")
    done
    IMAGE="$(pinned_image "$version")" || return 2
    OUTPUT="${START_SETTINGS_GATE_OUTPUT:-$REPO/.agents/contracts/integration/start-settings-gate-$version.json}"
    WORK="$(mktemp -d)" || { printf 'could not create the start-settings gate work directory\n' >&2; return 2; }
    trap cleanup EXIT
    mkdir -p "$WORK/config"
    cat >"$WORK/config/postfix-accounts.cf" <<'ACCOUNT'
user@example.test|{SHA512-CRYPT}$6$abcdefgh$IFuPyYjKB5W9g2X5gBYDZMYTdWuIh8NgtMqCU5lVfOKCsp0YQhrDdRBdD8hV8GQrWl3.0oE3bEkkNHQ0bKLZW1
ACCOUNT
    docker network create --internal "$NET" >/dev/null || return 2
    for check in "${KNOWN_CHECKS[@]}"; do
        if [[ " ${selected[*]} " == *" $check "* ]]; then "check_ss${check#SS-}"; else record "$check" not_run "not selected"; fi
    done
    write_results "$version" || return 2
    return "$FAILED"
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; exit $?; fi
