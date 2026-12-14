#!/usr/bin/env bash
#
# docker/image/wrappers/postgrey-common.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Shared functions of postgrey-on and postgrey-off. Sourced, never run; root only, called by the Privileged_Executor.
# `__setup__security__postgrey` of DMS v17.0.0 (setup.d/security/misc.sh) is called as it is.

DMS_WRAPPER="postgrey wrapper"
POSTGREY_MAIN_CF=/etc/postfix/main.cf
POSTGREY_PORT=10023

# shellcheck source=./dms-common.sh
source "${BASH_SOURCE[0]%/*}/dms-common.sh" || exit 1
dms_source /usr/local/bin/setup.d/security/misc.sh

# `__setup__security__postgrey` appends the policy fragment on every call, so a repeated call needs this removal first.
function postgrey_remove_fragment() {
  sed -i -E 's/, check_policy_service inet:127\.0\.0\.1:10023//g' "${POSTGREY_MAIN_CF}"
}

function postgrey_wait_port() {
  dms_wait_port "${POSTGREY_PORT}" "${1}"
}
