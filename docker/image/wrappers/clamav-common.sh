#!/usr/bin/env bash
#
# docker/image/wrappers/clamav-common.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Shared functions of clamav-on and clamav-off. Sourced, never run; root only, called by the Privileged_Executor.
#
# DMS functions of v17.0.0 (setup.d/security/misc.sh, rspamd.sh) are called as they are; this file adds the
# cleanups DMS does not do and neutralizes the abort path of the sourced helpers.

CLAMAV_AMAVIS_FILE=/etc/amavis/conf.d/61-dms_auto_generated
CLAMAV_PRISTINE_DIR=/usr/local/lib/dms-image/pristine
CLAMAV_STATE_DIR=/var/mail-state
CLAMAV_BYPASS_PATTERN='^@bypass_virus_checks_maps = (1);$'
CLAMAV_AMAVIS_END='1;  # ensure a defined return'
CLAMAV_SUPERVISORCTL=(/usr/bin/supervisorctl -c /etc/supervisor/supervisord.conf)

function clamav_fail() {
  echo "clamav wrapper: ${1}" >&2
  exit "${2:-1}"
}

# DMS helpers, variable stack and the two setup files that hold the ClamAV functions.
for CLAMAV_DMS_FILE in /usr/local/bin/helpers/index.sh /usr/local/bin/variables-stack.sh \
  /usr/local/bin/setup.d/security/misc.sh /usr/local/bin/setup.d/security/rspamd.sh; do
  # shellcheck source=/dev/null
  source "${CLAMAV_DMS_FILE}" || clamav_fail "cannot load ${CLAMAV_DMS_FILE}"
done

# The patched `_shutdown` of error.sh stops every DMS program; a panic inside a wrapper must only end the wrapper.
function _shutdown() {
  _log 'error' "${1:-_shutdown called without message}"
  exit 1
}

# `__setup__security__clamav` appends to the file its caller names in this variable.
export DMS_AMAVIS_FILE=${CLAMAV_AMAVIS_FILE}

function clamav_load_dms() {
  _early_variables_setup || clamav_fail "the DMS variable setup failed"
  _rspamd_get_envs
}

function clamav_expect_switch() {
  [[ ${ENABLE_CLAMAV:-} == "${1}" ]] || clamav_fail "ENABLE_CLAMAV is '${ENABLE_CLAMAV:-}' in the active value file, expected '${1}'" 2
}

function clamav_dms_running() {
  "${CLAMAV_SUPERVISORCTL[@]}" status mailserver 2>/dev/null | grep -q -E '^mailserver +(RUNNING|STARTING)'
}

function clamav_remove_bypass_line() {
  [[ -f ${CLAMAV_AMAVIS_FILE} ]] || return 0
  sed -i -e "/${CLAMAV_BYPASS_PATTERN}/d" "${CLAMAV_AMAVIS_FILE}"
}

# DMS appends the bypass line while it still writes the file, so the closing `1;` line stays last.
function clamav_keep_amavis_end_last() {
  [[ -f ${CLAMAV_AMAVIS_FILE} ]] || return 0
  sed -i -e '/^1;  # ensure a defined return$/d' "${CLAMAV_AMAVIS_FILE}" || return 1
  printf '%s\n' "${CLAMAV_AMAVIS_END}" >>"${CLAMAV_AMAVIS_FILE}"
}

# Same steps as the `lib/clamav` entry of `_setup_save_states`, for this one directory only.
function clamav_link_state_dir() {
  local DEST="${CLAMAV_STATE_DIR}/lib-clamav" SERVICEDIR=/var/lib/clamav
  [[ -d ${CLAMAV_STATE_DIR} ]] || return 0
  if [[ -d ${DEST} ]]; then
    rm -rf "${SERVICEDIR}" || return 1
  elif [[ -d ${SERVICEDIR} ]]; then
    mv "${SERVICEDIR}" "${DEST}" || return 1
  else
    clamav_fail "${SERVICEDIR} should exist but is missing"
  fi
  ln -s "${DEST}" "${SERVICEDIR}"
}

function clamav_restore_logrotate() {
  cp -a "${CLAMAV_PRISTINE_DIR}"/clamav-* /etc/logrotate.d/
}

function clamav_program_state() {
  "${CLAMAV_SUPERVISORCTL[@]}" status "${1}" 2>/dev/null | awk -v name="${1}" '$1 == name { print $2 }'
}

function clamav_control() {
  local ACTION=${1} PROGRAM=${2} WANT=${3}
  local CODE=0
  "${CLAMAV_SUPERVISORCTL[@]}" "${ACTION}" "${PROGRAM}" >/dev/null 2>&1 || CODE=$?
  # A failed restart can leave the old process RUNNING; start and stop stay idempotent through the state check.
  [[ ${ACTION} != restart || ${CODE} -eq 0 ]] || clamav_fail "supervisorctl restart ${PROGRAM} failed with exit code ${CODE}"
  [[ $(clamav_program_state "${PROGRAM}") == "${WANT}" ]] || clamav_fail "supervisorctl ${ACTION} ${PROGRAM} did not reach ${WANT}"
}

# Rspamd and Amavis read their ClamAV settings at start only.
function clamav_restart_consumers() {
  if [[ ${ENABLE_RSPAMD:-0} -eq 1 ]]; then
    clamav_control restart rspamd RUNNING
  fi
  if [[ ${ENABLE_AMAVIS:-0} -eq 1 ]]; then
    clamav_control restart amavis RUNNING
  fi
}
