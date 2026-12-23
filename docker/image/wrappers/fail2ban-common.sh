#!/usr/bin/env bash
#
# docker/image/wrappers/fail2ban-common.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Shared functions of fail2ban-on and fail2ban-off. Sourced, never run; root only, called by the Privileged_Executor.
# `__setup__security__fail2ban` of DMS v17.0.0 (setup.d/security/misc.sh) is called as it is.

DMS_WRAPPER="fail2ban wrapper"
FAIL2BAN_PRISTINE_TREE=${FAIL2BAN_PRISTINE_TREE:-/opt/dms-image/pristine/tree}
FAIL2BAN_STATUS_FILE=${FAIL2BAN_STATUS_FILE:-/proc/self/status}

# shellcheck source=./dms-common.sh
source "${BASH_SOURCE[0]%/*}/dms-common.sh" || exit 1
dms_source /usr/local/bin/setup.d/security/misc.sh

# CAP_NET_ADMIN is bit 12; without it nftables refuses every ban, so fail2ban would only look active.
function fail2ban_has_net_admin() {
  local MASK
  MASK=$(awk '$1 == "CapEff:" { print $2 }' "${FAIL2BAN_STATUS_FILE}")
  [[ -n ${MASK} ]] && (( (16#${MASK} >> 12) & 1 ))
}

function fail2ban_wait_ping() {
  for ((TRY = 0; TRY < 40; TRY++)); do
    dms_timeout fail2ban-client ping >/dev/null 2>&1 && return 0
    sleep 0.5
  done
  dms_fail "fail2ban does not answer after 20 s"
}
