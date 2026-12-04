#!/usr/bin/env bash
#
# tools/integration-gate/start-settings/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Start_Settings proof against the pinned DMS image (.kiro/specs/dms-parameter, gate SS-xx). Uses valid values
# only; the gate may use Docker, the manager never does. Prints PASS/FAIL/NOT_RUN lines and writes a result file.
# Usage: tools/integration-gate/start-settings/run.sh <dms-version> [check ...]   (checks: SS-01 SS-02 SS-09)

DEPENDENCIES=(docker uv timeout)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../../.." && pwd)"
KNOWN_CHECKS=(SS-01 SS-02 SS-09)
START="/tmp/docker-mailserver/managed/start"
WORK="" ; NET="start-settings-gate-$$" ; NAME="start-settings-gate-$$" ; IMAGE="" ; OUTPUT=""
RESULTS=()
FAILED=0

function usage() {
    printf 'Usage: %s <dms-version> [check ...]\n' "${0##*/}"
    printf 'Runs the Start_Settings gate checks (default: all of %s) against the image pinned in\n' "${KNOWN_CHECKS[*]}"
    printf 'app/adapters/dms_release.json. Set START_SETTINGS_GATE_OUTPUT to override the result file.\n'
}
function cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1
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
        -v "$WORK/config:/tmp/docker-mailserver" -v "$managed:/tmp/docker-mailserver/managed:ro" \
        -e ENABLE_RSPAMD=0 -e ENABLE_CLAMAV=0 -e ENABLE_AMAVIS=0 -e ENABLE_SPAMASSASSIN=0 -e ENABLE_OPENDKIM=0 \
        -e ENABLE_OPENDMARC=0 -e ENABLE_POLICYD_SPF=0 -e ENABLE_POSTGREY=0 -e ENABLE_FAIL2BAN=0 \
        "${pointer[@]}" "$IMAGE" >/dev/null
}
function wait_up() {
    local _
    for _ in $(seq 1 90); do
        docker logs "$NAME" 2>&1 | grep -q 'is up and running' && return 0
        [[ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" == true ]] || return 1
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
        printf "EHLO gate.example.test\r\n" >&3
        while IFS= read -r line <&3; do printf "%s\n" "${line%"$cr"}"; [[ "$line" == "250 "* ]] && break; done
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
    local postconf reply
    postconf="$(docker exec "$NAME" postconf message_size_limit mailbox_size_limit virtual_mailbox_limit 2>&1 | paste -sd';')"
    reply="$(ehlo 587)"
    record SS-09 passed "started; $postconf; EHLO 587 SIZE lines [$(size_lines "$reply" | paste -sd'|')]"
}
function write_results() {
    uv run --no-sync python - "$OUTPUT" "$1" "$IMAGE" "${RESULTS[@]}" <<'PY'
import datetime, json, pathlib, sys
target, version, image, *flat = sys.argv[1:]
checks = [{"id": flat[i], "status": flat[i + 1], "detail": flat[i + 2]} for i in range(0, len(flat), 3)]
document = {"schema_version": 1, "dms_version": version, "image": image,
            "finished_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"), "checks": checks}
pathlib.Path(target).write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
PY
}
function main() {
    [[ "${1:-}" == -h || "${1:-}" == --help ]] && { usage; return 0; }
    [[ $# -ge 1 ]] || { usage >&2; return 2; }
    local version="$1" tool check selected=(); shift
    for tool in "${DEPENDENCIES[@]}"; do command -v "$tool" >/dev/null || { printf 'missing: %s\n' "$tool" >&2; return 2; }; done
    for check in "${@:-${KNOWN_CHECKS[@]}}"; do
        [[ " ${KNOWN_CHECKS[*]} " == *" $check "* ]] || { printf 'unknown check: %s\n' "$check" >&2; return 2; }
        selected+=("$check")
    done
    IMAGE="$(pinned_image "$version")" || return 2
    OUTPUT="${START_SETTINGS_GATE_OUTPUT:-$REPO/.agents/contracts/integration/start-settings-gate-$version.json}"
    WORK="$(mktemp -d)"; trap cleanup EXIT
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
