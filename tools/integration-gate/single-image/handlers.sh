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
# H2: the four Rspamd and Sieve keys, applied together and reset through the executor path (HD4: observed with rspamadm configdump).
H2_VARIABLES='"RSPAMD_GREYLISTING","RSPAMD_LEARN","MOVE_SPAM_TO_JUNK","RSPAMD_CHECK_AUTHENTICATED"'
function h2_apply() {
    as_manager "${S_CONTAINER}" bash -c '
        printf %s "$1" >"$5/RSPAMD_GREYLISTING"; printf %s "$2" >"$5/RSPAMD_LEARN"
        printf %s "$3" >"$5/MOVE_SPAM_TO_JUNK"; printf %s "$4" >"$5/RSPAMD_CHECK_AUTHENTICATED"' _ "$1" "$2" "$3" "$4" "${H1_STAGING}" || return 1
    executor_call "${S_CONTAINER}" apply-start-settings "{\"variables\":[${H2_VARIABLES}]}"
}
# greylisting, learning, move_to_junk, check_authenticated as the observation of the running service reports them
function h2_state() {
    executor_call "${S_CONTAINER}" read-state '{"area":"rspamd"}' | jq -r '.result | "\(.greylisting) \(.learning) \(.move_to_junk) \(.check_authenticated)"'
}
function h2_dump() { timeout 120 docker exec "${S_CONTAINER}" rspamadm configdump "$1" 2>&1; }
function h2_rspamd_running() { timeout 120 docker exec "${S_CONTAINER}" supervisorctl -c /etc/supervisor/supervisord.conf status rspamd | grep -q RUNNING; }
function h2_counts() {
    timeout 120 docker exec "${S_CONTAINER}" bash -c 'f=/etc/dovecot/conf.d/90-sieve.conf; echo "learn_spam=$(grep -c "sieve_script learn_spam" $f) learn_ham=$(grep -c "sieve_script learn_ham" $f) spam_to_junk=$(grep -c "sieve_script spam_to_junk" $f)"'
}
function handlers_h2() {
    local on off state dump_grey dump_settings counts mail queue_before queue_after rc
    open_scenario h2 && run_wizard && scenario_dms_up || { record HANDLERS.h2-on failed "stack, wizard or DMS start failed (${WIZARD_OUT:-})"; close_scenario; return; }
    queue_before=$(h1_queue)
    on=$(h2_apply 1 1 0 1)
    state=$(h2_state)
    dump_grey=$(h2_dump greylist | grep -E '^\s*enabled' | head -n 1 | tr -d ' ')
    dump_settings=$(h2_dump settings | grep -c -E '^\s*"?authenticated"?\s*[=:]?\s*\{')
    counts=$(h2_counts)
    if jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${on}" >/dev/null 2>&1 \
        && [[ "${state}" == "true true false true" && "${dump_grey}" == enabled=true* && "${dump_settings}" == 0 ]] \
        && [[ "${counts}" == "learn_spam=1 learn_ham=1 spam_to_junk=0" ]] && h2_rspamd_running; then
        record HANDLERS.h2-on passed "the four keys through the executor: observed ${state}; rspamadm configdump greylist ${dump_grey}, settings with ${dump_settings} authenticated blocks; ${counts}; rspamd RUNNING"
    else
        record HANDLERS.h2-on failed "answer: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-600); state: ${state}; greylist: ${dump_grey}; authenticated blocks: ${dump_settings}; ${counts}"
    fi
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-apply >"${WORK_DIR}/h2-again-1.log" 2>&1
    rc=$?
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-apply >"${WORK_DIR}/h2-again-2.log" 2>&1
    rc="${rc}/$?"
    state=$(h2_state)
    counts=$(h2_counts)
    if [[ "${rc}" == "0/0" && "${state}" == "true true false true" && "${counts}" == "learn_spam=1 learn_ham=1 spam_to_junk=0" ]]; then
        record HANDLERS.h2-idempotent passed "rspamd-apply twice more on the applied values, exit ${rc}: ${state}; ${counts}"
    else
        record HANDLERS.h2-idempotent failed "exit ${rc}; ${state}; ${counts}; $(tail -n 3 "${WORK_DIR}/h2-again-2.log" | tr '\n' ' ')"
    fi
    off=$(h2_apply 0 0 1 0)
    state=$(h2_state)
    dump_grey=$(h2_dump greylist | grep -E '^\s*enabled' | head -n 1 | tr -d ' ')
    dump_settings=$(h2_dump settings | grep -c -E '^\s*"?authenticated"?\s*[=:]?\s*\{')
    counts=$(h2_counts)
    mail=$(h1_mail_accepted)
    queue_after=$(h1_queue)
    if jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${off}" >/dev/null 2>&1 \
        && [[ "${state}" == "false false true false" && "${dump_grey}" == enabled=false* && "${dump_settings}" -ge 1 ]] \
        && [[ "${counts}" == "learn_spam=0 learn_ham=0 spam_to_junk=1" ]] && h2_rspamd_running \
        && [[ "${mail}" == accepted && "${queue_after}" == "${queue_before}" ]]; then
        record HANDLERS.h2-off passed "reset through the executor: observed ${state}; greylist ${dump_grey}, ${dump_settings} authenticated blocks; ${counts}; mail ${mail}; queue entries ${queue_before} before, ${queue_after} after"
    else
        record HANDLERS.h2-off failed "answer: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-600); state: ${state}; greylist: ${dump_grey}; authenticated blocks: ${dump_settings}; ${counts}; mail: ${mail}; queue ${queue_before}/${queue_after}"
    fi
    close_scenario
}
# NAME=value pairs staged by the manager user and applied in one executor call
function h3_apply() {
    local pair names=()
    for pair in "$@"; do names+=("\"${pair%%=*}\""); done
    as_manager "${S_CONTAINER}" bash -c '
        dir=$1; shift
        for pair in "$@"; do printf %s "${pair#*=}" >"${dir}/${pair%%=*}"; done' _ "${H1_STAGING}" "$@" || return 1
    executor_call "${S_CONTAINER}" apply-start-settings "{\"variables\":[$(IFS=,; echo "${names[*]}")]}"
}
function h3_state() {
    executor_call "${S_CONTAINER}" read-state '{"area":"postfix"}' | jq -r '.result | "\(.tls_level) \(.postscreen_action) \(.relay_default_host)"'
}
# the SIZE the SMTP service announces; every wait is bounded
function h3_ehlo_size() {
    timeout 60 docker exec "${S_CONTAINER}" bash -c '
        exec 3<>/dev/tcp/127.0.0.1/25 || exit 1
        read -r -t 10 _ <&3
        printf "EHLO h3.test\r\n" >&3
        while read -r -t 10 line <&3; do
            [[ ${line} == "250-SIZE "* || ${line} == "250 SIZE "* ]] && { echo "${line##*SIZE }" | tr -dc "0-9"; break; }
            [[ ${line} == "250 "* ]] && break
        done
        printf "QUIT\r\n" >&3'
}
function h3_postfix_running() { timeout 120 docker exec "${S_CONTAINER}" supervisorctl -c /etc/supervisor/supervisord.conf status postfix dovecot | grep -c RUNNING; }
# One checkpoint for the group: three easily observed keys plus the postscreen action; the rest is covered by the unit tests.
function handlers_h3() {
    local on off state size relay running_on running_off
    open_scenario h3 && run_wizard && scenario_dms_up || { record HANDLERS.h3 failed "stack, wizard or DMS start failed (${WIZARD_OUT:-})"; close_scenario; return; }
    on=$(h3_apply TLS_LEVEL=intermediate POSTFIX_MESSAGE_SIZE_LIMIT=20480000 DEFAULT_RELAY_HOST=relay.example.test POSTSCREEN_ACTION=drop)
    state=$(h3_state)
    size=$(h3_ehlo_size)
    relay=$(timeout 120 docker exec "${S_CONTAINER}" postconf -h relayhost)
    running_on=$(h3_postfix_running)
    off=$(h3_apply TLS_LEVEL=modern POSTFIX_MESSAGE_SIZE_LIMIT=10240000 POSTSCREEN_ACTION=enforce DEFAULT_RELAY_HOST=)
    running_off=$(h3_postfix_running)
    if jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${on}" >/dev/null 2>&1 \
        && [[ "${state}" == "intermediate drop relay.example.test" && "${size}" == 20480000 && "${relay}" == relay.example.test && "${running_on}" == 2 ]] \
        && jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${off}" >/dev/null 2>&1 \
        && [[ "$(h3_state)" == "modern enforce " && "$(h3_ehlo_size)" == 10240000 && "${running_off}" == 2 && -z "$(timeout 120 docker exec "${S_CONTAINER}" postconf -h relayhost)" ]]; then
        record HANDLERS.h3 passed "tls.level, mail.message_size_limit, relay.default_host and smtp.postscreen.action through the executor: observed ${state}; EHLO SIZE ${size}; postconf relayhost ${relay}; postfix and dovecot RUNNING; reset to modern, enforce, SIZE 10240000 and an empty relay host (observed and postconf relayhost empty)"
    else
        record HANDLERS.h3 failed "on: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-600); state: ${state}; SIZE: ${size}; relayhost: ${relay}; running ${running_on}; off: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-400); running ${running_off}"
    fi
    close_scenario
}
# H4: the three SRS keys through the executor; the rewrite is proven at the lookup port Postfix itself queries, not by forwarding a mail to an outside host.
H4_ADDRESS=user@example.org
function h4_state() {
    executor_call "${S_CONTAINER}" read-state '{"area":"srs"}' | jq -r '.result | "\(.enabled) \(.exclude_domains) \(.sender_classes)"'
}
function h4_lookup() { timeout 60 docker exec "${S_CONTAINER}" postmap -q "${H4_ADDRESS}" tcp:localhost:10001 2>/dev/null; }
function h4_params() {
    timeout 120 docker exec "${S_CONTAINER}" postconf -h sender_canonical_maps sender_canonical_classes recipient_canonical_maps recipient_canonical_classes | tr '\n' '|'
}
function h4_program() { timeout 120 docker exec "${S_CONTAINER}" supervisorctl -c /etc/supervisor/supervisord.conf status postsrsd | awk '{print $2}'; }
function h4_secret_hash() { timeout 120 docker exec "${S_CONTAINER}" bash -c 'sha256sum /etc/postsrsd.secret 2>/dev/null | cut -d" " -f1'; }
function h4_ports_open() {
    timeout 120 docker exec "${S_CONTAINER}" bash -c '(exec 3<>/dev/tcp/127.0.0.1/10001) 2>/dev/null && (exec 3<>/dev/tcp/127.0.0.1/10002) 2>/dev/null'
}
function h4_answer_ok() { jq -e '.ok == true and (.result.steps[0].deviations | length == 0)' <<<"${1}" >/dev/null 2>&1; }
function handlers_h4() {
    local on excluded classes emptied off state params rewrite rewrite_excluded rewrite_back rewrite_again secret_on queue_before queue_after mail
    open_scenario h4 && run_wizard && scenario_dms_up || { record HANDLERS.h4-on failed "stack, wizard or DMS start failed (${WIZARD_OUT:-})"; close_scenario; return; }
    queue_before=$(h1_queue)
    on=$(h3_apply ENABLE_SRS=1)
    state=$(h4_state)
    rewrite=$(h4_lookup)
    secret_on=$(h4_secret_hash)
    if h4_answer_ok "${on}" && [[ "${state}" == "true [] envelope_sender" && "${rewrite}" == SRS0=* && "$(h4_program)" == RUNNING && -n "${secret_on}" ]] && h4_ports_open; then
        record HANDLERS.h4-on passed "ENABLE_SRS=1 through the executor: ${state}; postsrsd RUNNING, both lookup ports answer; ${H4_ADDRESS} becomes ${rewrite}; secret present"
    else
        record HANDLERS.h4-on failed "answer: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-600); state: ${state}; rewrite: ${rewrite}; program: $(h4_program); secret: ${secret_on}"
    fi
    excluded=$(h3_apply SRS_EXCLUDE_DOMAINS=example.org)
    state=$(h4_state)
    rewrite_excluded=$(h4_lookup)
    classes=$(h3_apply SRS_SENDER_CLASSES=envelope_sender,header_sender)
    params=$(h4_params)
    emptied=$(h3_apply SRS_EXCLUDE_DOMAINS=)
    rewrite_back=$(h4_lookup)
    if h4_answer_ok "${excluded}" && h4_answer_ok "${classes}" && h4_answer_ok "${emptied}" \
        && [[ "${state}" == "true [\"example.org\"] envelope_sender" && -z "${rewrite_excluded}" && "${params}" == "tcp:localhost:10001|envelope_sender,header_sender|tcp:localhost:10002|"* && "${rewrite_back}" == SRS0=* ]] \
        && [[ "$(h4_state)" == "true [] envelope_sender,header_sender" ]]; then
        record HANDLERS.h4-config passed "exclude_domains=example.org: no rewrite (${state}); sender_classes envelope_sender,header_sender (${params}); empty list: rewrite back (${rewrite_back})"
    else
        record HANDLERS.h4-config failed "excluded: $(jq -c . <<<"${excluded}" 2>/dev/null | cut -c1-400); state: ${state}; rewrite while excluded: ${rewrite_excluded}; classes: $(jq -c . <<<"${classes}" 2>/dev/null | cut -c1-400); params: ${params}; emptied: $(jq -c . <<<"${emptied}" 2>/dev/null | cut -c1-400); rewrite after: ${rewrite_back}"
    fi
    off=$(h3_apply ENABLE_SRS=0)
    state=$(h4_state)
    params=$(timeout 120 docker exec "${S_CONTAINER}" postconf -n sender_canonical_maps sender_canonical_classes recipient_canonical_maps recipient_canonical_classes)
    mail=$(h1_mail_accepted)
    queue_after=$(h1_queue)
    if h4_answer_ok "${off}" && [[ "${state}" == "false null null" && -z "${params}" && "$(h4_program)" == STOPPED ]] && ! h4_ports_open \
        && [[ "${mail}" == accepted && "${queue_after}" == "${queue_before}" && "$(h4_secret_hash)" == "${secret_on}" ]]; then
        record HANDLERS.h4-off passed "ENABLE_SRS=0 through the executor: ${state}; the four parameters are gone from main.cf, postsrsd STOPPED, ports closed; mail ${mail}; queue entries ${queue_before} before, ${queue_after} after; secret unchanged"
    else
        record HANDLERS.h4-off failed "answer: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-600); state: ${state}; params: ${params}; program: $(h4_program); mail: ${mail}; queue ${queue_before}/${queue_after}; secret now $(h4_secret_hash) before ${secret_on}; ports open: $(h4_ports_open && echo yes || echo no); mail log: $(timeout 60 docker exec "${S_CONTAINER}" tail -n 20 /var/log/mail/mail.log 2>&1 | cut -c1-220 | tr '\n' '|')"
    fi
    on=$(h3_apply ENABLE_SRS=1)
    rewrite_again=$(h4_lookup)
    if h4_answer_ok "${on}" && [[ "$(h4_secret_hash)" == "${secret_on}" && "${rewrite_again}" == "${rewrite}" ]]; then
        record HANDLERS.h4-reuse passed "ENABLE_SRS=1 again: the secret is the same file content and ${H4_ADDRESS} gives the same rewrite ${rewrite_again}"
    else
        record HANDLERS.h4-reuse failed "answer: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-600); secret $(h4_secret_hash) before ${secret_on}; rewrite ${rewrite_again} before ${rewrite}"
    fi
    close_scenario
}
function group_handlers() {
    handlers_h1
    handlers_h2
    handlers_h3
    handlers_h4
}
