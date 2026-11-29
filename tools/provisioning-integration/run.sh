#!/usr/bin/env bash
#
# tools/provisioning-integration/run.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Purpose: Prove the first start of a fresh official DMS container with the output of the one-shot
# provisioning command: TLS, IMAP and SMTP AUTH with the generated credential, idempotent restart.
# Runs on temporary directories only; no production volume and no gate container is touched.

set -euo pipefail

DEPENDENCIES=(docker uv mktemp sha256sum cut)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
FQDN="mail.mail-test.org"
DOMAIN="mail-test.org"
HEALTH_WAIT_SECONDS="${DMS_MANAGER_PROVISIONING_IT_WAIT:-300}"
WORK_DIR=""
CONTAINER=""
IMAGE=""

function usage() {
    cat <<'USAGE'
Usage: tools/provisioning-integration/run.sh [--image IMAGE] [--help]
Environment: DMS_MANAGER_PROVISIONING_IT_IMAGE overrides the DMS image. Default: the image pinned in
docker/docker-compose.yml, else mailserver/docker-mailserver:17.0.0 when it exists locally.
Exit codes: 0 all checks passed, 1 a check failed, 2 usage or missing prerequisite.
USAGE
}

function fail() {
    printf 'FAIL: %s\n' "$1" >&2
    exit 1
}

function pass() {
    printf 'PASS: %s\n' "$1"
}

function cleanup() {
    if [[ -n "$CONTAINER" ]]; then
        docker rm --force "$CONTAINER" >/dev/null 2>&1 || true
    fi
    if [[ -n "$WORK_DIR" && "$WORK_DIR" == /tmp/dms-prov-it.* ]]; then
        rm -rf -- "$WORK_DIR" || printf 'WARN: could not remove %s\n' "$WORK_DIR" >&2
    fi
}

function check_dependencies() {
    local missing=() tool
    for tool in "${DEPENDENCIES[@]}"; do
        command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
    done
    if ((${#missing[@]} > 0)); then
        printf 'Missing tools: %s\n' "${missing[*]}" >&2
        exit 2
    fi
}

function resolve_image() {
    local pinned candidate
    pinned="$(grep -oE 'ghcr.io/docker-mailserver/docker-mailserver:[^ ]+' "$ROOT_DIR/docker/docker-compose.yml" | head -n 1)"
    for candidate in "${DMS_MANAGER_PROVISIONING_IT_IMAGE:-}" "$pinned" "mailserver/docker-mailserver:17.0.0"; do
        if [[ -n "$candidate" ]] && docker image inspect "$candidate" >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    printf 'No local DMS image found; pull %s first.\n' "$pinned" >&2
    exit 2
}

function bootstrap() {
    (
        cd "$ROOT_DIR"
        DMS_HOSTNAME="$FQDN" DMS_MANAGER_BOOTSTRAP_DOMAIN="$DOMAIN" \
            DMS_MANAGER_BOOTSTRAP_CONFIG_DIR="$WORK_DIR/config" \
            DMS_MANAGER_BOOTSTRAP_TLS_DIR="$WORK_DIR/tls" \
            DMS_MANAGER_BOOTSTRAP_SECRETS_DIR="$WORK_DIR/secrets" \
            DMS_MANAGER_BOOTSTRAP_MANAGER_SECRETS_DIR="$WORK_DIR/manager-secrets" \
            DMS_MANAGER_BOOTSTRAP_MANAGED_DIR="$WORK_DIR/managed" DMS_MANAGER_OWNED_DIRS="$WORK_DIR/managed" \
            uv run --no-sync python -m app.provisioning provision
    )
}

function fingerprint() {
    (cd "$WORK_DIR" && sha256sum config/.dms-manager-provisioning.json managed/postfix-accounts.cf \
        tls/fullchain.pem tls/privkey.pem secrets/.bootstrap-mailbox-credentials)
}

function start_dms() {
    docker start "$CONTAINER" >/dev/null 2>&1 || docker run --detach --name "$CONTAINER" --hostname "$FQDN" \
        --env SSL_TYPE=manual --env SSL_CERT_PATH=/tmp/dms/custom-certs/fullchain.pem \
        --env SSL_KEY_PATH=/tmp/dms/custom-certs/privkey.pem --env "POSTMASTER_ADDRESS=postmaster@$DOMAIN" \
        --env ENABLE_RSPAMD=1 --env ENABLE_IMAP=1 --env ENABLE_POP3=0 --env ENABLE_MANAGESIEVE=0 \
        --env ENABLE_QUOTAS=1 --env ENABLE_CLAMAV=0 --env ENABLE_AMAVIS=0 --env ENABLE_SPAMASSASSIN=0 \
        --env ENABLE_OPENDKIM=0 --env ENABLE_FAIL2BAN=0 \
        --volume "$WORK_DIR/config:/tmp/docker-mailserver" \
        --volume "$WORK_DIR/managed:/tmp/docker-mailserver/managed:ro" --volume "$WORK_DIR/tls:/tmp/dms/custom-certs:ro" \
        --volume "$WORK_DIR/data:/var/mail" --volume "$WORK_DIR/state:/var/mail-state" \
        --volume "$WORK_DIR/logs:/var/log/mail" "$IMAGE" >/dev/null
}

function wait_healthy() {
    local waited=0 status
    while ((waited < HEALTH_WAIT_SECONDS)); do
        status="$(docker inspect --format '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null || true)"
        [[ "$status" == "healthy" ]] && return 0
        sleep 5
        waited=$((waited + 5))
    done
    docker logs --tail 40 "$CONTAINER" >&2 || true
    fail "the DMS did not become healthy within ${HEALTH_WAIT_SECONDS}s"
}

function probe() {
    local address
    address="$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$CONTAINER")"
    (cd "$ROOT_DIR" && uv run --no-sync python tools/provisioning-integration/probe.py --host "$address" \
        --hostname "$FQDN" --cert "$WORK_DIR/tls/fullchain.pem" \
        --credentials "$WORK_DIR/secrets/.bootstrap-mailbox-credentials") || {
        docker logs --tail 60 "$CONTAINER" >&2 || true
        fail "the IMAP/SMTP probe failed"
    }
}

function main() {
    local before after
    while (($# > 0)); do
        case "$1" in
            --image) DMS_MANAGER_PROVISIONING_IT_IMAGE="${2:?--image needs a value}"; shift 2 ;;
            --help) usage; exit 0 ;;
            *) usage >&2; exit 2 ;;
        esac
    done
    check_dependencies
    IMAGE="$(resolve_image)"
    WORK_DIR="$(mktemp -d /tmp/dms-prov-it.XXXXXX)"
    CONTAINER="dms-prov-it-$$"
    trap cleanup EXIT
    mkdir "$WORK_DIR"/{config,managed,tls,secrets,manager-secrets,data,state,logs}

    bootstrap || fail "the bootstrap on empty volumes failed"
    pass "bootstrap prepared empty volumes"
    before="$(fingerprint)"

    start_dms
    wait_healthy
    pass "official image $IMAGE started healthy"
    probe
    [[ "$(docker exec "$CONTAINER" printenv POSTMASTER_ADDRESS)" == "$(cut -d'|' -f1 "$WORK_DIR/managed/postfix-accounts.cf")" ]] \
        || fail "POSTMASTER_ADDRESS differs from the initial mailbox"
    pass "POSTMASTER_ADDRESS equals the initial mailbox"

    docker restart "$CONTAINER" >/dev/null
    wait_healthy
    bootstrap || fail "the second bootstrap failed"
    after="$(fingerprint)"
    [[ "$before" == "$after" ]] || fail "restart or second bootstrap changed files or credentials"
    probe
    pass "restart and second bootstrap changed nothing"
}

main "$@"
