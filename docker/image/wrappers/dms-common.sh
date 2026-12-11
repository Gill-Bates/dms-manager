#!/usr/bin/env bash
#
# docker/image/wrappers/dms-common.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Shared functions of the handler wrappers after H0. Sourced, never run; root only, called by the Privileged_Executor.
# clamav-common.sh keeps its own copies until the ClamAV wrappers move here (follow-up, needs a CLAMAV gate run).

DMS_STATE_DIR=/var/mail-state
DMS_SUPERVISORCTL=(/usr/bin/supervisorctl -c /etc/supervisor/supervisord.conf)

function dms_fail() {
  echo "${DMS_WRAPPER:-wrapper}: ${1}" >&2
  exit "${2:-1}"
}

# DMS helpers and variable stack; a wrapper sources its own setup.d file with dms_source.
for DMS_COMMON_FILE in /usr/local/bin/helpers/index.sh /usr/local/bin/variables-stack.sh; do
  # shellcheck source=/dev/null
  source "${DMS_COMMON_FILE}" || dms_fail "cannot load ${DMS_COMMON_FILE}"
done

function dms_source() {
  # shellcheck source=/dev/null
  source "${1}" || dms_fail "cannot load ${1}"
}

# The patched `_shutdown` of error.sh stops every DMS program; a panic inside a wrapper must only end the wrapper.
function _shutdown() {
  _log 'error' "${1:-_shutdown called without message}"
  exit 1
}

function dms_load() {
  _early_variables_setup || dms_fail "the DMS variable setup failed"
}

function dms_expect_switch() {
  local NAME=${1} WANT=${2}
  [[ ${!NAME:-} == "${WANT}" ]] || dms_fail "${NAME} is '${!NAME:-}' in the active value file, expected '${WANT}'" 2
}

# Without /CONTAINER_START the first DMS start still carries the values and `sedfile` would fail on a no-op edit.
function dms_require_first_start() {
  [[ -f /CONTAINER_START ]] || dms_fail "DMS has not finished its first start" 3
}

function dms_timeout() {
  timeout "${DMS_TIMEOUT:-30}" "$@"
}

# Postfix and Dovecot re-read their files without a restart; every call is bounded.
function dms_reload_mail() {
  _adjust_mtime_for_postfix_maincf
  dms_timeout postfix reload || dms_fail "postfix reload failed"
  dms_timeout dovecot reload || dms_fail "dovecot reload failed"
}

function dms_dms_running() {
  "${DMS_SUPERVISORCTL[@]}" status mailserver 2>/dev/null | grep -q -E '^mailserver +(RUNNING|STARTING)'
}

function dms_program_state() {
  "${DMS_SUPERVISORCTL[@]}" status "${1}" 2>/dev/null | awk -v name="${1}" '$1 == name { print $2 }'
}

function dms_control() {
  local ACTION=${1} PROGRAM=${2} WANT=${3}
  local CODE=0
  "${DMS_SUPERVISORCTL[@]}" "${ACTION}" "${PROGRAM}" >/dev/null 2>&1 || CODE=$?
  # A failed restart can leave the old process RUNNING; start and stop stay idempotent through the state check.
  [[ ${ACTION} != restart || ${CODE} -eq 0 ]] || dms_fail "supervisorctl restart ${PROGRAM} failed with exit code ${CODE}"
  [[ $(dms_program_state "${PROGRAM}") == "${WANT}" ]] || dms_fail "supervisorctl ${ACTION} ${PROGRAM} did not reach ${WANT}"
}

# A program with startsecs=0 is RUNNING at once, so the listening port is the proof that it came up (or went down).
function dms_wait_port() {
  local PORT=${1} WANT=${2} TRIES=${3:-40}
  for ((TRY = 0; TRY < TRIES; TRY++)); do
    if (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; then
      [[ ${WANT} == open ]] && return 0
    else
      [[ ${WANT} == closed ]] && return 0
    fi
    sleep 0.5
  done
  dms_fail "port ${PORT} is not ${WANT} after $((TRIES / 2)) s"
}

# Same steps as the matching entry of `_setup_save_states` (mail_state.sh), for this one directory and idempotent.
function dms_link_state_dir() {
  local NAME=${1} OWNER=${2} DEST="${DMS_STATE_DIR}/lib-${1}" SERVICEDIR="/var/lib/${1}"
  if [[ -L ${SERVICEDIR} && $(readlink "${SERVICEDIR}") == "${DEST}" && -d ${DEST} ]]; then
    :
  elif [[ -d ${DEST} ]]; then
    rm -rf "${SERVICEDIR}" || return 1
    ln -s "${DEST}" "${SERVICEDIR}" || return 1
  elif [[ -d ${SERVICEDIR} ]]; then
    mv "${SERVICEDIR}" "${DEST}" || return 1
    ln -s "${DEST}" "${SERVICEDIR}" || return 1
  else
    dms_fail "${SERVICEDIR} should exist but is missing"
  fi
  chown -R "${OWNER}:${OWNER}" "${DEST}"
}
