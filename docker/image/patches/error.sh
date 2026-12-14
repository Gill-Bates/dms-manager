#!/bin/bash
# Derived from docker-mailserver target/scripts/helpers/error.sh (v17.0.0), MIT License,
# Copyright (c) the docker-mailserver contributors. Changes: _shutdown (ADR-005 Patch_Inventory).
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
function _exit_with_error() {
  if [[ -n ${1:-} ]]; then
    _log 'error' "${1}"
  else
    _log 'error' "Call to '_exit_with_error' is missing a message to log"
  fi

  _log 'error' 'Aborting'
  exit "${2:-1}"
}

# `dms_panic` methods are appropriate when the type of error is a not recoverable,
# or needs to be very clear to the user about misconfiguration.
#
# Method is called with args:
# PANIC_TYPE => (Internal value for matching). You should use the convenience methods below based on your panic type.
# PANIC_INFO => Provide your own message string to insert into the error message for that PANIC_TYPE.
# PANIC_SCOPE => Optionally provide a string for debugging to better identify/locate the source of the panic.
function dms_panic() {
  local PANIC_TYPE=${1:-}
  local PANIC_INFO=${2:-}
  local PANIC_SCOPE=${3:-}

  local SHUTDOWN_MESSAGE

  case "${PANIC_TYPE:-}" in
    ( 'fail-init' ) # PANIC_INFO == <name of service or process that failed to start / initialize>
      SHUTDOWN_MESSAGE="Failed to start ${PANIC_INFO}!"
      ;;

    ( 'no-env' ) # PANIC_INFO == <ENV VAR name>
      SHUTDOWN_MESSAGE="Environment Variable: ${PANIC_INFO} is not set!"
      ;;

    ( 'no-file' ) # PANIC_INFO == <invalid filepath>
      SHUTDOWN_MESSAGE="Missing expected file(s): ${PANIC_INFO}"
      ;;

    ( 'misconfigured' ) # PANIC_INFO == <something possibly misconfigured, eg an ENV var>
      SHUTDOWN_MESSAGE="${PANIC_INFO} appears to be misconfigured, please verify."
      ;;

    ( 'invalid-value' ) # PANIC_INFO == <an unsupported or invalid value, eg in a case match>
      SHUTDOWN_MESSAGE="Invalid value for ${PANIC_INFO}!"
      ;;

    ( 'general' )
      SHUTDOWN_MESSAGE=${PANIC_INFO}
      ;;

    ( * ) # `dms_panic` was called directly without a valid PANIC_TYPE
      SHUTDOWN_MESSAGE='Something broke :('
      ;;
  esac

  if [[ -n ${PANIC_SCOPE:-} ]]; then
    _shutdown "${PANIC_SCOPE} | ${SHUTDOWN_MESSAGE}"
  else
    _shutdown "${SHUTDOWN_MESSAGE}"
  fi
}

# Convenience wrappers based on type:
function _dms_panic__fail_init     { dms_panic 'fail-init'     "${1:-}" "${2:-}" "${3:-}" ; }
function _dms_panic__no_env        { dms_panic 'no-env'        "${1:-}" "${2:-}" "${3:-}" ; }
function _dms_panic__no_file       { dms_panic 'no-file'       "${1:-}" "${2:-}" "${3:-}" ; }
function _dms_panic__misconfigured { dms_panic 'misconfigured' "${1:-}" "${2:-}" "${3:-}" ; }
function _dms_panic__invalid_value { dms_panic 'invalid-value' "${1:-}" "${2:-}" "${3:-}" ; }
function _dms_panic__general       { dms_panic 'general'       "${1:-}" "${2:-}" "${3:-}" ; }

# Call this method when you want to panic (i.e. emit an 'ERROR' log, and exit uncleanly).
# `dms_panic` methods should be preferred if your failure type is supported.
trap "exit 1" SIGUSR1
SCRIPT_PID=${$}
# Unified image: DMS never signals PID 1 (supervisord) and never stops itself through supervisorctl.
DMS_FAILURE_FILE=/run/dms-executor/dms-failure.json
# Durable restore need in the root-owned TLS directory; it survives a container recreate, /run does not.
DMS_RESTORE_MARKER=${DMS_RESTORE_MARKER:-/etc/dms-certs/.dms-restore-needed}
DMS_PROGRAMS=(cron rsyslog fail2ban opendkim opendmarc dovecot clamav postgrey amavis rspamd rspamd-valkey
  fetchmail postfix changedetector postsrsd update-check mta-sts-daemon getmail saslauthd_ldap saslauthd_rimap)

# Records that the pristine trees must be restored before the next start; a failed write is logged and the volatile state still decides.
function _write_restore_marker() {
  local TEMP_FILE
  TEMP_FILE=$(mktemp "${DMS_RESTORE_MARKER}.XXXXXX" 2>/dev/null) \
    && chmod 0600 "${TEMP_FILE}" && mv -f "${TEMP_FILE}" "${DMS_RESTORE_MARKER}" && return 0
  [[ -z ${TEMP_FILE:-} ]] || rm -f "${TEMP_FILE}"
  _log 'error' "Cannot write ${DMS_RESTORE_MARKER}; the restore need survives only until the container is recreated"
  return 0
}
# Writes the DMS_Failure_State atomically: root-owned, readable for the manager group.
function _write_failure_state() {
  local PHASE=${1} MESSAGE=${2} STATUS TEMP_FILE
  _write_restore_marker
  # The executor restores the pristine trees before a retry only while this file exists, so a lost write is logged.
  [[ -d ${DMS_FAILURE_FILE%/*} ]] || { _log 'error' "No directory for ${DMS_FAILURE_FILE}; the failure state is lost"; return 0; }
  STATUS=$(supervisorctl status 2>&1 || true)
  TEMP_FILE=$(mktemp "${DMS_FAILURE_FILE}.XXXXXX") || { _log 'error' "Cannot create a temporary file for ${DMS_FAILURE_FILE}"; return 0; }
  if python3 -c '
import json, sys, datetime
programs = {}
for line in sys.argv[3].splitlines():
    fields = line.split()
    if len(fields) >= 2:
        programs[fields[0]] = fields[1]
state = {"phase": sys.argv[1], "message": sys.argv[2], "programs": programs,
         "time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
json.dump(state, sys.stdout)' "${PHASE}" "${MESSAGE}" "${STATUS}" >"${TEMP_FILE}" 2>/dev/null \
    && chgrp 10001 "${TEMP_FILE}" && chmod 0640 "${TEMP_FILE}" && mv -f "${TEMP_FILE}" "${DMS_FAILURE_FILE}"; then
    return 0
  fi
  rm -f "${TEMP_FILE}"
  _log 'error' "Cannot write ${DMS_FAILURE_FILE}; the failure state is lost"
  return 0
}
# Prints every DMS program that is not confirmed stopped (anything but STOPPED, EXITED or FATAL, or missing); an unreadable status counts as unverified.
function _programs_still_up() {
  local STATUS
  STATUS=$(supervisorctl status 2>/dev/null) || true
  [[ -n ${STATUS} ]] || { echo 'status-unreadable'; return 0; }
  awk -v list="${DMS_PROGRAMS[*]}" 'BEGIN { n = split(list, a, " "); for (i = 1; i <= n; i++) want[a[i]] = 1 }
    ($1 in want) { seen[$1] = 1; if ($2 !~ /^(STOPPED|EXITED|FATAL)$/) print $1 }
    END { for (name in want) if (!(name in seen)) print name }' <<<"${STATUS}"
}

function _shutdown() {
  local PROGRAM STILL_UP
  _log 'error' "${1:-_shutdown called without message}"
  _log 'error' 'Shutting down'
  _write_failure_state 'aborting' "${1:-_shutdown called without message}"
  for PROGRAM in "${DMS_PROGRAMS[@]}"; do
    supervisorctl stop "${PROGRAM}" >/dev/null 2>&1 || true
  done
  STILL_UP=$(_programs_still_up | tr '\n' ' ')
  if [[ -z ${STILL_UP} ]]; then
    _write_failure_state 'stopped' "${1:-_shutdown called without message}"
  else
    _log 'error' "DMS programs still up after the shutdown: ${STILL_UP}"
    _write_failure_state 'stop-incomplete' "${1:-_shutdown called without message} (still up: ${STILL_UP% })"
  fi
  sleep 1
  kill -SIGUSR1 "${SCRIPT_PID}" # Stop start-mailserver.sh execution, even when _shutdown() is called from a subshell.
}

# Calling this function sets up a handler for the `ERR` signal, that occurs when
# a simple command fails outside of a condition (`if`/`while` test, `&&`/`||` list except its last command, `!`).
#
# This is mostly useful for debugging. It also helps when using something like `set -eE`,
# as it shows where the script aborts.
function _trap_err_signal() {
  trap '__log_unexpected_error "${FUNCNAME[0]:-}" "${BASH_COMMAND:-}" "${LINENO:-}" "${?:-}"' ERR

  # shellcheck disable=SC2317
  function __log_unexpected_error() {
    local MESSAGE="Unexpected error occurred :: script = ${SCRIPT:-${0}} "
    MESSAGE+=" | function = ${1:-none (global)}"
    MESSAGE+=" | command = ${2:-?}"
    MESSAGE+=" | line = ${3:-?}"
    MESSAGE+=" | exit code = ${4:-?}"

    _log 'error' "${MESSAGE}"
    return 0
  }
}
