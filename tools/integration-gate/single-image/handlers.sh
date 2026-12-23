#!/usr/bin/env bash
#
# tools/integration-gate/single-image/handlers.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# Group HANDLERS: per handler slice one checkpoint against the real DMS. Sourced by run.sh, never run.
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
    handlers_rspamd_controller
    handlers_antispam
    handlers_h2_hfilter
    handlers_h2_mark_as_read
    close_scenario
}
# The Rspamd host name filter (RSPAMD_HFILTER, score) and MARK_SPAM_AS_READ through the executor path.
HFILTER_CONF=/etc/rspamd/local.d/hfilter_group.conf
function h2f_state() { executor_call "${S_CONTAINER}" read-state '{"area":"rspamd"}' | jq -c '.result | [.hfilter, .hfilter_score]'; }
function h2f_file() {
    root_exec "${S_CONTAINER}" bash -c "f=${HFILTER_CONF}; if [[ -f \$f ]]; then sed -n 's/^[[:space:]]*score[[:space:]]*=[[:space:]]*\\([0-9]*\\);.*/\\1/p' \$f | head -n 1; else echo absent; fi"
}
function h2f_file_hash() { root_exec "${S_CONTAINER}" bash -c "sha256sum ${HFILTER_CONF} 2>&1"; }
# Informational only: what the running Rspamd reports for the group; the observation itself rests on the file.
function h2f_dump() { timeout 120 docker exec "${S_CONTAINER}" rspamadm configdump 2>&1 | grep -i -m 3 -A2 'HFILTER_HOSTNAME_UNKNOWN' | tr '\n' ' ' | tr -s ' ' | cut -c1-200; }
function h2f_step() {
    local want_state="$1" want_file="$2" label="$3" got_state got_file
    got_state=$(h2f_state)
    got_file=$(h2f_file)
    trace+="${label}: observed ${got_state}, file ${got_file}; "
    [[ "${got_state}" == "${want_state}" && "${got_file}" == "${want_file}" ]] || failures+=("${label}: observed ${got_state} file ${got_file}, wanted ${want_state} file ${want_file}")
}
function handlers_h2_hfilter() {
    local answer failures=() trace="" hash_a hash_b rc mail dump
    h2f_step '[true,6]' 6 "DMS defaults"
    answer=$(h3_apply RSPAMD_HFILTER=0)
    h4_answer_ok "${answer}" || failures+=("HFILTER=0 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    h2f_step '[false,null]' absent "RSPAMD_HFILTER=0"
    h2_rspamd_running || failures+=("rspamd not RUNNING with the filter off")
    answer=$(h3_apply RSPAMD_HFILTER=1 RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE=12)
    h4_answer_ok "${answer}" || failures+=("HFILTER=1 score 12 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    h2f_step '[true,12]' 12 "RSPAMD_HFILTER=1 score 12"
    dump=$(h2f_dump)
    answer=$(h3_apply RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE=0)
    h4_answer_ok "${answer}" || failures+=("score 0 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    h2f_step '[true,0]' 0 "score 0"
    answer=$(h3_apply RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE=20)
    h4_answer_ok "${answer}" || failures+=("score 20 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    h2f_step '[true,20]' 20 "score 20"
    answer=$(h3_apply RSPAMD_HFILTER_HOSTNAME_UNKNOWN_SCORE=6)
    h4_answer_ok "${answer}" || failures+=("score 6 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    h2f_step '[true,6]' 6 "reset to score 6"
    hash_a=$(h2f_file_hash)
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-apply >"${WORK_DIR}/h2f-again-1.log" 2>&1
    rc=$?
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-apply >"${WORK_DIR}/h2f-again-2.log" 2>&1
    rc="${rc}/$?"
    hash_b=$(h2f_file_hash)
    [[ "${rc}" == 0/0 && -n "${hash_a}" && "${hash_a}" == "${hash_b}" ]] || failures+=("rspamd-apply twice more: exit ${rc}, file hash '${hash_a:0:16}' then '${hash_b:0:16}'")
    h2f_step '[true,6]' 6 "after rspamd-apply twice"
    h2_rspamd_running || failures+=("rspamd not RUNNING at the end")
    mail=$(h1_mail_accepted)
    [[ "${mail}" == accepted ]] || failures+=("mail after the applies: ${mail}")
    if [[ ${#failures[@]} -eq 0 ]]; then
        record HANDLERS.h2-hfilter passed "RSPAMD_HFILTER and the score through the executor: ${trace}rspamd-apply twice more exit ${rc} with an unchanged file; rspamd RUNNING; mail ${mail}; running Rspamd report (informational): ${dump:-nothing found}"
    else
        record HANDLERS.h2-hfilter failed "$(IFS=';'; echo "${failures[*]}"); ${trace}"
    fi
}
MARK_FOLDERS_SCRIPT='
import imaplib, ssl, sys
address, token = sys.argv[1:3]
password = sys.stdin.readline().rstrip("\n")
context = ssl.create_default_context()
context.check_hostname = False
context.verify_mode = ssl.CERT_NONE
found = []
with imaplib.IMAP4_SSL("127.0.0.1", 993, ssl_context=context, timeout=30) as imap:
    imap.login(address, password)
    for folder in ("INBOX", "Junk"):
        if imap.select(folder, readonly=True)[0] != "OK":
            continue
        for number in imap.search(None, "SUBJECT", token)[1][0].split():
            flags = imap.fetch(number, "(FLAGS)")[1][0].decode()
            found.append(folder + ":" + ("Seen" if "\\Seen" in flags else "unseen"))
print(",".join(found) or "none")'
# Delivery through the LMTP socket Postfix uses runs the Sieve after scripts; Rspamd rejects a GTUBE message at SMTP, so the X-Spam header it would add is set by hand.
LMTP_SCRIPT='
import smtplib, sys
rcpt, token = sys.argv[1:3]
gtube = "XJS*C4JDBQADN1.NSBN3*2IDNEN*GTUBE-STANDARD-ANTI-UBE-TEST-EMAIL*C.34X"
body = "From: gate-spam@spam-probe.test\nTo: " + rcpt + "\nSubject: " + token + "\nX-Spam: Yes\nMessage-ID: <" + token + "@spam-probe.test>\n\n" + gtube + "\n"
with smtplib.LMTP("/var/run/dovecot/lmtp", timeout=60) as lmtp:
    lmtp.sendmail("gate-spam@spam-probe.test", [rcpt], body)
print("delivered")'
function mark_deliver() {
    timeout 120 docker exec -u 0 "${S_CONTAINER}" python3 -c "${LMTP_SCRIPT}" "postmaster@${LIFECYCLE_DOMAIN}" "$1" 2>&1 | tail -n 1
}
function mark_folders() {
    printf '%s\n' "${S_PM_PW}" | timeout 120 docker exec -i "${S_CONTAINER}" python3 -c "${MARK_FOLDERS_SCRIPT}" "postmaster@${LIFECYCLE_DOMAIN}" "$1" 2>&1 | tail -n 1
}
function mark_state() { executor_call "${S_CONTAINER}" read-state '{"area":"rspamd"}' | jq -c '.result | [.mark_as_read, .move_to_junk]'; }
function handlers_h2_mark_as_read() {
    local answer failures=() trace="" token_on="markon${RANDOM}${RANDOM}" token_off="markoff${RANDOM}${RANDOM}" state delivered seen_on seen_off
    answer=$(h3_apply MARK_SPAM_AS_READ=1 MOVE_SPAM_TO_JUNK=1)
    h4_answer_ok "${answer}" || failures+=("MARK_SPAM_AS_READ=1 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    state=$(mark_state)
    trace+="on: observed ${state}; "
    [[ "${state}" == "[true,true]" ]] || failures+=("observed ${state} with the key on, wanted [true,true]")
    h2_rspamd_running || failures+=("rspamd not RUNNING with the key on")
    delivered=$(mark_deliver "${token_on}")
    seen_on=$(mark_folders "${token_on}")
    trace+="spam message delivered (${delivered}) with the key on: ${seen_on}; "
    # FINDING when this differs: the Seen flag of the 60 script did not survive the fileinto of the 70 script (unverified Pigeonhole behaviour).
    [[ "${seen_on}" == "Junk:Seen" ]] || failures+=("FINDING: with MARK_SPAM_AS_READ=1 and MOVE_SPAM_TO_JUNK=1 the delivered spam message is ${seen_on}, wanted Junk:Seen")
    answer=$(h3_apply MARK_SPAM_AS_READ=0)
    h4_answer_ok "${answer}" || failures+=("MARK_SPAM_AS_READ=0 answer: $(jq -c . <<<"${answer}" 2>/dev/null | cut -c1-300)")
    state=$(mark_state)
    trace+="off: observed ${state}; "
    [[ "${state}" == "[false,true]" ]] || failures+=("observed ${state} with the key off, wanted [false,true]")
    delivered=$(mark_deliver "${token_off}")
    seen_off=$(mark_folders "${token_off}")
    trace+="spam message delivered (${delivered}) with the key off: ${seen_off}; "
    [[ "${seen_off}" == "Junk:unseen" ]] || failures+=("with MARK_SPAM_AS_READ=0 the delivered spam message is ${seen_off}, wanted Junk:unseen")
    if [[ ${#failures[@]} -eq 0 ]]; then
        record HANDLERS.h2-mark-as-read passed "MARK_SPAM_AS_READ through the executor with Move-to-Junk on: ${trace}the Seen flag survives the fileinto; read over IMAP"
    else
        record HANDLERS.h2-mark-as-read failed "$(IFS=';'; echo "${failures[*]}"); ${trace}"
    fi
}
# Anti-spam lists and manual training (task 42): the manager stages, the executor writes the maps and reloads Rspamd.
SPAM_STAGING=/var/lib/dms-manager/executor-staging/spam
SPAM_PROBE_SENDER=gate-probe@spam-probe.test
SPAM_LISTS_DIR=/tmp/docker-mailserver/managed/rspamd
SPAM_LOCAL_CONF=/etc/rspamd/local.d/multimap.conf
function spam_stage() { as_manager "${S_CONTAINER}" bash -c 'umask 077; printf %s "$1" >"$2/$3"' _ "$2" "${SPAM_STAGING}" "$1"; }
function spam_set_rules() {
    spam_stage rules.json "{\"allow\":{\"score\":-10,\"entries\":$1},\"block\":{\"score\":10,\"entries\":$2}}" || return 1
    executor_call "${S_CONTAINER}" set-spam-rules '{}'
}
function spam_state() { executor_call "${S_CONTAINER}" read-state '{"area":"spam_lists"}'; }
function spam_symbols_match() {
    local expected="$1"
    [[ $(spam_state | jq -c '.result | [.symbols, .expected_symbols] | map(. // ["unobserved"] | sort) | if .[0] == .[1] then .[0] else ["differs"] end') == "${expected}" ]]
}
function spam_probe_symbols() {
    printf 'From: %s\nTo: postmaster@%s\nSubject: spam list probe\nMessage-ID: <probe@spam-probe.test>\n\nprobe body\n' "${SPAM_PROBE_SENDER}" "${LIFECYCLE_DOMAIN}" \
        | timeout 120 docker exec -i "${S_CONTAINER}" rspamc -h 127.0.0.1:11333 --from "${SPAM_PROBE_SENDER}" symbols 2>&1
}
function spam_files_hash() {
    root_exec "${S_CONTAINER}" bash -c "sha256sum ${SPAM_LISTS_DIR}/manager-lists.json ${SPAM_LISTS_DIR}/manager-multimap.conf ${SPAM_LISTS_DIR}/maps/* ${SPAM_LOCAL_CONF} 2>&1"
}
function spam_message() {
    local word="$1" line n=0
    printf 'From: gate-%s@spam-probe.test\nTo: postmaster@%s\nSubject: %s sample %s\nMessage-ID: <%s-%s@spam-probe.test>\nContent-Type: text/plain; charset=utf-8\n\n' "${word}" "${LIFECYCLE_DOMAIN}" "${word}" "${RANDOM}" "${word}" "${RANDOM}"
    while ((n++ < 8)); do
        line="${word} offer ${RANDOM} winner claim prize ${word} invoice ${RANDOM} limited order account ${word} verify ${RANDOM} payment"
        printf '%s\n' "${line}"
    done
}
function spam_train() {
    spam_stage message.eml "$(spam_message "$1")" || return 1
    executor_call "${S_CONTAINER}" train-spam "{\"verdict\":\"$1\"}"
}
# The learn count of one Bayes statfile; rspamd refreshes it only after about 20-40 s, so callers poll.
function spam_learned() {
    local symbol="BAYES_${1^^}"
    timeout 60 docker exec "${S_CONTAINER}" rspamc -h 127.0.0.1:11334 -j stat 2>/dev/null \
        | jq -r --arg symbol "${symbol}" '.statfiles[] | select(.symbol == $symbol) | .revision' 2>/dev/null
}
function spam_learned_is() { [[ "$(spam_learned "$1")" == "$2" ]]; }
function handlers_antispam() {
    local set_answer removed hash_a hash_b after_a symbols_on symbols_off files rc_a rc_b failures=() spam_answer ham_answer spam_before ham_before
    set_answer=$(spam_set_rules "[{\"kind\":\"sender\",\"value\":\"${SPAM_PROBE_SENDER}\"}]" '[]')
    poll_n 30 spam_symbols_match '["MANAGER_ALLOW_SENDER"]' || failures+=("the multimap symbol did not appear in the configuration dump")
    jq -e '.ok == true and .result.reloaded == true' <<<"${set_answer}" >/dev/null 2>&1 || failures+=("set-spam-rules answer: $(jq -c . <<<"${set_answer}" 2>/dev/null | cut -c1-300)")
    files=$(root_exec "${S_CONTAINER}" bash -c "test -s ${SPAM_LOCAL_CONF} && test -s ${SPAM_LISTS_DIR}/maps/manager-allow-sender.map && echo present")
    [[ "${files}" == present ]] || failures+=("map file or ${SPAM_LOCAL_CONF} missing")
    symbols_on=$(spam_probe_symbols)
    grep -q 'MANAGER_ALLOW_SENDER' <<<"${symbols_on}" || failures+=("the listed sender did not match: $(tr '\n' ' ' <<<"${symbols_on}" | cut -c1-300)")
    hash_a=$(spam_files_hash)
    root_exec "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-lists-apply >"${WORK_DIR}/antispam-apply-1.log" 2>&1; rc_a=$?
    root_exec "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-lists-apply >"${WORK_DIR}/antispam-apply-2.log" 2>&1; rc_b=$?
    hash_b=$(spam_files_hash)
    removed=$(spam_set_rules '[]' '[]')
    poll_n 30 spam_symbols_match '[]' || failures+=("the symbol stayed in the configuration dump after the entry was removed")
    symbols_off=$(spam_probe_symbols)
    ! grep -q 'MANAGER_ALLOW_SENDER' <<<"${symbols_off}" || failures+=("the removed sender still matched")
    jq -e '.ok == true' <<<"${removed}" >/dev/null 2>&1 || failures+=("removal answer: $(jq -c . <<<"${removed}" 2>/dev/null | cut -c1-300)")
    if [[ ${#failures[@]} -eq 0 ]]; then
        record HANDLERS.antispam-lists passed "allow entry written through the executor, Rspamd reloaded, MANAGER_ALLOW_SENDER shown by configdump and matched by rspamc symbols; entry removed, symbol gone from dump and match"
    else
        record HANDLERS.antispam-lists failed "$(IFS=';'; echo "${failures[*]}")"
    fi
    after_a=$(spam_set_rules "[{\"kind\":\"sender\",\"value\":\"${SPAM_PROBE_SENDER}\"}]" '[]')
    poll_n 30 spam_symbols_match '["MANAGER_ALLOW_SENDER"]'
    hash_a=$(spam_files_hash)
    root_exec "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-lists-apply >"${WORK_DIR}/antispam-apply-3.log" 2>&1; rc_a=$?
    root_exec "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-lists-apply >"${WORK_DIR}/antispam-apply-4.log" 2>&1; rc_b=$?
    hash_b=$(spam_files_hash)
    if [[ "${rc_a}/${rc_b}" == 0/0 && -n "${hash_a}" && "${hash_a}" == "${hash_b}" ]] && jq -e '.ok == true' <<<"${after_a}" >/dev/null 2>&1; then
        record HANDLERS.antispam-idempotent passed "rspamd-lists-apply twice more on the applied lists, exit ${rc_a}/${rc_b}, source, maps, fragment and local.d file hashes unchanged"
    else
        record HANDLERS.antispam-idempotent failed "exit ${rc_a}/${rc_b}; hashes equal: $([[ "${hash_a}" == "${hash_b}" ]] && echo yes || echo no); $(tail -n 3 "${WORK_DIR}/antispam-apply-4.log" | tr '\n' ' ')"
    fi
    spam_set_rules '[]' '[]' >/dev/null
    spam_before=$(spam_learned spam)
    ham_before=$(spam_learned ham)
    spam_answer=$(spam_train spam)
    ham_answer=$(spam_train ham)
    if [[ "${spam_before}" =~ ^[0-9]+$ && "${ham_before}" =~ ^[0-9]+$ ]] \
        && jq -e '.ok == true and .result.before != null and .result.after != null' <<<"${spam_answer}" >/dev/null 2>&1 \
        && jq -e '.ok == true and .result.before != null and .result.after != null' <<<"${ham_answer}" >/dev/null 2>&1 \
        && poll_n 60 spam_learned_is spam "$((spam_before + 1))" && poll_n 60 spam_learned_is ham "$((ham_before + 1))"; then
        record HANDLERS.antispam-training passed "train-spam through the executor: controller counters rose by one, spam ${spam_before} to $((spam_before + 1)), ham ${ham_before} to $((ham_before + 1))"
    else
        record HANDLERS.antispam-training failed "counters before spam=${spam_before:-unreadable} ham=${ham_before:-unreadable}, last read spam=$(spam_learned spam) ham=$(spam_learned ham); spam: $(jq -c . <<<"${spam_answer}" 2>/dev/null | cut -c1-300); ham: $(jq -c . <<<"${ham_answer}" 2>/dev/null | cut -c1-300)"
    fi
}
# The Rspamd controller credential (Amendment 4), checked on the running service. Requests come from the container address, not
# 127.0.0.1, because the controller trusts loopback without a password; the rspamadm hash check needs a tty for the passphrase.
RSPAMD_SECRET=/srv/manager-secrets/rspamd-controller-password
RSPAMD_COMMANDS=/tmp/docker-mailserver/managed/rspamd-custom-commands.conf
function rspamd_files_hash() { root_exec "${S_CONTAINER}" sha256sum "${RSPAMD_SECRET}" "${RSPAMD_COMMANDS}" 2>&1; }
function rspamd_http_code() {
    local address="$1" password="$2" path="$3"; shift 3
    # The header file comes from stdin (`-H @-`), so the credential never appears in a process list.
    printf '%s' "${password:+Password: ${password}}" | root_exec -i "${S_CONTAINER}" curl -s -m 8 -o /dev/null -w '%{http_code}' ${password:+-H @-} "$@" "http://${address}:11334${path}"
}
function rspamd_is_rejection() { [[ "$1" =~ ^4[0-9]{2}$ ]]; }
# rspamadm_pw_exit <hash> <passphrase>: exit code of `rspamadm pw -c`; the passphrase reaches the pty only through descriptor 3.
function rspamd_pw_exit() {
    python3 - "${S_CONTAINER}" "$1" 3<<<"$2" <<'PY'
import os, pty, subprocess, sys
container, stored = sys.argv[1:3]
passphrase = os.fdopen(3).read().rstrip("\n")
master, slave = pty.openpty()
process = subprocess.Popen(["docker", "exec", "-it", container, "rspamadm", "pw", "-c", "-p", stored],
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
print(process.wait(timeout=60))
PY
}
function handlers_rspamd_controller() {
    local password hash address before after positive negative failures=() name expected got
    password=$(root_exec "${S_CONTAINER}" cat "${RSPAMD_SECRET}" 2>/dev/null)
    hash=$(root_exec "${S_CONTAINER}" cat "${RSPAMD_COMMANDS}" 2>/dev/null | sed -n "s/^set-option-for-controller password ['\"]*\(\$1\$[^'\" ]*\).*/\1/p" | head -n 1)
    address=$(timeout 60 docker exec "${S_CONTAINER}" hostname -i 2>/dev/null | awk '{print $1}')
    if [[ -z "${password}" || "${hash}" != '$1$'* || -z "${address}" ]]; then
        record HANDLERS.rspamd-controller failed "credential, hash or container address missing (secret ${#password} chars, hash '${hash:0:4}', address '${address}')"
        return
    fi
    before=$(rspamd_files_hash)
    positive=$(rspamd_pw_exit "${hash}" "${password}")
    negative=$(rspamd_pw_exit "${hash}" "${password}x")
    [[ "${positive}" == 0 && "${negative}" == 1 ]] || failures+=("rspamadm pw -c exits ${positive}/${negative}, expected 0/1")
    while read -r name expected password_used path extra; do
        got=$(rspamd_http_code "${address}" "${password_used/#none/}" "${path}" ${extra})
        [[ "${got}" == "${expected}" || ( "${expected}" == 4xx && "${got}" =~ ^4[0-9]{2}$ ) ]] || failures+=("${name}: ${got}, expected ${expected}")
    done <<<"stat-authenticated 200 ${password} /stat
stat-wrong-password 401 wrong /stat
stat-anonymous 401 none /stat
saveactions-refused 4xx ${password} /saveactions
learnspam-refused 4xx ${password} /learnspam"
    got=$(rspamd_http_code "${address}" "${password}" /checkv2 -H 'File: /etc/passwd' --data x)
    [[ "${got}" == 400 ]] || failures+=("file-input: ${got}, expected 400")
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/rspamd-apply >"${WORK_DIR}/rspamd-controller-apply.log" 2>&1
    after=$(rspamd_files_hash)
    [[ -n "${before}" && "${before}" == "${after}" ]] || failures+=("credential or commands file changed by a repeated rspamd-apply")
    if [[ ${#failures[@]} -eq 0 ]]; then
        record HANDLERS.rspamd-controller passed "hash check 0/1 by the real rspamadm; /stat 200 with the credential, 401 wrong and anonymous; privileged actions refused; file input 400; credential files unchanged after rspamd-apply"
    else
        record HANDLERS.rspamd-controller failed "$(IFS=';'; echo "${failures[*]}")"
    fi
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
function h3_postconf() { timeout 120 docker exec "${S_CONTAINER}" postconf -h "$@"; }
# DNSBL is enabled when postscreen_dnsbl_sites is set and the action is not ignore (the executor's derivation)
function h3_dnsbl_observed() {
    local sites action
    sites=$(h3_postconf postscreen_dnsbl_sites) && action=$(h3_postconf postscreen_dnsbl_action) || return 1
    if [[ -n "${sites//[[:space:]]/}" && "${action}" != ignore ]]; then echo "enabled action=${action}"; else echo "disabled action=${action}"; fi
}
function h3_spoof_observed() {
    local mua maps
    mua=$(h3_postconf mua_sender_restrictions) && maps=$(h3_postconf smtpd_sender_login_maps) || return 1
    if [[ "${mua}" == reject_authenticated_sender_login_mismatch,* && "${maps}" == *texthash:/etc/postfix/virtual* ]]; then echo on; elif [[ "${mua}" == '$dms_smtpd_sender_restrictions' && -z "${maps}" ]]; then echo off; else echo "mixed mua=${mua} maps=${maps}"; fi
}
function h3_mailbox_observed() { echo "$(h3_postconf mailbox_size_limit)/$(h3_postconf virtual_mailbox_limit)"; }
# One key per check line: set, observe the running service within the poll limit, reset, observe again, postfix and dovecot still RUNNING
function h3_effect_check() {
    local id="$1" label="$2" observer="$3" want_on="$4" want_off="$5" on_pair="$6" off_pair="$7" on off seen_on seen_off running
    on=$(h3_apply "${on_pair}")
    poll "${observer}_is" "${want_on}" >/dev/null 2>&1
    seen_on=$("${observer}")
    running=$(h3_postfix_running)
    off=$(h3_apply "${off_pair}")
    poll "${observer}_is" "${want_off}" >/dev/null 2>&1
    seen_off=$("${observer}")
    if jq -e '.ok == true' <<<"${on}" >/dev/null 2>&1 && jq -e '.ok == true' <<<"${off}" >/dev/null 2>&1 \
        && [[ "${seen_on}" == "${want_on}" && "${seen_off}" == "${want_off}" && "${running}" == 2 && "$(h3_postfix_running)" == 2 ]]; then
        record "HANDLERS.${id}" passed "${label}: ${on_pair} observed as ${seen_on}; reset with ${off_pair} observed as ${seen_off}; postfix and dovecot RUNNING"
    else
        record "HANDLERS.${id}" failed "${label}: on ${on_pair} observed ${seen_on} (wanted ${want_on}); off ${off_pair} observed ${seen_off} (wanted ${want_off}); running ${running}; on: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-300); off: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-300)"
    fi
}
function h3_dnsbl_observed_is() { [[ "$(h3_dnsbl_observed)" == "$1" ]]; }
function h3_spoof_observed_is() { [[ "$(h3_spoof_observed)" == "$1" ]]; }
function h3_mailbox_observed_is() { [[ "$(h3_mailbox_observed)" == "$1" ]]; }
function handlers_h3_effects() {
    h3_effect_check h3-dnsbl "smtp.dnsbl.enabled" h3_dnsbl_observed "enabled action=enforce" "disabled action=ignore" ENABLE_DNSBL=1 ENABLE_DNSBL=0
    h3_effect_check h3-spoof "security.sender_spoof_protection.enabled" h3_spoof_observed on off SPOOF_PROTECTION=1 SPOOF_PROTECTION=0
    h3_effect_check h3-mailbox-limit "mail.mailbox_size_limit" h3_mailbox_observed "51200000/51200000" "0/0" POSTFIX_MAILBOX_SIZE_LIMIT=51200000 POSTFIX_MAILBOX_SIZE_LIMIT=0
}
# POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME: the token in dms_smtpd_sender_restrictions, set and removed without touching the rest.
function h3_restrictions() { h3_postconf dms_smtpd_sender_restrictions; }
function h3_reject_count() { h3_restrictions | tr ',' '\n' | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -cx reject_unknown_client_hostname || true; }
function h3_reject_state() { executor_call "${S_CONTAINER}" read-state '{"area":"postfix"}' | jq -c '.result.reject_unknown_hostname'; }
function handlers_h3_reject() {
    local base on off with_token again_1 again_2 state_on state_off count_on count_again count_off running_on running_off rc mail
    base=$(h3_restrictions)
    on=$(h3_apply POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME=1)
    with_token=$(h3_restrictions)
    state_on=$(h3_reject_state)
    count_on=$(h3_reject_count)
    running_on=$(h3_postfix_running)
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/postfix-apply >"${WORK_DIR}/h3-reject-again-1.log" 2>&1
    rc=$?
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/postfix-apply >"${WORK_DIR}/h3-reject-again-2.log" 2>&1
    rc="${rc}/$?"
    count_again=$(h3_reject_count)
    again_1=$(h3_restrictions)
    off=$(h3_apply POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME=0)
    again_2=$(h3_restrictions)
    state_off=$(h3_reject_state)
    count_off=$(h3_reject_count)
    running_off=$(h3_postfix_running)
    mail=$(h1_mail_accepted)
    if h4_answer_ok "${on}" && h4_answer_ok "${off}" \
        && [[ -n "${base}" && "${base}" != *reject_unknown_client_hostname* && "${state_on}" == true && "${count_on}" == 1 && "${with_token}" == "${base}, reject_unknown_client_hostname" ]] \
        && [[ "${rc}" == 0/0 && "${count_again}" == 1 && "${again_1}" == "${with_token}" ]] \
        && [[ "${state_off}" == false && "${count_off}" == 0 && "${again_2}" == "${base}" && "${running_on}" == 2 && "${running_off}" == 2 && "${mail}" == accepted ]]; then
        record HANDLERS.h3-reject-unknown-hostname passed "POSTFIX_REJECT_UNKNOWN_CLIENT_HOSTNAME through the executor: observed ${state_on} with the token once (${count_on}); postfix-apply twice more exit ${rc}, still once (${count_again}); reset observed ${state_off}, dms_smtpd_sender_restrictions identical to the start (${base}); postfix and dovecot RUNNING; mail ${mail}"
    else
        record HANDLERS.h3-reject-unknown-hostname failed "start '${base}'; on: $(jq -c . <<<"${on}" 2>/dev/null | cut -c1-300), observed ${state_on}, value '${with_token}', count ${count_on}; again exit ${rc}, count ${count_again}; off: $(jq -c . <<<"${off}" 2>/dev/null | cut -c1-300), observed ${state_off}, value '${again_2}', count ${count_off}; running ${running_on}/${running_off}; mail ${mail}"
    fi
}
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
    handlers_h3_effects
    handlers_h3_reject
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
# H5: the ten report and log rotation keys through the executor; the files that cron and logrotate read are the evidence.
# No cron run is awaited: DMS ships no anacron, so /etc/crontab calls run-parts, which reads the directories at every run.
H5_PF_CRON=/etc/cron.daily/postfix-summary
H5_LW_DAILY=/etc/cron.daily/logwatch
H5_LW_WEEKLY=/etc/cron.weekly/logwatch
function h5_state() {
    executor_call "${S_CONTAINER}" read-state '{"area":"reports"}' | jq -c '.result | del(.started_at, .observed_at)'
}
function h5_exists() {
    local rc=0
    timeout 60 docker exec "${S_CONTAINER}" test -e "$1" || rc=$?
    case ${rc} in
        0) echo present ;;
        1) echo absent ;;
        *) echo "error-${rc}" ;;
    esac
}
function h5_pf_line() { timeout 60 docker exec "${S_CONTAINER}" grep -E '^/usr/local/bin/report-pflogsumm-yesterday ' "${H5_PF_CRON}" 2>&1; }
function h5_lw_line() { timeout 60 docker exec "${S_CONTAINER}" grep -E '^/usr/sbin/logwatch .*--mailto ' "${H5_LW_DAILY}" 2>&1; }
function h5_blocks() {
    timeout 60 docker exec "${S_CONTAINER}" bash -c 'grep -c -E "^[[:space:]]*postrotate[[:space:]]*\$" /etc/logrotate.d/maillog; true'
}
function h5_conf_counts() {
    timeout 60 docker exec "${S_CONTAINER}" bash -c 'f=/etc/logwatch/conf/logwatch.conf; echo "mailfrom=$(grep -c -E "^[[:space:]]*MailFrom[[:space:]]*=" "$f") mailer=$(grep -c -E "^[[:space:]]*Mailer[[:space:]]*=" "$f")"'
}
function h5_conf_hashes() {
    timeout 60 docker exec "${S_CONTAINER}" bash -c 'sha256sum /etc/logwatch/conf/logwatch.conf /etc/logwatch/conf/logfiles/clam-update.conf | cut -c1-16 | tr "\n" " "'
}
# The logrotate files that exist (Rspamd and Fail2Ban only when enabled) with a short hash each.
function h5_hashes() {
    timeout 60 docker exec "${S_CONTAINER}" bash -c 'for n in maillog rspamd fail2ban; do f=/etc/logrotate.d/$n; [[ -f $f ]] && echo "$n $(sha256sum <"$f" | cut -c1-16)"; done; true' | tr '\n' ' '
}
# All ten keys back to the DMS defaults; the optional ones are emptied, which resets them.
function h5_reset() {
    h3_apply LOGROTATE_INTERVAL=weekly LOGROTATE_COUNT=4 PFLOGSUMM_TRIGGER= PFLOGSUMM_RECIPIENT= PFLOGSUMM_SENDER= \
        LOGWATCH_INTERVAL=none LOGWATCH_RECIPIENT= LOGWATCH_SENDER= REPORT_RECIPIENT= REPORT_SENDER=
}
function h5_diag() {
    echo "state: $(h5_state | cut -c1-600); pflogsumm cron $(h5_exists "${H5_PF_CRON}"), logwatch cron daily $(h5_exists "${H5_LW_DAILY}") weekly $(h5_exists "${H5_LW_WEEKLY}"); postrotate blocks $(h5_blocks); logwatch.conf $(h5_conf_counts); logrotate files ${*:-$(h5_hashes)}; mail log: $(timeout 60 docker exec "${S_CONTAINER}" tail -n 15 /var/log/mail/mail.log 2>&1 | cut -c1-200 | tr '\n' '|')"
}
function h5_short() { jq -c . <<<"$1" 2>/dev/null | cut -c1-500; }
function handlers_h5() {
    local base conf_base on gone rot1 rot2 state state_none state_rot cron line blocks_cron blocks1 blocks2 blocks3 rc=0
    local interval want got counts seen answer trace lw_ok
    local list_pf=a@example.org,b@example.org list_lw=c@example.org,d@example.org lw_to
    local -a parts fb_parts
    open_scenario h5 && run_wizard && scenario_dms_up || { record HANDLERS.h5-pflogsumm failed "stack, wizard or DMS start failed (${WIZARD_OUT:-})"; close_scenario; return; }
    base=$(h5_hashes)
    conf_base=$(h5_conf_hashes)

    on=$(h3_apply PFLOGSUMM_TRIGGER=daily_cron PFLOGSUMM_RECIPIENT=report@example.org)
    state=$(h5_state)
    cron=$(h5_exists "${H5_PF_CRON}")
    line=$(h5_pf_line)
    read -r -a parts <<<"${line}"
    blocks_cron=$(h5_blocks)
    gone=$(h3_apply PFLOGSUMM_TRIGGER=)
    state_none=$(h5_state)
    rot1=$(h3_apply PFLOGSUMM_TRIGGER=logrotate)
    state_rot=$(h5_state)
    blocks1=$(h5_blocks)
    rot2=$(h3_apply PFLOGSUMM_TRIGGER=logrotate)
    blocks2=$(h5_blocks)
    timeout 300 docker exec -u 0 "${S_CONTAINER}" /opt/dms-image/wrappers/reports-apply >"${WORK_DIR}/h5-again.log" 2>&1 || rc=$?
    blocks3=$(h5_blocks)
    if h4_answer_ok "${on}" && h4_answer_ok "${gone}" && h4_answer_ok "${rot1}" && h4_answer_ok "${rot2}" \
        && [[ "${cron}" == present && "${#parts[@]}" == 4 && "${parts[2]}" == report@example.org && "${blocks_cron}" == 0 ]] \
        && jq -e '.pflogsumm_trigger == "daily_cron" and .pflogsumm_recipient == ["report@example.org"]' <<<"${state}" >/dev/null \
        && [[ "$(h5_exists "${H5_PF_CRON}")" == absent ]] && jq -e '.pflogsumm_trigger == ""' <<<"${state_none}" >/dev/null \
        && jq -e '.pflogsumm_trigger == "logrotate" and .pflogsumm_recipient == ["report@example.org"]' <<<"${state_rot}" >/dev/null \
        && [[ "${blocks1}" == 1 && "${blocks2}" == 1 && "${rc}" == 0 && "${blocks3}" == 1 ]]; then
        record HANDLERS.h5-pflogsumm passed "daily_cron with report@example.org: ${H5_PF_CRON} present, ${#parts[@]} arguments, recipient ${parts[2]}; empty trigger: file gone (${state_none}); logrotate: postrotate blocks ${blocks1}, after a second apply ${blocks2}, after reports-apply directly (exit ${rc}) ${blocks3}"
    else
        record HANDLERS.h5-pflogsumm failed "daily_cron answer: $(h5_short "${on}"); cron ${cron}, line '${line}', blocks ${blocks_cron}, state ${state}; none answer: $(h5_short "${gone}"), state ${state_none}; logrotate answers: $(h5_short "${rot1}") / $(h5_short "${rot2}"); blocks ${blocks1}/${blocks2}/${blocks3}, direct exit ${rc}: $(tail -n 3 "${WORK_DIR}/h5-again.log" | tr '\n' ' '); $(h5_diag)"
    fi

    lw_ok=1
    trace=
    answer=
    for interval in daily weekly none; do
        case ${interval} in
            daily) want="present absent" ;;
            weekly) want="absent present" ;;
            *) want="absent absent" ;;
        esac
        answer=$(h3_apply LOGWATCH_INTERVAL="${interval}")
        got="$(h5_exists "${H5_LW_DAILY}") $(h5_exists "${H5_LW_WEEKLY}")"
        counts=$(h5_conf_counts)
        seen=$(h5_state | jq -r '.logwatch_interval')
        trace+="${interval}: cron files daily/weekly ${got}, logwatch.conf ${counts}, observed ${seen}; "
        if ! h4_answer_ok "${answer}" || [[ "${got}" != "${want}" || "${counts}" != "mailfrom=1 mailer=1" || "${seen}" != "${interval}" ]]; then
            lw_ok=0
            break
        fi
    done
    if [[ ${lw_ok} -eq 1 ]]; then
        record HANDLERS.h5-logwatch passed "LOGWATCH_INTERVAL daily, weekly, none through the executor, one apply each: ${trace}with none the file still holds exactly one MailFrom and one Mailer line"
    else
        record HANDLERS.h5-logwatch failed "${trace}last answer: $(h5_short "${answer}"); with LOGWATCH_INTERVAL=none the logwatch.conf lines are ${counts}; $(h5_diag)"
    fi

    on=$(h3_apply PFLOGSUMM_TRIGGER=daily_cron PFLOGSUMM_RECIPIENT="${list_pf}" PFLOGSUMM_SENDER=pf@example.org LOGWATCH_INTERVAL=daily LOGWATCH_RECIPIENT="${list_lw}" LOGWATCH_SENDER=lw@example.org)
    state=$(h5_state)
    line=$(h5_pf_line)
    read -r -a parts <<<"${line}"
    lw_to=$(h5_lw_line)
    lw_to=${lw_to##*--mailto }
    gone=$(h3_apply PFLOGSUMM_RECIPIENT= PFLOGSUMM_SENDER= LOGWATCH_RECIPIENT= LOGWATCH_SENDER= REPORT_RECIPIENT=fallback@example.org REPORT_SENDER=reports@example.org)
    state_none=$(h5_state)
    rot1=$(h5_pf_line)
    read -r -a fb_parts <<<"${rot1}"
    cron=$(h5_lw_line)
    cron=${cron##*--mailto }
    if h4_answer_ok "${on}" && h4_answer_ok "${gone}" \
        && [[ "${#parts[@]}" == 4 && "${parts[2]}" == "${list_pf}" && "${parts[3]}" == pf@example.org && "${lw_to}" == "${list_lw}" ]] \
        && jq -e '.pflogsumm_recipient == ["a@example.org","b@example.org"] and .pflogsumm_sender == "pf@example.org" and .logwatch_recipient == ["c@example.org","d@example.org"] and .logwatch_sender == "lw@example.org"' <<<"${state}" >/dev/null \
        && [[ "${#fb_parts[@]}" == 4 && "${fb_parts[2]}" == fallback@example.org && "${fb_parts[3]}" == reports@example.org && "${cron}" == fallback@example.org ]] \
        && jq -e '.report_recipient == "fallback@example.org" and .report_sender == "reports@example.org"' <<<"${state_none}" >/dev/null; then
        record HANDLERS.h5-addresses passed "a comma separated list arrives as one argument (SS-15A): ${H5_PF_CRON} has ${#parts[@]} words, recipients ${parts[2]}, sender ${parts[3]}; logwatch --mailto ${lw_to}; own addresses emptied, REPORT_RECIPIENT and REPORT_SENDER take over: ${fb_parts[2]} ${fb_parts[3]}, logwatch ${cron}, observed ${state_none}"
    else
        record HANDLERS.h5-addresses failed "list answer: $(h5_short "${on}"); pflogsumm line '${line}' (${#parts[@]} words); logwatch mailto '${lw_to}'; state ${state}; fallback answer: $(h5_short "${gone}"); pflogsumm line '${rot1}'; logwatch mailto '${cron}'; state ${state_none}; $(h5_diag)"
    fi

    h5_reset >/dev/null
    local daily7 monthly3 reset hashes_daily hashes_monthly hashes_reset
    daily7=$(h3_apply LOGROTATE_INTERVAL=daily LOGROTATE_COUNT=7)
    state=$(h5_state)
    hashes_daily=$(h5_hashes)
    monthly3=$(h3_apply LOGROTATE_INTERVAL=monthly LOGROTATE_COUNT=3)
    state_none=$(h5_state)
    hashes_monthly=$(h5_hashes)
    reset=$(h5_reset)
    state_rot=$(h5_state)
    hashes_reset=$(h5_hashes)
    if h4_answer_ok "${daily7}" && h4_answer_ok "${monthly3}" && h4_answer_ok "${reset}" \
        && jq -e '.logrotate_interval == "daily" and .logrotate_count == 7' <<<"${state}" >/dev/null \
        && jq -e '.logrotate_interval == "monthly" and .logrotate_count == 3' <<<"${state_none}" >/dev/null \
        && jq -e '.logrotate_interval == "weekly" and .logrotate_count == 4' <<<"${state_rot}" >/dev/null \
        && [[ -n "${base}" && "${hashes_daily}" != "${base}" && "${hashes_monthly}" != "${hashes_daily}" && "${hashes_reset}" == "${base}" ]]; then
        record HANDLERS.h5-logrotate passed "daily 7 and monthly 3 observed in every present logrotate file, then weekly 4: the files are byte-identical to the first start (${base}); logwatch.conf and clam-update.conf hashes at the end ${conf_base} at first start, now $(h5_conf_hashes) (information only)"
    else
        record HANDLERS.h5-logrotate failed "daily 7 answer: $(h5_short "${daily7}"), state ${state}, files ${hashes_daily}; monthly 3 answer: $(h5_short "${monthly3}"), state ${state_none}, files ${hashes_monthly}; reset answer: $(h5_short "${reset}"), state ${state_rot}; first start files ${base}; $(h5_diag "${hashes_reset}")"
    fi
    close_scenario
}
function group_handlers() {
    handlers_h1
    handlers_h2
    handlers_h3
    handlers_h4
    handlers_h5
}
