#!/usr/bin/env bash
#
# tools/integration-gate/single-image/h1-measure.sh
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

# H1 measurement of HD5 and HD10 on the pinned DMS image (base of the unified image) with the H1 wrappers mounted.
R=/opt/dms-manager; W=/tmp/h1-task/m; OUT=$R/.agents/tasks/single-image/hd5-hd10-measurements.md; C=h1-measure
IMG=$(jq -r '.image+"@"+.digest' $R/app/adapters/dms_release.json); SHA=$(git -C $R rev-parse --short HEAD)
rm -rf $W; mkdir -p $W/{config,state,mail,logs,managed/start}; printf 0 >$W/managed/start/ENABLE_POSTGREY
printf 'user@h1.test|{SHA512-CRYPT}%s\n' "$(openssl passwd -6 h1-measure-pw)" >$W/config/postfix-accounts.cf
note() { printf '%s\n' "$*" >>$OUT; }
cmd() { note '```'; note "\$ $*"; "$@" 2>&1 | tail -n 25 >>$OUT; note '```'; }
dx() { timeout 120 docker exec -u 0 $C "$@"; }
# H1_MEASURE_PARTS selects HD5, HD10 or both (default); the H1 run used HD10 only.
PARTS=${H1_MEASURE_PARTS:-HD5,HD10}
docker rm -f $C >/dev/null 2>&1
docker run -d --name $C --hostname mail.h1.test -e ENABLE_POSTGREY__FILE=/tmp/docker-mailserver/managed/start/ENABLE_POSTGREY \
  -v $W/config:/tmp/docker-mailserver -v $W/managed:/tmp/docker-mailserver/managed -v $W/state:/var/mail-state -v $W/mail:/var/mail -v $W/logs:/var/log/mail \
  -v $R/docker/image/wrappers:/opt/dms-image/wrappers:ro -v $R/docker/image/patches/error.sh:/usr/local/bin/helpers/error.sh:ro "$IMG" >/dev/null
for _ in $(seq 1 150); do dx bash -c '(exec 3<>/dev/tcp/127.0.0.1/25) 2>/dev/null' && dx supervisorctl status mailserver | grep -q RUNNING && break; sleep 2; done
sleep 15
[[ -f $OUT ]] || printf '# HD5 and HD10 measurements (task 49.6)\nEach block: state, exact command, result. A later slice may reuse a result only when image and inputs are unchanged.\n' >$OUT
note ""; note "## H1 run $(date -u +%Y-%m-%dT%H:%MZ)"
note "State: git base SHA $SHA plus the uncommitted working copy of this run (parts: $PARTS); DMS image $IMG (unpatched base of the unified image); mounted read-only: docker/image/wrappers and the patched docker/image/patches/error.sh; Docker default capabilities; container name $C. Measured on the base image, not yet on the built unified image; the gate run on the unified image is listed in h1-evidence.md."
if [[ ",$PARTS," == *,HD5,* ]]; then
note "### HD5 cron pickup (design open question D5)"
cmd timeout 120 docker exec $C bash -c 'dpkg -l cron anacron 2>&1 | tail -n 2; grep -n run-parts /etc/crontab; supervisorctl status cron'
dx bash -c 'printf "* * * * * root date +%s > /tmp/hd5-ran\n" >/etc/cron.d/hd5-probe; chmod 644 /etc/cron.d/hd5-probe; rm -f /tmp/hd5-ran'
T0=$(date +%s); HD5=none; for _ in $(seq 1 130); do dx test -f /tmp/hd5-ran && { HD5=$(( $(date +%s) - T0 )); break; }; sleep 1; done
note "Probe: a new file /etc/cron.d/hd5-probe written while cron was running (no cron restart): first run after ${HD5} s (none = not run within 130 s)."
dx rm -f /etc/cron.d/hd5-probe
fi
note "### HD10 reload behaviour and postgrey start/stop"
dx bash -c 'cat > /tmp/h1-session.py <<PY
import smtplib, time, os
c = smtplib.SMTP("127.0.0.1", 25, timeout=60); c.ehlo("h1.test")
while not os.path.exists("/tmp/h1-go"): time.sleep(0.5)
print("noop", c.noop())
print("sendmail", c.sendmail("h1@h1.test", ["user@h1.test"], "Subject: h1 session\n\nbody\n"))
c.quit()
PY
rm -f /tmp/h1-go; nohup python3 /tmp/h1-session.py >/tmp/h1-session.log 2>&1 &'
state() { dx bash -c 'echo "master pid $(cat /var/spool/postfix/pid/master.pid 2>/dev/null | tr -d " ")"; echo "fragments $(postconf -h smtpd_recipient_restrictions | grep -o "check_policy_service inet:127.0.0.1:10023" | wc -l)"; supervisorctl status postgrey; (exec 3<>/dev/tcp/127.0.0.1/10023) 2>/dev/null && echo "port 10023 open" || echo "port 10023 closed"; echo "queue $(postqueue -j | wc -l)"'; }
note "State before (an SMTP session opened before the switch stays open):"; note '```'; state >>$OUT 2>&1; note '```'
printf 1 >$W/managed/start/ENABLE_POSTGREY
note "postgrey-on, first run (exit code and wall time):"; note '```'
S=$(date +%s.%N); dx /opt/dms-image/wrappers/postgrey-on >>$OUT 2>&1; echo "exit $? in $(echo "$(date +%s.%N) - $S" | bc) s" >>$OUT; note '```'
note "State after postgrey-on:"; note '```'; state >>$OUT 2>&1; note '```'
note "Policy request from 203.0.113.77 (outside mynetworks):"; note '```'
dx python3 -c "
import socket
s = socket.create_connection(('127.0.0.1', 10023), timeout=10)
s.sendall(b'request=smtpd_access_policy\nprotocol_state=RCPT\nprotocol_name=SMTP\nclient_address=203.0.113.77\nclient_name=unknown\nhelo_name=probe.example\nsender=h1@probe.example\nrecipient=user@h1.test\n\n')
print(s.recv(4096).decode().strip().replace(chr(10), ' | '))" >>$OUT 2>&1; note '```'
note "postgrey-on, second run (idempotency):"; note '```'; dx /opt/dms-image/wrappers/postgrey-on >/dev/null 2>&1; echo "exit $?" >>$OUT; state >>$OUT 2>&1; note '```'
note "Bare postfix reload (exit code, wall time):"; note '```'
S=$(date +%s.%N); dx postfix reload >>$OUT 2>&1; echo "exit $? in $(echo "$(date +%s.%N) - $S" | bc) s" >>$OUT; note '```'
printf 0 >$W/managed/start/ENABLE_POSTGREY
note "postgrey-off:"; note '```'
S=$(date +%s.%N); dx /opt/dms-image/wrappers/postgrey-off >>$OUT 2>&1; echo "exit $? in $(echo "$(date +%s.%N) - $S" | bc) s" >>$OUT; state >>$OUT 2>&1; note '```'
dx touch /tmp/h1-go; sleep 8
note "The SMTP session opened before the switch, NOOP and a mail after postgrey-on, reload and postgrey-off (log of the session):"; cmd timeout 120 docker exec $C cat /tmp/h1-session.log
note "Postfix log lines of the run (policy, reload, warnings):"; cmd timeout 120 docker exec $C bash -c 'grep -E "postfix/master.*(reload|warning)|policy|postgrey" /var/log/mail/mail.log | tail -n 12'
docker rm -f $C >/dev/null 2>&1
echo "done"
