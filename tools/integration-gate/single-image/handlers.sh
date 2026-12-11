#!/usr/bin/env bash
#
# tools/integration-gate/single-image/handlers.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Group HANDLERS (task 49.6): per handler slice one checkpoint against the real DMS. Sourced by run.sh, never run.
# H1: services.postgrey.enabled through the executor path (staging file, apply-start-settings), wrappers and read-state.

H1_FRAGMENT="check_policy_service inet:127.0.0.1:10023"
H1_STAGING=/var/lib/dms-manager/executor-staging/start

# Stages the value as the manager and lets the executor apply it; prints the executor answer.
function h1_apply() {
    as_manager "${S_CONTAINER}" bash -c 'printf %s "$1" >"$2/ENABLE_POSTGREY"' _ "$1" "${H1_STAGING}" || return 1
    executor_call "${S_CONTAINER}" apply-start-settings '{"variables":["ENABLE_POSTGREY"]}'
}
function h1_observe() { executor_call "${S_CONTAINER}" read-state '{"area":"services"}' | jq -c '.result'; }
function h1_fragments() {
    timeout 120 docker exec "${S_CONTAINER}" postconf -h smtpd_recipient_restrictions | grep -o "${H1_FRAGMENT}" | wc -l
}
function h1_queue() { timeout 120 docker exec "${S_CONTAINER}" bash -c 'postqueue -j | wc -l'; }
# A policy request from outside mynetworks to a non-whitelisted recipient (Postgrey whitelists postmaster@ and abuse@); a mail from inside the container passes permit_mynetworks first.
function h1_policy_answer() {
    timeout 120 docker exec "${S_CONTAINER}" python3 -c "
import socket
s = socket.create_connection(('127.0.0.1', 10023), timeout=10)
s.sendall(b'request=smtpd_access_policy\nprotocol_state=RCPT\nprotocol_name=SMTP\nclient_address=203.0.113.77\nclient_name=unknown\nhelo_name=probe.example\nsender=h1@probe.example\nrecipient=h1-probe@${LIFECYCLE_DOMAIN}\n\n')
print(s.recv(4096).decode().strip().replace(chr(10), ' '))" 2>&1
}
function h1_port_open() { timeout 120 docker exec "${S_CONTAINER}" bash -c '(exec 3<>/dev/tcp/127.0.0.1/10023) 2>/dev/null'; }
function h1_mail_accepted() {
    timeout 120 docker exec "${S_CONTAINER}" python3 -c "
import smtplib
with smtplib.SMTP('127.0.0.1', 25, timeout=30) as c:
    c.sendmail('h1@${LIFECYCLE_DOMAIN}', ['postmaster@${LIFECYCLE_DOMAIN}'], 'Subject: h1 handler check\n\nbody\n')
print('accepted')" 2>&1
}
function h1_state() {
    local answer observed
    observed=$(h1_observe)
    answer="enabled=$(jq -c .enabled <<<"${observed}") program=$(jq -r .program <<<"${observed}") fragments=$(h1_fragments)"
    echo "${answer}"
}
function handlers_h1() {
    local on off again policy mail queue_before queue_after wrapper_rc state
    open_scenario h1 && run_wizard && scenario_dms_up || { record HANDLERS.h1-on failed "stack, wizard or DMS start failed (${WIZARD_OUT:-})"; close_scenario; return; }
    queue_before=$(h1_queue)
    on=$(h1_apply 1)
    state=$(h1_state)
    policy=$(h1_policy_answer)
    if jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${on}" >/dev/null 2>&1 \
        && [[ "${state}" == "enabled=true program=RUNNING fragments=1" ]] && h1_port_open \
        && [[ "${policy,,}" == *"action=defer_if_permit"* && "${policy}" == *"Delayed by Postgrey"* ]]; then
        record HANDLERS.h1-on passed "ENABLE_POSTGREY=1 through the executor: ${state}; policy port answers; policy request from 203.0.113.77: ${policy}"
    else
        record HANDLERS.h1-on failed "answer: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-600); state: ${state}; policy: ${policy}"
    fi
    # Both wrappers run again as root with the active value files: the fragment must not be added twice.
    timeout 120 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/postgrey-on >"${WORK_DIR}/h1-on-again-1.log" 2>&1
    wrapper_rc=$?
    timeout 120 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/postgrey-on >"${WORK_DIR}/h1-on-again-2.log" 2>&1
    wrapper_rc="${wrapper_rc}/$?"
    again=$(h1_state)
    if [[ "${wrapper_rc}" == "0/0" && "${again}" == "enabled=true program=RUNNING fragments=1" ]]; then
        record HANDLERS.h1-idempotent passed "postgrey-on twice more on an enabled system, exit ${wrapper_rc}: ${again}"
    else
        record HANDLERS.h1-idempotent failed "exit ${wrapper_rc}; ${again}; $(tail -n 3 "${WORK_DIR}/h1-on-again-2.log" | tr '\n' ' ')"
    fi
    off=$(h1_apply 0)
    state=$(h1_state)
    mail=$(h1_mail_accepted)
    queue_after=$(h1_queue)
    if jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${off}" >/dev/null 2>&1 \
        && [[ "${state}" == "enabled=false program=STOPPED fragments=0" ]] && ! h1_port_open \
        && [[ "${mail}" == accepted && "${queue_after}" == "${queue_before}" ]]; then
        record HANDLERS.h1-off passed "ENABLE_POSTGREY=0 through the executor: ${state}; policy port refuses; mail to the postmaster ${mail}; queue entries ${queue_before} before, ${queue_after} after"
    else
        record HANDLERS.h1-off failed "answer: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-600); state: ${state}; mail: ${mail}; queue ${queue_before}/${queue_after}"
    fi
    close_scenario
}
function group_handlers() {
    handlers_h1
}
