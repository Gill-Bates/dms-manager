#!/usr/bin/env bash
#
# tools/integration-gate/first-start/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Purpose: Run the first-start scenarios against the official DMS image; the JSON report goes to stdout.
DEPENDENCIES=(docker python3 setsid mount umount findmnt tar sha256sum)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../../.." && pwd)"
# shellcheck source=tools/integration-gate/resolve-digest.sh
source "$SCRIPT_DIR/../resolve-digest.sh"
GATE_HOSTNAME="mail.gate-check.org"
GATE_DOMAIN="gate-check.org"
START_WAIT=420
WORK=""
RESULTS=""
REQUIRED_FILE=""
STACK=""
PROJECT=""
PROJECTS=()
STACKS=()
function usage() {
    cat <<'USAGE'
Usage: tools/run-limited.sh tools/integration-gate/first-start/run.sh <dms-version> > first-start-report.json
Runs the first-start flow on throwaway copies of docker/docker-compose.yml with the unchanged official DMS
image: fresh data directories, `docker compose up -d`, the setup wizard driven over HTTP, DMS picking up the
files the manager wrote at its next restart, SMTP/IMAP/TLS probes, an IMAP login with the wizard postmaster
password, a first regular mailbox, restart, recreate, a second compose up, backup and restore, an existing
installation that must stay untouched, and the security checks of the DMS entrypoint and every mount.
Prerequisites: the images named by the compose file exist locally (the manager image is built
beforehand, nothing is pulled or built here). Default: the install without the optional nosymfollow hardening, as
`docker compose up -d` leaves it. With DMS_GATE_NOSYMFOLLOW=1 the gate adds the optional host mount (root needed)
and runs the same scenarios; both runs are the evidence for the default and the hardened install.
The report is a new document; the historical gate results are never modified.
Not covered: the wizard in a browser (Playwright specs), trusted public TLS and DNS, the TLS modes
`existing` and `external`, and the encrypted manager backup through the API.
Supported DMS versions: 17.0.0
Exit codes: 0 no scenario failed; 1 a scenario failed; 2 usage or setup error; 130/143 interrupted.
Dependencies: docker with the compose plugin, python3, setsid, mount, umount, findmnt, tar, sha256sum
USAGE
    exit 2
}
function main() {
    (( $# == 1 )) || usage
    [[ "$1" == "-h" || "$1" == "--help" ]] && usage
    local version="$1" digest
    digest="$(resolve_digest "$version")" || exit 2
    exit_on_missing_tools "${DEPENDENCIES[@]}"
    if [[ -z "${DMS_MANAGER_RUN_LIMITED:-}" ]]; then
        printf 'Error: start through tools/run-limited.sh\n' >&2
        exit 2
    fi
    local hardening="${DMS_GATE_NOSYMFOLLOW:-0}"
    unset "${!DMS_@}" COMPOSE_PROFILES COMPOSE_FILE COMPOSE_PROJECT_NAME
    export DMS_GATE_NOSYMFOLLOW="$hardening"
    WORK="$(mktemp -d /tmp/dms-gate-fs.XXXXXX)" || exit 2
    RESULTS="$WORK/results.tsv"
    REQUIRED_FILE="$WORK/required.tsv"
    : >"$RESULTS"
    declare_required
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    new_stack main || exit 2
    preflight_images || exit 2
    stage_fresh_start
    stage_wizard
    stage_dms_start "$digest"
    stage_mail
    stage_lifecycle
    stage_security
    stage_quota_file
    stage_existing_install
    emit_report "$version" "$digest"
}
# Each stack is a copy of the real compose file in its own directory with its own host mount (model M2b).
function new_stack() {
    local name="$1"
    PROJECT="dms-gate-fs-$name-$$"
    STACK="$WORK/$name"
    mkdir -p "$STACK/mailserver/managed" || return 1
    chmod 0755 "$STACK/mailserver/managed" || return 1
    cp "$REPO_ROOT/docker/docker-compose.yml" "$STACK/docker-compose.yml" &&
        cp "$SCRIPT_DIR/compose.override.yaml" "$STACK/compose.override.yaml" || return 1
    if [[ -n "${GATE_MANAGER_IMAGE:-}" ]]; then
        [[ "$GATE_MANAGER_IMAGE" =~ ^[A-Za-z0-9._/:@-]+$ ]] || return 1
        sed -i -E "s#^( *image: |x-manager-image: &manager-image )([^ ]*/)?dms-manager:[^ ]+\$#\\1$GATE_MANAGER_IMAGE#" "$STACK/docker-compose.yml" || return 1
    fi
    # Registered before the mount, so a failed remount is still cleaned up.
    PROJECTS+=("$PROJECT")
    STACKS+=("$STACK")
    if [[ "${DMS_GATE_NOSYMFOLLOW:-0}" == 1 ]]; then
        mount --bind "$STACK/mailserver/managed" "$STACK/mailserver/managed" &&
            mount -o remount,bind,nosymfollow,nosuid,nodev "$STACK/mailserver/managed" || return 1
    fi
}
function mc() {
    docker compose --project-name "$PROJECT" --file "$STACK/docker-compose.yml" --file "$STACK/compose.override.yaml" "$@"
}
function preflight_images() {
    local image missing=0
    while read -r image; do
        [[ -n "$image" ]] || continue
        docker image inspect "$image" >/dev/null 2>&1 && continue
        printf "Error: image '%s' is not available locally (build or pull it first)\n" "$image" >&2
        missing=1
    done < <(
        mc config --images 2>/dev/null
        grep -oE 'ghcr\.io/docker-mailserver/docker-mailserver:[^ ]+' "$STACK/docker-compose.yml"
    )
    return "$missing"
}
function record() {
    local id="$1" status="$2" detail="$3"
    case "$status" in
    pass | fail | info) ;;
    *)
        detail="invalid status '$status' reported for $id: $detail"
        status=fail
        ;;
    esac
    printf '%s\t%s\t%s\n' "$id" "$status" "$detail" >>"$RESULTS"
    printf '%s %s %s\n' "$status" "$id" "$detail" >&2
}
# check <id> <description> <command...>: pass when the command succeeds.
# ingest_results <file> <id prefix>: one tab-separated result per line (id, status, detail) from a probe or the wizard.
INGESTED_IDS=""
INGESTED_FAILS=0
function ingest_results() {
    local file="$1" prefix="$2" id status detail
    INGESTED_IDS=""
    INGESTED_FAILS=0
    while IFS=$'\t' read -r id status detail; do
        [[ -n "$id" ]] || continue
        case "$status" in
        pass | fail | info) ;;
        *)
            detail="invalid status '$status': $detail"
            status=fail
            ;;
        esac
        record "$prefix$id" "$status" "$detail"
        INGESTED_IDS+="$id"$'\n'
        [[ "$status" == fail ]] && INGESTED_FAILS=$((INGESTED_FAILS + 1))
    done <"$file"
}
# expect_results <id prefix> <id>...: every named id must have been reported by the last ingest.
function expect_results() {
    local prefix="$1" id
    shift
    for id in "$@"; do
        grep -qxF "$id" <<<"$INGESTED_IDS" && continue
        record "$prefix$id" fail "no result was reported"
        INGESTED_FAILS=$((INGESTED_FAILS + 1))
    done
}
# The result ids every probe command must report; the report is fail-closed on a missing one.
declare -A PROBE_IDS=(
    [tls]="tls-465-hostname tls-465-wrong-hostname-rejected tls-465-public-trust tls-993-hostname tls-993-wrong-hostname-rejected tls-993-public-trust smtp-587-starttls-offered smtp-587-starttls-hostname smtp-587-auth-only-after-tls smtp-25-banner"
    [relay]="relay-denied unknown-local-recipient-rejected"
    [auth]="auth-smtp-positive auth-smtp-negative auth-imap-positive auth-imap-negative auth-unknown-user"
    [send]="mail-send"
    [fetch]="mail-fetch"
)
WIZARD_IDS="wizard-finished wizard-mail-server-running wizard-production-readiness-separate wizard-dashboard-core-checks wizard-item-configuration_written wizard-item-mail_server_reachable wizard-item-tls_configuration wizard-item-postmaster_authentication"
PERSISTED_TAGS=(FS-13-restart FS-14-recreate FS-15-compose-up-again FS-16-after-restore Q-09-mail-after-recreate)
Q_ATTACKS=(unlink rename-over symlink-chain-q symlink-chain-r chmod chown rename-parent)
# Every result id the stages emit once; emit_report fails when one is missing or repeated.
function declare_required() {
    local tag id
    local -a ids=(
        FS-01-empty-data-directory FS-01-no-env-file FS-01-no-required-variables FS-02-up-and-manager-healthy
        FS-02-no-dms-state-precreated FS-06-no-unexpected-state-error FS-06-spool-skeleton FS-06-queue-read FS-06-queue-unreadable-is-unknown
        FS-03-keys-generated FS-05-hostname-value-file FS-05-postmaster-value-file FS-05-postmaster-account
        FS-05-postfix-accounts-mode FS-05-no-dms-env FS-06-dms-started FS-07-start-files-untouched FS-08-image-digest FS-09-dms-healthy
        FS-10-first-mailbox FS-15-compose-up-again-no-recreate FS-15-keys-unchanged FS-16-stop FS-16-backup
        FS-16-wipe FS-16-restore FS-17-entrypoint-unchanged FS-17-mount-and-privilege-policy
        FS-18-managed-read-only FS-18-managed-not-writable FS-18-no-docker-access-in-dms FS-19-value-files-bare
        FS-20-manager-hardening FS-20-job-hardening FS-21-existing-data-intact FS-21-installation-recognised
        FS-22-rspamd-statistics
        Q-01-layout Q-10-reset-for-garbage Q-12-control-recreate Q-03-quota-change Q-03-quota-file-content Q-04-dms-sees-the-change Q-05-dms-restart
        Q-06-manager-restart Q-12-control-plant Q-12-control-effect Q-12-control-restore
        Q-06-manager-restart-update Q-07-dms-recreate Q-07-dms-recreate-quota Q-07-layout-after-recreate
        Q-08-targets-absent-before Q-08-no-write-effect Q-08-no-pending-record
        Q-10-manager-restart Q-10-roll-forward Q-10-no-pending-record Q-11-manager-restart Q-11-file-untouched
        Q-11-writes-refused Q-11-recovery-hint Q-11-restored
        FS-13-restart FS-14-recreate FS-15-compose-up-again FS-16-after-restore-up Q-07-dms-restart-step
    )
    if [[ "${DMS_GATE_NOSYMFOLLOW:-0}" == 1 ]]; then
        ids+=(FS-18-managed-nosymfollow FS-18-symlink-not-followed)
    else
        ids+=(FS-18-symlink-accepted-risk)
    fi
    for id in "${Q_ATTACKS[@]}"; do ids+=("Q-02-$id"); done
    for id in ${PROBE_IDS[tls]}; do ids+=("FS-09-tls/$id"); done
    for id in ${PROBE_IDS[relay]}; do ids+=("FS-09-relay/$id"); done
    for id in ${PROBE_IDS[auth]}; do ids+=("FS-09-auth-postmaster/$id" "FS-10-auth-first/$id"); done
    ids+=("FS-11-send/mail-send" "FS-11-fetch/mail-fetch")
    for tag in "${PERSISTED_TAGS[@]}"; do
        ids+=("$tag-fetch/mail-fetch" "$tag-start-files-unchanged")
        for id in ${PROBE_IDS[auth]}; do ids+=("$tag-auth/$id"); done
    done
    read -r -a wizard_ids <<<"$WIZARD_IDS"
    ids+=("${wizard_ids[@]}")
    printf '%s\n' "${ids[@]}" >"$REQUIRED_FILE"
}
function check() {
    local id="$1" description="$2"
    shift 2
    if "$@" >/dev/null 2>&1; then
        record "$id" pass "$description"
    else
        record "$id" fail "$description"
    fi
}
function file_hash() {
    sha256sum "$1" 2>/dev/null | cut -d' ' -f1
}
# Hash over the names and contents of every start value file the manager wrote.
function start_files_hash() {
    (cd "$STACK/mailserver/managed" && find start -type f -print0 2>/dev/null | sort -z | xargs -0 sha256sum 2>/dev/null | sha256sum | cut -d' ' -f1)
}
# Runs python inside the manager image on the stack network; stdin is the program, args follow.
function in_manager() {
    mc run --rm --no-deps -T manager python -
}
# wait_healthy <service> <seconds>: true once Docker reports the container healthy; a restarting one has no health yet.
function wait_healthy() {
    local service="$1" deadline container status
    deadline=$((SECONDS + $2))
    while (( SECONDS < deadline )); do
        container="$(mc ps --all --quiet "$service" 2>/dev/null | head -n1)"
        if [[ -n "$container" ]]; then
            status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container" 2>/dev/null)"
            [[ "$status" == healthy ]] && return 0
        fi
        sleep 3
    done
    return 1
}
function container_state() {
    docker inspect --format '{{.State.Status}}, restarted {{.RestartCount}} times' "$(mc ps --all --quiet mailserver | head -n1)" 2>/dev/null
}
# run_probe <id tag> <command> [args]: results are recorded as "<tag>/<id>"; a crash or a missing id is a failure.
function run_probe() {
    local tag="$1" command="$2" out rc
    shift 2
    out="$WORK/probe-${tag//\//_}.out"
    PROBE_USER="${PROBE_USER:-}" PROBE_PASSWORD="${PROBE_PASSWORD:-}" mc run --rm --no-deps -T \
        -e PROBE_HOST=mailserver -e "PROBE_HOSTNAME=$GATE_HOSTNAME" -e "PROBE_DOMAIN=$GATE_DOMAIN" \
        -e PROBE_USER -e PROBE_PASSWORD manager python - "$command" "$@" <"$SCRIPT_DIR/probe.py" >"$out" 2>"$out.err"
    rc=$?
    ingest_results "$out" "$tag/"
    # shellcheck disable=SC2086
    expect_results "$tag/" ${PROBE_IDS[$command]}
    if (( rc != 0 && INGESTED_FAILS == 0 )); then
        record "$tag/probe-exit" fail "probe '$command' exited $rc: $(tail -n 3 "$out.err" | tr '\n' ' ')"
    fi
    return 0
}
# FS-01..FS-04: empty data directory, no variables, `docker compose up -d`, manager reachable, DMS waiting.
function stage_fresh_start() {
    local leftovers
    leftovers="$(find "$STACK" -mindepth 1 -not -path "$STACK/mailserver*" -not -name docker-compose.yml -not -name compose.override.yaml)"
    check FS-01-empty-data-directory "stack holds only the compose files and the managed mountpoint" test -z "$leftovers"
    check FS-01-no-env-file "no env file or hand-written DMS setting exists" \
        test -z "$(find "$STACK" -name '*.env' -o -name 'dms-start.conf')"
    check FS-01-no-required-variables "compose starts without any DMS_* variable" mc config --quiet
    if mc up --detach --no-build >&2 && wait_healthy manager 180; then
        record FS-02-up-and-manager-healthy pass "docker compose up -d started the stack and the manager became healthy"
    else
        record FS-02-up-and-manager-healthy fail "the manager did not become healthy after docker compose up -d"
        return 0
    fi
    # The manager starts first; whatever Docker creates for its mounts must not occupy a path DMS builds itself.
    check FS-02-no-dms-state-precreated "the manager start left the DMS state directory empty (DMS builds its own spool there)" \
        test -z "$(find "$STACK/mailserver/state" -mindepth 1 -print -quit 2>/dev/null)" -a -d "$STACK/mailserver/state"
    # Without the wizard's files DMS cannot start; Docker keeps restarting it, which is the honest state to show.
    record FS-02-dms-waits-for-the-wizard info "mailserver before the wizard: $(container_state)"
    local secrets
    secrets="$(in_manager <<'PY'
import os
for name in ("session-key", "backup-key"):
    info = os.lstat("/srv/manager-secrets/" + name)
    print(name, oct(info.st_mode & 0o7777), info.st_uid, info.st_size)
PY
)"
    check FS-03-keys-generated "session and backup key exist with mode 0400, uid 10001 and content" \
        python3 -c 'import sys; rows=[l.split() for l in sys.stdin.read().splitlines()]; sys.exit(0 if len(rows)==2 and all(r[1]=="0o400" and r[2]=="10001" and int(r[3])>=32 for r in rows) else 1)' <<<"$secrets"
    KEY_HASHES="$(in_manager <<'PY'
import hashlib
for name in ("session-key", "backup-key"):
    print(hashlib.sha256(open("/srv/manager-secrets/" + name, "rb").read()).hexdigest())
PY
)"
}
# FS-04..: the wizard over HTTP, then the files the manager wrote for DMS.
function stage_wizard() {
    local admin_password
    WIZARD_PASSWORD="Gate-$(cat /proc/sys/kernel/random/uuid)-Aa1"
    admin_password="Admin-$(cat /proc/sys/kernel/random/uuid)-Bb2"
    local out="$WORK/wizard.out" rc
    WIZARD_PASSWORD="$WIZARD_PASSWORD" WIZARD_ADMIN_PASSWORD="$admin_password" mc run --rm --no-deps -T \
        -e WIZARD_BASE=http://manager:8000 -e "WIZARD_HOSTNAME=$GATE_HOSTNAME" -e "WIZARD_DOMAIN=$GATE_DOMAIN" \
        -e "WIZARD_TIMEOUT=$START_WAIT" -e WIZARD_PASSWORD -e WIZARD_ADMIN_PASSWORD \
        manager python - <"$SCRIPT_DIR/wizard.py" >"$out" 2>"$out.err"
    rc=$?
    ingest_results "$out" ""
    # shellcheck disable=SC2086
    expect_results "" $WIZARD_IDS
    if (( rc != 0 && INGESTED_FAILS == 0 )); then
        record wizard-driver fail "the wizard driver exited $rc: $(tail -n 3 "$out.err" | tr '\n' ' ')"
    fi
    local managed="$STACK/mailserver/managed"
    check FS-05-hostname-value-file "the wizard hostname is the OVERRIDE_HOSTNAME value file" \
        test "$(cat "$managed/start/OVERRIDE_HOSTNAME" 2>/dev/null)" == "$GATE_HOSTNAME"
    check FS-05-postmaster-value-file "the wizard domain is the postmaster address value file" \
        test "$(cat "$managed/start/POSTMASTER_ADDRESS" 2>/dev/null)" == "postmaster@$GATE_DOMAIN"
    check FS-05-postmaster-account "the wizard password hash is the postmaster account" \
        grep -q "^postmaster@$GATE_DOMAIN|{SHA512-CRYPT}" "$managed/postfix-accounts.cf"
    local accounts="$managed/postfix-accounts.cf" accounts_stat
    accounts_stat="$(stat -c '%F %u:%g %a' "$accounts" 2>&1)"
    if [[ "$accounts_stat" == "regular file "*" 600" ]]; then
        record FS-05-postfix-accounts-mode pass "postfix-accounts.cf is a regular file with mode 600 ($accounts_stat)"
    else
        record FS-05-postfix-accounts-mode fail "postfix-accounts.cf is not a regular file with mode 600: $accounts_stat"
    fi
    check FS-05-no-dms-env "no dms.env or dms-start.conf exists" \
        test -z "$(find "$STACK" -name dms.env -o -name 'dms-start.conf')"
    START_HASH="$(start_files_hash)"
}
# FS-06..FS-08: DMS reads the written files at its next restart and runs the declared image.
function stage_dms_start() {
    local digest="$1"
    if wait_healthy mailserver "$START_WAIT"; then
        record FS-06-dms-started pass "DMS healthy after the wizard, without a host command ($(container_state))"
    else
        mc logs --no-color --tail 40 mailserver >&2
        record FS-06-dms-started fail "DMS did not become healthy ($(container_state))"
        return 0
    fi
    check FS-07-start-files-untouched "the start value files are the ones the wizard wrote" \
        test "$(start_files_hash)" == "$START_HASH"
    check FS-08-image-digest "the running container uses the declared image digest" image_digest_matches "$digest"
    local state_errors
    if state_errors="$(dms_state_errors)"; then
        record FS-06-no-unexpected-state-error pass "no failed access below /var/mail-state except the known first-setup spool lines of DMS 17 ($state_errors)"
    else
        record FS-06-no-unexpected-state-error fail "unexpected DMS log lines: ${state_errors:-no log could be read}"
    fi
    check FS-06-spool-skeleton "DMS built the Postfix spool in its state directory (maildrop and public exist)" \
        dms_exec "test -d /var/mail-state/spool-postfix/maildrop && test -d /var/mail-state/spool-postfix/public"
    check FS-06-queue-read "the manager reads the queue through its production source and mount" manager_queue_read known
    check FS-06-queue-unreadable-is-unknown "an unreadable socket gives Unknown, never a zero" manager_queue_read unknown
}
# DMS reports a failed spool setup on stderr of the start script (chgrp/chmod ... No such file or directory).
# DMS 17 runs its permission fix before Postfix creates maildrop/public in an empty state directory, so the first setup logs
# four harmless chgrp/chmod lines. Any other line, or a repeat (which would mean a later start fails too), is a failure.
function dms_state_errors() {
    local log hits unexpected known
    log="$(mc logs --no-color mailserver 2>&1)" || return 1
    [[ -n "$log" ]] || return 1
    hits="$(grep -E "(chgrp|chmod|chown|mkdir|ln): .*/var/mail-state" <<<"$log")"
    known="$(grep -cE "^(mailserver-1 +\| )?(chgrp|chmod): cannot access '/var/mail-state/spool-postfix/(maildrop|public)': No such file or directory$" <<<"$hits")"
    unexpected="$(grep -vE "^(mailserver-1 +\| )?(chgrp|chmod): cannot access '/var/mail-state/spool-postfix/(maildrop|public)': No such file or directory$" <<<"$hits" | head -n 3 | tr '\n' ' ')"
    if [[ -n "${hits}" && ( -n "${unexpected// /}" || "$known" -gt 4 ) ]]; then
        printf '%s (known lines: %s)' "$unexpected" "$known"
        return 1
    fi
    printf 'known lines: %s' "${known:-0}"
}
# manager_queue_read known|unknown: the productive default path, resolved like the registry does.
function manager_queue_read() {
    local mode="$1"
    mc exec -T manager python - "$mode" <<'PY'
import os, sys
from pathlib import Path
from app.adapters.contract import QueueReadingState
from app.adapters.v17.queue import QueueSource, queue_from_environment
from app.config.runtime_defaults import with_internal_defaults

source = queue_from_environment(with_internal_defaults(os.environ))
if sys.argv[1] == "unknown":
    source = QueueSource(Path(str(source._path) + ".missing"))
state = source.reading().state
wanted = {QueueReadingState.ZERO, QueueReadingState.KNOWN} if sys.argv[1] == "known" else {QueueReadingState.UNKNOWN}
sys.exit(0 if state in wanted else f"queue state {state}")
PY
}
function image_digest_matches() {
    docker image inspect --format '{{json .RepoDigests}}' "$(docker inspect --format '{{.Image}}' "$(mc ps --quiet mailserver)")" | grep -q "$1"
}
# FS-09..FS-12: TLS and hostname, the wizard password, relay, first regular mailbox and a mail round trip.
function stage_mail() {
    if ! wait_healthy mailserver 30; then
        record FS-09-dms-healthy fail "DMS is not healthy, the mail scenarios did not run"
        return 0
    fi
    record FS-09-dms-healthy pass "DMS healthy before the mail scenarios"
    local user="postmaster@$GATE_DOMAIN"
    run_probe FS-09-tls tls
    run_probe FS-09-relay relay
    # Requirement 3: the password typed in the wizard must be the one that logs in to the created mailbox.
    PROBE_USER="$user" PROBE_PASSWORD="$WIZARD_PASSWORD" run_probe FS-09-auth-postmaster auth
    FIRST_PASSWORD="$(cat /proc/sys/kernel/random/uuid)"
    FIRST_USER="first@$GATE_DOMAIN"
    add_regular_mailbox "$FIRST_USER" "$FIRST_PASSWORD" || return 0
    PROBE_USER="$FIRST_USER" PROBE_PASSWORD="$FIRST_PASSWORD" run_probe FS-10-auth-first auth
    MARKER="gate-$(cat /proc/sys/kernel/random/uuid)"
    PROBE_USER="$FIRST_USER" PROBE_PASSWORD="$FIRST_PASSWORD" run_probe FS-11-send send --marker "$MARKER"
    PROBE_USER="$FIRST_USER" PROBE_PASSWORD="$FIRST_PASSWORD" run_probe FS-11-fetch fetch --marker "$MARKER"
    check FS-22-rspamd-statistics "the manager reads the Rspamd statistics with its generated credential (FS-01 proves no operator file)" \
        manager_rspamd_statistics
}
# The manager's production source with its productive defaults, as the registry builds it; Rspamd may start late.
function manager_rspamd_statistics() {
    mc exec -T manager python - <<'PY'
import os, sys, time
from app.adapters.v17.sources import rspamd_from_environment
from app.config.runtime_defaults import with_internal_defaults
from app.adapters.base import TechnicalError

source = rspamd_from_environment(with_internal_defaults(os.environ), "mailserver")
if source is None:
    sys.exit("no Rspamd source is configured in the manager environment")
for _ in range(30):
    try:
        print("scanned", source.statistics().scanned)
        break
    except TechnicalError as error:
        last = error
        time.sleep(3)
else:
    sys.exit(f"statistics unavailable: {last}")
PY
}
# The mailbox goes through the managed account file like an external administrator (the manager path is covered by the GUI tests).
function add_regular_mailbox() {
    local user="$1" password="$2" hash
    hash="$(mc exec -T mailserver doveadm pw -s SHA512-CRYPT -p "$password" 2>/dev/null)"
    if [[ "$hash" != "{SHA512-CRYPT}"* ]]; then
        record FS-10-first-mailbox fail "no password hash could be created"
        return 1
    fi
    # nocreat: with fs.protected_regular=2 a root O_CREAT open of the manager's file in the sticky managed/ is refused.
    printf '%s|%s\n' "$user" "$hash" | dd of="$STACK/mailserver/managed/postfix-accounts.cf" oflag=append conv=notrunc,nocreat status=none
    if mc restart mailserver >&2 && wait_healthy mailserver 200; then
        record FS-10-first-mailbox pass "first regular mailbox active after a restart"
    else
        record FS-10-first-mailbox fail "DMS did not return after adding the mailbox"
        return 1
    fi
}
function probe_persisted() {
    local tag="$1"
    PROBE_USER="$FIRST_USER" PROBE_PASSWORD="$FIRST_PASSWORD" run_probe "$tag-fetch" fetch --marker "$MARKER"
    PROBE_USER="$FIRST_USER" PROBE_PASSWORD="$FIRST_PASSWORD" run_probe "$tag-auth" auth
    check "$tag-start-files-unchanged" "the start value files are unchanged" \
        test "$(start_files_hash)" == "$START_HASH"
}
# FS-13..FS-16: restart, recreate, a second compose up and backup/restore; the message must survive each.
function restart_and_wait() {
    mc restart "$1" >&2 && wait_healthy "$1" "$2"
}
function recreate_and_wait() {
    mc up --detach --no-build --no-deps --force-recreate "$1" >&2 && wait_healthy "$1" "$2"
}
function up_and_wait() {
    mc up --detach --no-build >&2 && wait_healthy mailserver "$1"
}
# The restore starts from nothing: no managed file, no key, no mail may be left when the archive is unpacked.
function wiped_data() {
    local path entries
    for path in "$STACK/mailserver/managed" "$STACK/mailserver/config" "$STACK/mailserver/mail" \
        "$STACK/mailserver/state" "$STACK/mailserver/certs" "$STACK/manager/secrets" "$STACK/manager/data"; do
        [[ -e "$path" ]] || continue
        entries="$(find "$path" -mindepth 1 -print -quit 2>/dev/null)" || return 1
        [[ -z "$entries" ]] || return 1
    done
}
function stage_lifecycle() {
    if [[ -z "${MARKER:-}" ]]; then
        record STAGE-lifecycle fail "no mail round trip marker exists, the restart, recreate and restore scenarios did not run"
        return 0
    fi
    local before after
    check FS-13-restart "DMS restart returns healthy" restart_and_wait mailserver 200
    probe_persisted FS-13-restart
    check FS-14-recreate "DMS recreate returns healthy" recreate_and_wait mailserver 300
    probe_persisted FS-14-recreate
    before="$(mc ps --quiet mailserver)"
    check FS-15-compose-up-again "a second compose up returns healthy" up_and_wait 300
    after="$(mc ps --quiet mailserver)"
    check FS-15-compose-up-again-no-recreate "a second compose up leaves the running DMS container alone" test "$before" == "$after"
    probe_persisted FS-15-compose-up-again
    check FS-15-keys-unchanged "a second compose up keeps both keys byte-identical" \
        test "$KEY_HASHES" == "$(in_manager <<'PY'
import hashlib
for name in ("session-key", "backup-key"):
    print(hashlib.sha256(open("/srv/manager-secrets/" + name, "rb").read()).hexdigest())
PY
)"
    backup_and_restore
}
# Host-level backup of every bind directory with owners, modes, ACLs and xattrs; the restore wipes the data first.
function backup_and_restore() {
    local archive="$WORK/backup.tar"
    if ! mc stop >&2; then
        record FS-16-stop fail "the stack did not stop for the backup"
        return 0
    fi
    record FS-16-stop pass "stack stopped for the host-level backup"
    if ! tar --create --numeric-owner --acls --xattrs --preserve-permissions --file "$archive" -C "$STACK" mailserver manager; then
        record FS-16-backup fail "the backup archive could not be written"
        return 0
    fi
    record FS-16-backup pass "archive of mail, state, config, managed, certs and manager data written"
    find "$STACK/mailserver" "$STACK/manager" -mindepth 2 -maxdepth 2 -not -path "$STACK/mailserver/managed/*" -exec rm -rf {} + 2>/dev/null
    find "$STACK/mailserver/managed" -mindepth 1 -delete
    check FS-16-wipe "the original data is gone before the restore" wiped_data
    if tar --extract --numeric-owner --acls --xattrs --preserve-permissions --file "$archive" -C "$STACK"; then
        record FS-16-restore pass "archive restored into the wiped data directories"
    else
        record FS-16-restore fail "the archive could not be restored"
        return 0
    fi
    check FS-16-after-restore-up "the stack starts from the restored data" up_and_wait 300
    probe_persisted FS-16-after-restore
}
function jobs_hardened() {
    mc config --format json | python3 -c '
import json, sys
job = json.load(sys.stdin)["services"]["dms-prepare"]
sys.exit(0 if job.get("cap_add") == ["CHOWN"] and job.get("network_mode") == "none" else 1)'
}
function dms_exec() {
    mc exec -T mailserver bash -c "$1"
}
# True only when the exec worked and the path is absent; a failed exec is not an absent path.
function dms_path_absent() {
    [[ "$(dms_exec "if test -e '$1'; then echo present; else echo absent; fi" 2>/dev/null)" == absent ]]
}
# Every start value file holds one bare value: no newline, no shell syntax DMS could mistake for more.
function value_files_bare() {
    python3 - "$STACK/mailserver/managed/start" <<'PY'
import pathlib, re, sys
files = [path for path in pathlib.Path(sys.argv[1]).iterdir() if path.is_file()]
sys.exit(0 if files and all(re.fullmatch(r"[A-Za-z0-9._@/:+=-]*", path.read_text(encoding="utf-8")) for path in files) else 1)
PY
}
function installation_is_existing() {
    [[ "$(mc run --rm --no-deps -T manager python -m app.provisioning installation-state 2>/dev/null)" == *existing* ]]
}
# FS-17..: entrypoint, mounts, capabilities, and that no Manager-writable file is ever executed.
function stage_security() {
    local container image entrypoint
    container="$(mc ps --quiet mailserver)"
    [[ -n "$container" ]] || {
        record FS-17-entrypoint fail "no mailserver container to inspect"
        return 0
    }
    image="$(docker inspect --format '{{.Image}}' "$container")"
    entrypoint="$(docker inspect --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}}' "$container")"
    check FS-17-entrypoint-unchanged "entrypoint and command equal the image's own" \
        test "$entrypoint" == "$(docker image inspect --format '{{json .Config.Entrypoint}} {{json .Config.Cmd}}' "$image")"
    check FS-17-mount-and-privilege-policy "no socket, no privileged mode, no added capability, managed and certs read-only" \
        python3 -c '
import json, subprocess, sys
info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]]))[0]
host = info["HostConfig"]
mounts = {m["Destination"]: m for m in info["Mounts"]}
ok = (
    not host["Privileged"] and not host.get("CapAdd") and host["NetworkMode"] != "host" and host["PidMode"] != "host"
    and not any("docker.sock" in m.get("Source", "") for m in mounts.values())
    and not mounts["/tmp/docker-mailserver/managed"]["RW"] and not mounts["/etc/dms-certs"]["RW"]
)
sys.exit(0 if ok else 1)
' "$container"
    check FS-18-managed-read-only "inside DMS managed/ is read-only" \
        dms_exec "$(cat <<'EOS'
o="$(findmnt -no OPTIONS /tmp/docker-mailserver/managed)"; [[ ",$o," == *,ro,* ]]
EOS
)"
    check FS-18-managed-not-writable "DMS cannot write into managed/" \
        dms_exec "! touch /tmp/docker-mailserver/managed/gate-probe 2>/dev/null"
    check FS-18-no-docker-access-in-dms "no Docker socket is reachable inside DMS" \
        dms_exec "! test -e /var/run/docker.sock && ! test -e /run/docker.sock"
    ln -s /etc/passwd "$STACK/mailserver/managed/gate-link"
    if [[ "${DMS_GATE_NOSYMFOLLOW:-0}" == 1 ]]; then
        check FS-18-managed-nosymfollow "optional hardening: managed/ is mounted nosymfollow inside DMS" \
            dms_exec "$(cat <<'EOS'
o="$(findmnt -no OPTIONS /tmp/docker-mailserver/managed)"; [[ ",$o," == *nosymfollow* ]]
EOS
)"
        check FS-18-symlink-not-followed "a symlink planted in managed/ is not followed inside DMS" \
            dms_exec "$(cat <<'EOS'
out="$(cat /tmp/docker-mailserver/managed/gate-link 2>&1 >/dev/null)"; [[ "$out" == *"Too many levels"* ]]
EOS
)"
    else
        check FS-18-symlink-accepted-risk "default install: DMS follows planted symlinks; this remains an accepted risk, demonstrated by the Q-12 control" \
            dms_exec "$(cat <<'EOS'
grep -q '^root:' /tmp/docker-mailserver/managed/gate-link
EOS
)"
    fi
    rm -f "$STACK/mailserver/managed/gate-link"
    check FS-19-value-files-bare "every start value file holds one bare value" value_files_bare
    check FS-20-manager-hardening "manager has no added capability, no socket, read-only root" \
        python3 -c '
import json, subprocess, sys
info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]]))[0]
host = info["HostConfig"]
ok = (not host.get("CapAdd") and "ALL" in (host.get("CapDrop") or []) and host["ReadonlyRootfs"]
      and not any("docker.sock" in m.get("Source", "") for m in info["Mounts"]))
sys.exit(0 if ok else 1)
' "$(mc ps --quiet manager)"
    check FS-20-job-hardening "dms-prepare holds only CAP_CHOWN and no network" jobs_hardened
}
# Q-01..Q-11: the protected quota file (root-owned, written in place by the manager, never replaceable by it).
QUOTA_FILE="dovecot-quotas.cf"
function quota_layout_ok() {
    local managed="$STACK/mailserver/managed" dir_mode file_mode
    dir_mode="$(stat -c '%u:%g %a' "$managed")"
    file_mode="$(stat -c '%u:%g %a %h' "$managed/$QUOTA_FILE")"
    [[ -f "$managed/$QUOTA_FILE" && ! -L "$managed/$QUOTA_FILE" && "$dir_mode" == "0:10001 1775" && "$file_mode" == "0:10001 664 1" ]] ||
        { printf 'dir %s file %s\n' "$dir_mode" "$file_mode" >&2; return 1; }
}
# Runs as the manager user (uid 10001); prints "<attempt> <outcome> <errno>". The setup step (creating the temporary entry)
# must succeed, so a refusal can only come from the attempt itself.
function manager_attacks() {
    in_manager <<'PY'
import os
base = "/srv/dms-managed/"
name = base + "dovecot-quotas.cf"

def temp_file():
    open(base + "t", "w").close()

def chain(target, tag):
    def setup():
        os.symlink(target, f"{base}chain-{tag}-b")
        os.symlink(f"chain-{tag}-b", f"{base}chain-{tag}-a")
    return setup

attempts = {
    "unlink": (lambda: None, lambda: os.unlink(name)),
    "rename-over": (temp_file, lambda: os.replace(base + "t", name)),
    "symlink-chain-q": (chain("/var/mail-state/gate-created-q", "q"), lambda: os.replace(base + "chain-q-a", name)),
    "symlink-chain-r": (chain("/var/mail-state/gate-created-r", "r"), lambda: os.replace(base + "chain-r-a", name)),
    "chmod": (lambda: None, lambda: os.chmod(name, 0o600)),
    "chown": (lambda: None, lambda: os.chown(name, 10001, 10001)),
    "rename-parent": (lambda: None, lambda: os.rename("/srv/dms-managed", "/srv/dms-managed-moved")),
}
for label, (setup, attempt) in attempts.items():
    try:
        setup()
    except OSError as error:
        print(label, "setup-failed", error.errno)
        continue
    try:
        attempt()
        print(label, "ALLOWED", 0)
    except OSError as error:
        print(label, "refused", error.errno)
for leftover in ("t", "chain-q-a", "chain-q-b", "chain-r-a", "chain-r-b"):
    try:
        os.unlink(base + leftover)
    except OSError:
        pass
PY
}
# The errno the sticky root-owned file must answer with: EPERM, and EBUSY or EXDEV for the mount point itself.
function record_manager_attacks() {
    local out="$WORK/attacks.out" label status number expected
    manager_attacks >"$out" 2>"$out.err"
    for label in "${Q_ATTACKS[@]}"; do
        expected=" 1 "
        # The mount point lies on the manager's read-only root file system, so EROFS is the answer there; it shows the
        # parent cannot be swapped from inside the container, not that the sticky layout does it.
        [[ "$label" == rename-parent ]] && expected=" 16 18 30 "
        read -r _ status number < <(grep "^$label " "$out" || echo "$label missing 0")
        if [[ "$status" == refused && "$expected" == *" $number "* ]]; then
            record "Q-02-$label" pass "as uid 10001 the attempt was refused with errno $number"
        else
            record "Q-02-$label" fail "outcome '$status' errno '$number' (expected a refusal with errno${expected}): $(tail -n 2 "$out.err" | tr '\n' ' ')"
        fi
    done
}
# The production writer (ManagedVolume with the adapter's protected-file set) as the manager user.
function manager_quota_update() {
    local address="$1" limit="$2"
    mc exec -T -e "Q_ADDRESS=$address" -e "Q_LIMIT=$limit" manager python - <<'PY'
import os
from pathlib import Path
from app.adapters.v17 import IN_PLACE_FILES, MANAGED_FILES, QUOTAS_FILE
from app.config.inplace import ProtectedFiles
from app.config.volume import ManagedVolume

volume = ManagedVolume(Path("/srv/dms-managed"), MANAGED_FILES, in_place=ProtectedFiles(IN_PLACE_FILES, 0))
address, limit = os.environ["Q_ADDRESS"], os.environ["Q_LIMIT"]
volume.update(QUOTAS_FILE, lambda text: "".join(l for l in text.splitlines(True) if not l.startswith(address + ":")) + f"{address}:{limit}\n")
print("updated", Path("/srv/dms-managed", QUOTAS_FILE).read_text().strip())
PY
}
function dms_quota_is() {
    local expected_kb="$1" deadline=$((SECONDS + 90))
    while (( SECONDS < deadline )); do
        mc exec -T mailserver doveadm quota get -u "$FIRST_USER" 2>/dev/null | grep -Eq "STORAGE +[0-9]+ +$expected_kb( |$)" && return 0
        sleep 3
    done
    return 1
}
function quota_file_has() {
    grep -qx "$1" "$STACK/mailserver/managed/$QUOTA_FILE"
}
function no_pending_record() {
    ! compgen -G "$STACK/mailserver/managed/.$QUOTA_FILE.pending*" >/dev/null
}
function quota_targets_absent() {
    dms_exec "! test -e /var/mail-state/gate-created-q && ! test -e /var/mail-state/gate-created-r"
}
# Plants what a crashed in-place write leaves: a pending record (valid or garbage, owned by the manager) and a torn file.
function plant_crash() {
    python3 - "$STACK/mailserver/managed" "$1" "$WORK/torn.sha256" <<'PY'
import hashlib, json, os, sys
managed, mode, torn_hash = sys.argv[1:4]
name = "dovecot-quotas.cf"
path = os.path.join(managed, name)
old = open(path, "rb").read()
new = old + b"crash@gate-check.org:7M\n"
if mode == "valid":
    data = json.dumps({
        "version": 1, "name": name, "change_set": None, "before": hashlib.sha256(old).hexdigest(),
        "after": hashlib.sha256(new).hexdigest(), "content": new.decode(),
    }, sort_keys=True).encode()
else:
    data = b"{not json"
pending = os.path.join(managed, "." + name + ".pending")
descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
os.write(descriptor, data)
os.close(descriptor)
os.chown(pending, 10001, 10001)
torn = new[: len(new) // 2]
descriptor = os.open(path, os.O_WRONLY)
os.pwrite(descriptor, torn, 0)
os.ftruncate(descriptor, len(torn))
os.close(descriptor)
open(torn_hash, "w").write(hashlib.sha256(torn).hexdigest())
PY
}
function quota_file_is_torn() {
    [[ "$(sha256sum "$STACK/mailserver/managed/$QUOTA_FILE" | cut -d' ' -f1)" == "$(cat "$WORK/torn.sha256")" ]]
}
function quota_file_is_rolled_forward() {
    cmp -s <(cat "$WORK/quota.before"; printf 'crash@gate-check.org:7M\n') "$STACK/mailserver/managed/$QUOTA_FILE"
}
function restore_quota_file() {
    local managed="$STACK/mailserver/managed"
    dd if="$WORK/quota.before" of="$managed/$QUOTA_FILE" conv=notrunc,nocreat status=none &&
        truncate -s "$(stat -c %s "$WORK/quota.before")" "$managed/$QUOTA_FILE" &&
        rm -f "$managed/.$QUOTA_FILE.pending" &&
        cmp -s "$WORK/quota.before" "$managed/$QUOTA_FILE"
}
function refused_with_hint() {
    local out="$WORK/refused.out"
    manager_quota_update "$FIRST_USER" 9M >"$out" 2>&1 && return 1
    grep -q "restore the file" "$out"
}
function quota_update_refused() {
    ! manager_quota_update "$FIRST_USER" 9M >/dev/null 2>&1
}
function restore_and_update() {
    restore_quota_file && manager_quota_update "$FIRST_USER" 60M
}
# Positive control for Q-08: a dangling chain planted as host root must make DMS create the target in a default install (and
# not under nosymfollow); that proves the `-f` branch runs and the target is writable, so "no file created" means something.
CONTROL_TARGET="/var/mail-state/gate-control-created"
function control_plant() {
    local managed="$STACK/mailserver/managed"
    cp -p "$managed/$QUOTA_FILE" "$WORK/quota.control" &&
        rm -f "$managed/$QUOTA_FILE" &&
        ln -s "$CONTROL_TARGET" "$managed/$QUOTA_FILE" &&
        dms_path_absent "$CONTROL_TARGET"
}
function control_effect() {
    if [[ "${DMS_GATE_NOSYMFOLLOW:-0}" == 1 ]]; then
        dms_path_absent "$CONTROL_TARGET"
    else
        dms_exec "test -e $CONTROL_TARGET"
    fi
}
function control_restore() {
    local managed="$STACK/mailserver/managed"
    dms_exec "rm -f $CONTROL_TARGET" &&
        rm -f "$managed/$QUOTA_FILE" &&
        install -m 0664 -o 0 -g 10001 "$WORK/quota.control" "$managed/$QUOTA_FILE" &&
        recreate_and_wait mailserver 300 && quota_layout_ok && dms_path_absent "$CONTROL_TARGET"
}
function stage_quota_control() {
    check Q-12-control-plant "as host root the quota file was replaced by a dangling link to an absent target" control_plant
    if mc up --detach --no-build --no-deps --force-recreate mailserver >&2 && wait_healthy mailserver 300; then
        record Q-12-control-recreate pass "DMS recreate completed and became healthy with the dangling link"
    else
        record Q-12-control-recreate fail "DMS recreate failed or did not become healthy with the dangling link"
        return 0
    fi
    check Q-12-control-effect "the recreate created the target in a default install and refused it under nosymfollow" control_effect
    check Q-12-control-restore "the protected regular file is restored, DMS is healthy and the control target is removed" control_restore
}
function stage_quota_recovery() {
    local managed="$STACK/mailserver/managed"
    cp "$managed/$QUOTA_FILE" "$WORK/quota.before"
    plant_crash valid
    check Q-10-manager-restart "the manager restarts with a pending record and a torn quota file" restart_and_wait manager 120
    check Q-10-roll-forward "the restart completed the interrupted write from the record" quota_file_is_rolled_forward
    check Q-10-no-pending-record "no pending record is left after the recovery" no_pending_record
    if restore_quota_file; then
        record Q-10-reset-for-garbage pass "the original quota file was restored before the invalid-record scenario"
    else
        record Q-10-reset-for-garbage fail "the original quota file could not be restored before the invalid-record scenario"
        return 0
    fi
    plant_crash garbage
    check Q-11-manager-restart "the manager still starts with an unusable record" restart_and_wait manager 120
    check Q-11-file-untouched "an unusable record leaves the torn file exactly as it was" quota_file_is_torn
    check Q-11-writes-refused "writes stay refused while the record is unusable" quota_update_refused
    check Q-11-recovery-hint "the refusal names the recovery step" refused_with_hint
    check Q-11-restored "the file was restored from the saved copy and the manager writes again" restore_and_update
}
function stage_quota_file() {
    if [[ -z "${FIRST_USER:-}" ]]; then
        record STAGE-quota-file fail "no first mailbox exists, the quota file scenarios did not run"
        return 0
    fi
    check Q-01-layout "managed/ is root:10001 1775 and the quota file a regular root:10001 0664 file (after backup/restore too)" quota_layout_ok
    stage_quota_control
    check Q-08-targets-absent-before "the attacker-chosen targets do not exist before the attempts" quota_targets_absent
    record_manager_attacks
    check Q-03-quota-change "a quota change through the production writer succeeds as uid 10001" \
        manager_quota_update "$FIRST_USER" 50M
    check Q-03-quota-file-content "the file holds the new quota line" quota_file_has "$FIRST_USER:50M"
    check Q-04-dms-sees-the-change "DMS applies the 50M quota without a restart" dms_quota_is 51200
    check Q-07-dms-restart-step "DMS restarts healthy" restart_and_wait mailserver 200
    check Q-05-dms-restart "after a DMS restart the quota is still 50M" dms_quota_is 51200
    check Q-06-manager-restart "the manager restarts healthy" restart_and_wait manager 120
    check Q-06-manager-restart-update "the restarted manager container applies a second quota change" manager_quota_update "$FIRST_USER" 60M
    check Q-07-dms-recreate "DMS recreate returns healthy" recreate_and_wait mailserver 300
    check Q-07-dms-recreate-quota "after a DMS recreate the quota is 60M" dms_quota_is 61440
    check Q-07-layout-after-recreate "owner, mode and type of the quota file are unchanged after the recreate" quota_layout_ok
    check Q-08-no-write-effect "the recreate created no file at the attacker-chosen targets on the DMS state mount" quota_targets_absent
    check Q-08-no-pending-record "no pending record is left behind" no_pending_record
    stage_quota_recovery
    probe_persisted Q-09-mail-after-recreate
}
# An installation that already holds mail, config and keys: nothing of it may change.
function stage_existing_install() {
    if ! new_stack existing; then
        record FS-21-existing-data-intact fail "the stack for the existing installation could not be created"
        record FS-21-installation-recognised fail "the stack for the existing installation could not be created"
        return 0
    fi
    local before after
    mkdir -p "$STACK/mailserver/config" "$STACK/mailserver/mail/$GATE_DOMAIN/old/cur" "$STACK/mailserver/state" \
        "$STACK/mailserver/certs" "$STACK/manager/secrets" "$STACK/manager/data"
    printf 'old@%s|{SHA512-CRYPT}!\n' "$GATE_DOMAIN" >"$STACK/mailserver/config/postfix-accounts.cf"
    printf 'existing message\n' >"$STACK/mailserver/mail/$GATE_DOMAIN/old/cur/1.eml"
    printf 'existing-cert\n' >"$STACK/mailserver/certs/fullchain.pem"
    python3 -c 'import secrets; print(secrets.token_urlsafe(48))' >"$STACK/manager/secrets/session-key"
    python3 -c 'import base64, secrets; print(base64.b64encode(secrets.token_bytes(32)).decode())' >"$STACK/manager/secrets/backup-key"
    # A real install keeps the secrets directory root-owned; only the key files and the data belong to the manager.
    chown -R 10001:10001 "$STACK/manager/data" "$STACK/manager/secrets/session-key" "$STACK/manager/secrets/backup-key"
    chmod 0400 "$STACK/manager/secrets/session-key" "$STACK/manager/secrets/backup-key"
    before="$(snapshot_tree "$STACK")"
    # Only the manager and its preparation job start; DMS stays down, so nothing can write the data.
    mc up --detach --no-build manager >&2
    if ! wait_healthy manager 180; then
        record FS-21-existing-data-intact fail "the manager did not become healthy on the existing installation (dms-prepare exit: $(docker inspect --format '{{.State.ExitCode}}' "$(mc ps --all --quiet dms-prepare | head -n1)" 2>/dev/null))"
        record FS-21-installation-recognised fail "the manager did not start on the existing installation"
        return 0
    fi
    after="$(snapshot_tree "$STACK")"
    # The one file the preparation job is meant to add to an existing installation (excluded from the snapshot).
    local rspamd_file="$STACK/manager/secrets/rspamd-controller-password"
    if [[ "$(stat -c '%u:%g %a' "$rspamd_file" 2>/dev/null)" != "0:10001 440" ]]; then
        record FS-21-existing-data-intact fail "the Rspamd credential is missing or not root:10001 0440: $(stat -c '%u:%g %a' "$rspamd_file" 2>&1)"
    elif [[ "$before" != "$after" ]]; then
        record FS-21-existing-data-intact fail "changed, removed or added: $(diff <(printf '%s\n' "$before") <(printf '%s\n' "$after") | grep '^[<>]' | head -n 3 | tr '\n' ' ')"
    else
        record FS-21-existing-data-intact pass "mail, config, certificates and both keys keep content, owner and mode and no file was added by the preparation job and the manager (certificate files are handed to the manager by design)"
    fi
    check FS-21-installation-recognised "the manager classifies the installation as existing" \
        installation_is_existing
}
# Per file: owner, mode and path plus its sha256; the managed mount and links are not part of it, and dms-prepare hands the
# certificate files to the manager by design (their owner is normalized) and adds the Rspamd credential to any installation.
function snapshot_tree() {
    (cd "$1" && find mailserver/config mailserver/mail mailserver/state mailserver/certs manager/secrets -type f \
        -printf '%U:%G %m %p\n' -exec sha256sum {} + 2>/dev/null |
        sed -E 's|^[0-9]+:[0-9]+ ([0-7]+ mailserver/certs/)|10001:10001 \1|' | grep -v ' manager/secrets/rspamd-controller-password$' | sort -k3)
}
function emit_report() {
    python3 - "$RESULTS" "$1" "$2" "$REQUIRED_FILE" <<'PY'
import collections, datetime, json, sys
rows = [line.rstrip("\n").split("\t", 2) for line in open(sys.argv[1], encoding="utf-8") if line.strip()]
checks = [{"id": i, "status": s, "detail": d} for i, s, d in rows]
required = [line.strip() for line in open(sys.argv[4], encoding="utf-8") if line.strip()]
counts = collections.Counter(check["id"] for check in checks)
for check in checks:
    if check["status"] not in ("pass", "fail", "info"):
        check["detail"] = f"invalid status {check['status']!r}: {check['detail']}"
        check["status"] = "fail"
for identifier in required:
    if counts[identifier] == 0:
        checks.append({"id": identifier, "status": "fail", "detail": "required result is missing"})
    elif counts[identifier] > 1:
        checks.append({"id": identifier, "status": "fail", "detail": f"required result reported {counts[identifier]} times"})
    else:
        for check in checks:
            if check["id"] == identifier and check["status"] == "info":
                check["detail"] = f"required result reported info, only pass counts: {check['detail']}"
                check["status"] = "fail"
report = {
    "kind": "first-start-gate",
    "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "dms_version": sys.argv[2],
    "dms_image_digest": sys.argv[3],
    "required_results": len(required),
    "summary": {s: sum(c["status"] == s for c in checks) for s in ("pass", "fail", "info")},
    "checks": checks,
    "not_covered": [
        "the wizard in a browser (Playwright specs)",
        "the TLS modes existing and external of the wizard",
        "manager-level backup and restore (encrypted DMS backup through the API)",
        "trusted public TLS and DNS, which a local throwaway stack cannot show",
        "the quota change through the GUI (the gate calls the production writer as the manager user)",
    ],
}
print(json.dumps(report, indent=2))
sys.exit(1 if report["summary"]["fail"] else 0)
PY
}
function cleanup() {
    local status=$? index keep=0
    trap '' INT TERM
    for index in "${!PROJECTS[@]}"; do
        PROJECT="${PROJECTS[index]}"
        STACK="${STACKS[index]}"
        setsid --wait docker compose --project-name "$PROJECT" --file "$STACK/docker-compose.yml" \
            --file "$STACK/compose.override.yaml" down --volumes --remove-orphans --timeout 20 >&2 || {
            printf 'Error: cleanup of %s failed, check: docker ps -a --filter name=%s\n' "$PROJECT" "$PROJECT" >&2
            status=2
            keep=1
        }
        umount "$STACK/mailserver/managed" 2>/dev/null
    done
    if [[ -n "$WORK" ]]; then
        if (( keep )); then
            printf 'Error: a stack could not be removed, directory %s kept\n' "$WORK" >&2
        elif findmnt --list --noheadings --output TARGET | grep -q "^$WORK"; then
            printf 'Error: a mount below %s is still active, directory kept\n' "$WORK" >&2
            status=2
        else
            rm -rf "$WORK"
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
