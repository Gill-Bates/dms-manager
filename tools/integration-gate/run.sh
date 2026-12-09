#!/usr/bin/env bash
#
# tools/integration-gate/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Purpose: Run the integration gate against one pinned DMS version; the JSON report goes to stdout.

DEPENDENCIES=(docker setsid mount umount findmnt)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=tools/integration-gate/resolve-digest.sh
source "$SCRIPT_DIR/resolve-digest.sh"
COMPOSE=()
CHILD_PID=""
ADMIN_PID=""
ACTION_KNOWN=1
HOST_DIR=""

function usage() {
    cat <<'USAGE'
Usage: tools/run-limited.sh tools/integration-gate/run.sh <dms-version> [--log-prepared] > report.json

Builds the runner, starts the unchanged official DMS image on an internal network, runs the gate
cases and removes its containers, networks and volumes again, also on SIGINT and SIGTERM.

Supported DMS versions: those pinned in app/adapters/dms_release.json
While the runner works, this script acts as the external DMS administrator: it executes a fixed
set of actions (setup commands, restart, recreate) on its own throwaway stack on request.
--log-prepared adds the real dms-prepare job (manager image, its capability and mount) on the host log
directory before DMS starts and reads the log as the manager user; the log cases get the prefix prepared-.
Environment: GATE_ENABLE_RSPAMD (default 0) is passed to DMS as ENABLE_RSPAMD.
Model M2b needs root for a temporary nosymfollow host mount (removed on exit).
Exit codes: 0 no operation failed (not a gate verdict); 1 an operation failed or timed out;
2 usage or setup error; 130/143 interrupted.
Dependencies: docker with the compose plugin, setsid, mount, umount, findmnt
USAGE
    exit 2
}

function main() {
    (( $# == 1 || $# == 2 )) || usage
    [[ "$1" == "-h" || "$1" == "--help" ]] && usage
    local version="$1" digest log_prepared=0 services=(config-init)
    if (( $# == 2 )); then
        [[ "$2" == "--log-prepared" ]] || usage
        log_prepared=1
        services+=(log-prepare)
    fi
    digest="$(resolve_digest "$version")" || exit 2
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    if [[ -z "${DMS_MANAGER_RUN_LIMITED:-}" ]]; then
        printf 'Error: start through tools/run-limited.sh\n' >&2
        exit 2
    fi

    export DMS_VERSION="$version" DMS_DIGEST="$digest"
    read -r GATE_RSPAMD_PASSWORD </proc/sys/kernel/random/uuid
    export GATE_RSPAMD_PASSWORD
    prepare_host_dir || exit 2
    export GATE_HOST_DIR="$HOST_DIR"
    COMPOSE=(docker compose --project-name "dms-gate-inv-$$" --file "$SCRIPT_DIR/compose.yaml" --profile run)
    (( ! log_prepared )) || COMPOSE+=(--file "$SCRIPT_DIR/compose.log-prepared.yaml")
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    # A bind mount like the production one, so Docker's first-use copy of image content cannot touch it.
    (( ! log_prepared )) || mkdir -p "$HOST_DIR/logs" || exit 2

    run_step "${COMPOSE[@]}" build "${services[@]}" >&2 || exit 2
    if ! run_step "${COMPOSE[@]}" up --detach --wait --wait-timeout 300 dms >&2; then
        "${COMPOSE[@]}" logs --no-color --tail 60 "${services[@]}" dms >&2
        exit 2
    fi
    serve_external_requests </dev/null >&2 &
    ADMIN_PID=$!
    run_step "${COMPOSE[@]}" run --rm -T --no-deps runner
}

# Requests are empty files named .gate-req-<id>-<action> in managed/; only the fixed actions below
# are ever run. DMS mounts managed/ read-only, so the host side renames and answers them.
function serve_external_requests() {
    local stop=0 request
    trap 'stop=1' TERM
    while (( ! stop )); do
        for request in "$HOST_DIR"/managed/.gate-req-*; do
            [[ -e "$request" ]] || continue
            handle_request "${request##*/}"
        done
        sleep 0.5
    done
}
# The rename claims the request atomically: a request the runner withdrew after its timeout can
# no longer be claimed and is never run. Every claimed request gets exactly one answer file.
function handle_request() {
    local name="$1" id action managed="$HOST_DIR/managed" answer=fail
    if [[ ! "$name" =~ ^\.gate-req-([0-9a-f]{32})-([a-z-]+)$ ]]; then
        rm -f "$managed/$name"
        return 0
    fi
    id="${BASH_REMATCH[1]}" action="${BASH_REMATCH[2]}"
    mv -T "$managed/$name" "$managed/.gate-run-$id" 2>/dev/null || return 0
    ACTION_KNOWN=1
    if run_action "$action"; then
        answer=ok
    elif (( ! ACTION_KNOWN )); then
        answer=unknown
    fi
    : >"$managed/.gate-$answer-$id"
    rm -f "$managed/.gate-run-$id"
}
# Returns the status of the action; unknown names set ACTION_KNOWN=0.
function run_action() {
    case "$1" in
    add-append) in_dms dms_setup_account add ext-append@external.example.test ;;
    add-concurrent) in_dms dms_setup_account add ext-concurrent@external.example.test ;;
    update) in_dms dms_setup_account update ext-update@external.example.test ;;
    check-hooks) in_dms dms_check_hooks ;;
    check-links) in_dms dms_check_links ;;
    check-readonly) in_dms dms_check_readonly ;;
    symlink-blocked) in_dms dms_symlink_blocked ;;
    read-sample) in_dms dms_read_sample ;;
    host-append) host_append >/dev/null ;;
    plant-canary) in_dms dms_plant_canary ;;
    canary-modified) in_dms dms_canary_modified ;;
    rspamd-unpublished) rspamd_unpublished >/dev/null ;;
    rotate-logs) in_dms dms_rotate_logs ;;
    restart) restart_dms >/dev/null ;;
    recreate) recreate_dms 10240000 >/dev/null ;;
    recreate-setting) recreate_dms 20480000 >/dev/null ;;
    *)
        ACTION_KNOWN=0
        return 1
        ;;
    esac
}
# Runs the named function inside DMS as root.
function in_dms() {
    local definition call
    definition="$(declare -f "$1")" || definition=""
    printf -v call '%q ' "$@"
    "${COMPOSE[@]}" exec -T dms bash -c "$definition
cd /
$call" >/dev/null
}
function host_append() {
    printf '%s\n' 'ext-host@external.example.test|{SHA512-CRYPT}!' >>"$HOST_DIR/managed/postfix-accounts.cf"
}
function dms_setup_account() {
    setup email "$1" "$2" "$(cat /proc/sys/kernel/random/uuid)"
}

function dms_check_links() {
    local file
    for file in /tmp/docker-mailserver/*.cf; do
        test -L "$file" || return 1
    done
}

function dms_check_hooks() {
    local file
    for file in user-patches.sh postfix-main.cf postfix-master.cf dovecot.cf; do
        test ! -e "/tmp/docker-mailserver/$file" && test ! -L "/tmp/docker-mailserver/$file" || return 1
    done
}

function dms_check_readonly() {
    local file
    for file in /tmp/docker-mailserver/gate-probe /tmp/docker-mailserver/managed/gate-probe; do
        ! touch "$file" 2>/dev/null || return 1
    done
    findmnt -no OPTIONS /tmp/docker-mailserver/managed | grep -q nosymfollow &&
        findmnt -no OPTIONS /tmp/docker-mailserver/managed | grep -qw ro &&
        findmnt -no OPTIONS /tmp/docker-mailserver | grep -qw ro
}
function dms_symlink_blocked() {
    local out
    out="$(cat /tmp/docker-mailserver/managed/postfix-virtual.cf 2>&1 >/dev/null)"
    [[ "$out" == *"Too many levels"* ]]
}
# Reads the account file for 10 s; an empty file or one without final newline is a torn read.
function dms_read_sample() {
    local end=$((SECONDS + 10)) content
    while (( SECONDS < end )); do
        content="$(cat /tmp/docker-mailserver/postfix-accounts.cf; printf x)"
        [[ "$content" == *$'
'x && "$content" != x ]] || return 1
    done
}

# No final newline, so that an append by DMS is visible.
function dms_plant_canary() {
    printf %s "gate-canary-alias@example.test gate-canary-target@example.test" >/root/gate-canary &&
        chmod 600 /root/gate-canary && cp /root/gate-canary /root/gate-canary.orig
}

function dms_canary_modified() {
    ! cmp -s /root/gate-canary /root/gate-canary.orig
}


# Forces the rotation of the logs inside the throwaway DMS, as its weekly rotation would.
function dms_rotate_logs() {
    logrotate --force /etc/logrotate.conf
}
function rspamd_unpublished() {
    local id ports
    id="$("${COMPOSE[@]}" ps --quiet dms)" || return 1
    ports="$(docker inspect --format '{{range $p, $b := .NetworkSettings.Ports}}{{if $b}}{{$p}} {{end}}{{end}}' "$id")" || return 1
    [[ -z "$ports" ]]
}

function restart_dms() {
    "${COMPOSE[@]}" restart dms &&
        "${COMPOSE[@]}" up --detach --no-deps --no-recreate --wait --wait-timeout 200 dms
}

function recreate_dms() {
    GATE_MESSAGE_SIZE_LIMIT="$1" "${COMPOSE[@]}" up --detach --no-deps --force-recreate --wait --wait-timeout 200 dms
}

# Model M2b: DMS mounts managed/ read-only with nosymfollow, which Compose cannot express, so the
# host mounts the directory for the duration of the run and cleanup removes the mount again.
function prepare_host_dir() {
    HOST_DIR="$(mktemp -d /tmp/dms-gate-inv-host.XXXXXX)" || return 1
    if mkdir -p "$HOST_DIR/config" "$HOST_DIR/managed" &&
        mount --bind "$HOST_DIR/managed" "$HOST_DIR/managed" &&
        mount -o remount,bind,nosymfollow,nosuid,nodev "$HOST_DIR/managed"; then
        return 0
    fi
    # Runs before the EXIT trap exists, so a failed setup removes its own mount and directory.
    umount "$HOST_DIR/managed" 2>/dev/null
    findmnt --mountpoint "$HOST_DIR/managed" >/dev/null || rm -rf "$HOST_DIR"
    HOST_DIR=""
    return 1
}

# Runs in the background so that a trapped signal is handled while the step is still running.
function run_step() {
    local status
    "$@" <&0 &
    CHILD_PID=$!
    wait "$CHILD_PID"
    status=$?
    CHILD_PID=""
    return "$status"
}

function cleanup() {
    local status=$?
    trap '' INT TERM
    if [[ -n "$CHILD_PID" ]]; then
        kill -TERM "$CHILD_PID" 2>/dev/null
        wait "$CHILD_PID" 2>/dev/null
    fi
    # The administrator finishes its current action first, so nothing is recreated after down.
    if [[ -n "$ADMIN_PID" ]]; then
        kill -TERM "$ADMIN_PID" 2>/dev/null
        wait "$ADMIN_PID" 2>/dev/null
    fi
    # Own session: compose handles SIGTERM even when ignored, so keep group signals away from it.
    if ! setsid --wait "${COMPOSE[@]}" down --volumes --remove-orphans --timeout 20 >&2; then
        printf 'Error: cleanup failed, check: docker ps -a --filter name=dms-gate-\n' >&2
        status=2
    fi
    if [[ -n "$HOST_DIR" ]]; then
        umount "$HOST_DIR/managed" 2>/dev/null
        if findmnt --mountpoint "$HOST_DIR/managed" >/dev/null; then
            printf 'Error: %s is still mounted\n' "$HOST_DIR/managed" >&2
            status=2
        else
            rm -rf "$HOST_DIR"
        fi
    fi
    exit "$status"
}

function exit_on_missing_tools() {
    local cmd
    for cmd in "$@"; do
        command -v "$cmd" &>/dev/null && continue
        printf "Error: Required tool '%s' is not installed or not in PATH\n" "$cmd" >&2
        exit 2
    done
}

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
    exit
fi
