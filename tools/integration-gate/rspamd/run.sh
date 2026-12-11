#!/usr/bin/env bash
#
# tools/integration-gate/rspamd/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Live Rspamd proof against the pinned DMS image (Amendment 4): hash check by the real rspamadm, read-only
# credential, refused writes, file/shm input, restart, recreate and network limitation. Prints PASS/FAIL lines.
# Usage: tools/integration-gate/rspamd/run.sh   (needs docker, uv and root for the ownership checks of dms-prepare)

set -o pipefail

DEPENDENCIES=(docker uv curl)
# shellcheck source=tools/integration-gate/resolve-digest.sh
source "$(dirname "${BASH_SOURCE[0]}")/../resolve-digest.sh"
IMAGE=""
WORK="" ; NET_MGMT="rspamd-proof-mgmt-$$" ; NET_OTHER="rspamd-proof-other-$$" ; NAME="rspamd-proof-$$"
FAILED=0

function usage() { printf 'Usage: %s\nRuns the live Rspamd proof; DMS_IMAGE may override the image with a digest-pinned reference.\n' "${0##*/}"; }
function check() { local name="$1"; shift; if "$@"; then printf 'PASS %s\n' "$name"; else printf 'FAIL %s\n' "$name"; FAILED=1; fi; }
function cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1
    docker network rm "$NET_MGMT" "$NET_OTHER" >/dev/null 2>&1
    [[ -n "$WORK" ]] && rm -rf "$WORK"
}
function prepare_job() {
    DMS_MANAGER_DMS_CONFIG_DIR="$WORK/config" DMS_MANAGER_DMS_MANAGED_DIR="$WORK/managed" \
        DMS_MANAGER_SECRETS_DIR="$WORK/secrets" DMS_MANAGER_DMS_TLS_DIR="$WORK/tls" \
        DMS_MANAGER_OWNED_DIRS="$WORK/managed:$WORK/tls" uv run --no-sync python -m app.provisioning bootstrap 2>&1 | tail -3
}
function start_dms() {
    docker run -d --name "$NAME" --network "$NET_MGMT" -h mail.example.test \
        -v "$WORK/config:/tmp/docker-mailserver" -v "$WORK/managed:/tmp/docker-mailserver/managed:ro" \
        -e ENABLE_RSPAMD=1 -e ENABLE_CLAMAV=0 -e ENABLE_AMAVIS=0 -e ENABLE_SPAMASSASSIN=0 -e ENABLE_OPENDKIM=0 \
        -e ENABLE_OPENDMARC=0 -e ENABLE_POLICYD_SPF=0 -e ENABLE_POSTGREY=0 -e ENABLE_RSPAMD_VALKEY=0 "$IMAGE" >/dev/null
}
function wait_controller() {
    local address; address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET_MGMT\").IPAddress}}")"
    for _ in $(seq 1 60); do
        [[ "$(client "$NET_MGMT" "$address" -o /dev/null -w '%{http_code}' /stat)" == 401 ]] && { printf '%s' "$address"; return 0; }
        sleep 3
    done
    return 1
}
# client <network> <address> <curl args...> <path>: runs curl from a throw-away container, last argument is the path.
function client() {
    local network="$1" address="$2"; shift 2
    local path="${*: -1}"; set -- "${@:1:$#-1}"
    docker run --rm --network "$network" -v "$WORK/header:/header:ro" --entrypoint curl "$IMAGE" -s -m 8 "$@" "http://$address:11334$path" 2>/dev/null
}
function code() { local network="$1" address="$2" path="$3"; shift 3; client "$network" "$address" -o /dev/null -w '%{http_code}' "$@" "$path"; }
# rspamadm_check <hash> <passphrase> <expected exit code>: rspamadm reads the passphrase from a tty only.
function rspamadm_check() {
    [[ "$1" == "\$1\$"* ]] || return 1
    uv run --no-sync python - "$IMAGE" "$1" "$3" 3<<<"$2" <<'PY'
import os, pty, subprocess, sys
image, stored, expected = sys.argv[1:4]
passphrase = os.fdopen(3).read().rstrip("\n")
master, slave = pty.openpty()
process = subprocess.Popen(["docker", "run", "-it", "--rm", "--entrypoint", "rspamadm", image, "pw", "-c", "-p", stored],
                           stdin=slave, stdout=slave, stderr=slave, close_fds=True)
os.close(slave)
seen = b""
try:
    while b"assword" not in seen.lower() and not seen.endswith(b": "):
        seen += os.read(master, 4096)
    os.write(master, passphrase.encode() + b"\n")
    while True:
        seen += os.read(master, 4096)
except OSError:
    pass
sys.exit(0 if process.wait(timeout=60) == int(expected) else 1)
PY
}
function credential_checks() {
    local address="$1"
    local hash password; password="$(cat "$WORK/secrets/rspamd-controller-password")"
    hash="$(sed -n "s/^set-option-for-controller password ['\"]*\(\$1\$[^'\" ]*\).*/\1/p" "$WORK/managed/rspamd-custom-commands.conf" | head -1)"
    check "rspamadm-pw-check-positive" rspamadm_check "$hash" "$password" 0
    check "rspamadm-pw-check-negative" rspamadm_check "$hash" "${password}x" 1
    check "stat-authenticated" test "$(code "$NET_MGMT" "$address" /stat -H @/header)" = 200
    check "stat-wrong-password" test "$(code "$NET_MGMT" "$address" /stat -H 'Password: wrong')" = 401
    check "stat-anonymous" test "$(code "$NET_MGMT" "$address" /stat)" = 401
    check "privileged-action-refused" is_http_rejection "$(code "$NET_MGMT" "$address" /saveactions -H @/header --data '[]')"
    check "learn-refused" is_http_rejection "$(code "$NET_MGMT" "$address" /learnspam -H @/header --data x)"
    check "file-input-refused" test "$(code "$NET_MGMT" "$address" /checkv2 -H @/header -H 'File: /etc/passwd' --data x)" = 400
}
function is_http_rejection() { [[ "$1" =~ ^4[0-9]{2}$ ]]; }
function network_isolation_check() {
    local address="$1" isolated_code isolated_status other_address control_code control_status
    isolated_code="$(code "$NET_OTHER" "$address" /stat -H @/header)"
    isolated_status=$?
    if ! docker network connect "$NET_OTHER" "$NAME" >/dev/null; then
        return 1
    fi
    other_address="$(docker inspect "$NAME" --format "{{(index .NetworkSettings.Networks \"$NET_OTHER\").IPAddress}}")"
    if [[ -z "$other_address" ]]; then
        docker network disconnect "$NET_OTHER" "$NAME" >/dev/null 2>&1
        return 1
    fi
    control_code="$(code "$NET_OTHER" "$other_address" /stat -H @/header)"
    control_status=$?
    docker network disconnect "$NET_OTHER" "$NAME" >/dev/null || return 1
    [[ "$isolated_status" -ne 0 && "$isolated_code" == 000 && "$control_status" -eq 0 && "$control_code" == 200 ]]
}
function main() {
    [[ "${1:-}" == -h || "${1:-}" == --help ]] && { usage; return 0; }
    local tool; for tool in "${DEPENDENCIES[@]}"; do command -v "$tool" >/dev/null || { printf 'missing: %s\n' "$tool" >&2; return 2; }; done
    local digest
    digest="$(resolve_digest 17.0.0)" || return 2
    if [[ -n "${DMS_IMAGE:-}" ]]; then
        [[ "$DMS_IMAGE" == *@sha256:* ]] || { printf 'DMS_IMAGE must include an image digest\n' >&2; return 2; }
        IMAGE="$DMS_IMAGE"
    else
        IMAGE="ghcr.io/docker-mailserver/docker-mailserver@$digest"
    fi
    printf 'Rspamd gate image: %s\n' "$IMAGE" >&2
    WORK="$(mktemp -d)" || { printf 'could not create the Rspamd gate work directory\n' >&2; return 2; }
    trap cleanup EXIT
    mkdir -p "$WORK"/{config,managed,secrets,tls}
    cat >"$WORK/config/postfix-accounts.cf" <<'ACCOUNT'
user@example.test|{SHA512-CRYPT}$6$abcdefgh$IFuPyYjKB5W9g2X5gBYDZMYTdWuIh8NgtMqCU5lVfOKCsp0YQhrDdRBdD8hV8GQrWl3.0oE3bEkkNHQ0bKLZW1
ACCOUNT
    docker network create --internal "$NET_MGMT" >/dev/null && docker network create "$NET_OTHER" >/dev/null || return 2
    check "prepare-creates-access" prepare_job
    printf 'Password: %s\n' "$(cat "$WORK/secrets/rspamd-controller-password")" >"$WORK/header"
    local before; before="$(sha256sum "$WORK/secrets/rspamd-controller-password" "$WORK/managed/rspamd-custom-commands.conf")"
    start_dms; local address; address="$(wait_controller)" || { printf 'FAIL controller-up\n'; return 1; }
    credential_checks "$address"
    check "no-published-port" test -z "$(docker port "$NAME")"
    check "other-network-cannot-reach" network_isolation_check "$address"
    docker restart -t 5 "$NAME" >/dev/null; if address="$(wait_controller)"; then check "restart-stat" test "$(code "$NET_MGMT" "$address" /stat -H @/header)" = 200; else printf 'FAIL restart-stat\n'; FAILED=1; fi
    docker rm -f "$NAME" >/dev/null; check "prepare-rerun-keeps-access" prepare_job
    check "credential-unchanged" test "$before" = "$(sha256sum "$WORK/secrets/rspamd-controller-password" "$WORK/managed/rspamd-custom-commands.conf")"
    start_dms; if address="$(wait_controller)"; then check "recreate-stat" test "$(code "$NET_MGMT" "$address" /stat -H @/header)" = 200; else printf 'FAIL recreate-stat\n'; FAILED=1; fi
    return "$FAILED"
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; exit $?; fi
