#!/usr/bin/env python3
#
# tools/integration-gate/single-image/probe/tests/test_probe_tool.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Unit checks of the fingerprint and mail integrity tool (Requirements 6.4, 6.6, 9.6): evidence class unit.

Sample outputs stand in for the container; the gate script feeds the tool with real output.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import socket
import sys
import threading
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "probe.py"
_SPEC = importlib.util.spec_from_file_location("image_probe", _PATH)
if _SPEC is None or _SPEC.loader is None:
    raise ImportError(str(_PATH))
probe = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = probe
_SPEC.loader.exec_module(probe)


REFUSED_CALL = 2


def check(condition: object, message: str = "check failed") -> None:
    if not condition:
        pytest.fail(message)


def check_equal(actual: object, expected: object) -> None:
    if actual != expected:
        pytest.fail(f"expected {expected!r}, got {actual!r}")


def digest(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


SUPERVISOR_A = """\
clamav                           RUNNING   pid 812, uptime 0:00:31
dovecot                          RUNNING   pid 640, uptime 0:01:02
mailserver                       RUNNING   pid 101, uptime 0:01:10
image-init                       EXITED    Dec 09 03:01 PM
dms-executor                     RUNNING   pid 55, uptime 0:09:00
dms-manager                      RUNNING   pid 56, uptime 0:09:00
cron                             STOPPED   Not started
"""
SUPERVISOR_B = """\
cron                             STOPPED   Dec 09 03:20 PM
clamav                           RUNNING   pid 9001, uptime 0:12:31
mailserver                       RUNNING   pid 999, uptime 0:12:40
dovecot                          RUNNING   pid 1500, uptime 0:12:40
"""
QUEUE_JSON = (
    '{"queue_name": "deferred", "queue_id": "4dLsdJ3b9Gz1xyz", "arrival_time": 1796000000, "message_size": 512,'
    ' "sender": "a@example.org", "recipients": [{"address": "b@example.org", "delay_reason": "connect refused"}]}\n'
    '{"queue_name": "active", "queue_id": "4dLsdK1ZpSz1abc", "message_size": 300, "sender": "a@example.org",'
    ' "recipients": [{"address": "c@example.org"}]}\n'
    "postqueue: warning: not json\n"
)
MAIL_LOG = (
    "Dec  9 15:01:02 mail postfix/lmtp[2210]: 4dLsdJ3b9Gz1xyz: to=<u@example.org>, relay=mail[private/dovecot-lmtp], "
    "delay=0.2, status=sent (250 2.0.0 <u@example.org> Saved)\n"
    "Dec  9 15:01:03 mail postfix/smtp[2211]: 4dLsdKaaaaaaaaa: to=<x@remote.example>, status=deferred (connect)\n"
)


def test_supervisor_normalization_drops_image_programs_pids_and_dates() -> None:
    check_equal(probe.normalize("supervisor", SUPERVISOR_A), probe.normalize("supervisor", SUPERVISOR_B))
    lines = probe.normalize("supervisor", SUPERVISOR_A)
    check_equal(lines, ["clamav RUNNING", "cron STOPPED", "dovecot RUNNING", "mailserver RUNNING"])


def test_freshclam_random_minute_and_hour_are_placeholders() -> None:
    first = "/etc/cron.d/clamav-freshclam:17 3 * * * root /usr/bin/freshclam --quiet\n"
    second = "/etc/cron.d/clamav-freshclam:42 21 * * * root /usr/bin/freshclam --quiet\n"
    other_command = "/etc/cron.d/clamav-freshclam:42 21 * * * root /usr/bin/freshclam --daemon\n"

    check_equal(probe.normalize("clamav.cron", first), probe.normalize("clamav.cron", second))
    check(probe.normalize("clamav.cron", first) != probe.normalize("clamav.cron", other_command))
    check("<MIN> <HOUR>" in probe.normalize("clamav.cron", first)[0], "no placeholder")


def test_timestamps_are_removed_but_values_are_kept() -> None:
    text = "last_run = 2026-12-09T15:04:05+01:00\nmyhostname = mail.example.org\n"

    check_equal(probe.normalize("postconf", text), ["last_run = <TIME>", "myhostname = mail.example.org"])


def test_missing_file_is_a_state_of_its_own_not_an_empty_one() -> None:
    check_equal(probe.normalize("clamav.lib_clamav", "", 1), ["<missing>"])
    check_equal(probe.normalize("clamav.amavis_bypass", "0\n", 1), ["0"])
    check_equal(probe.normalize("clamav.lib_clamav", "directory clamav:clamav 755\n"), ["directory clamav:clamav 755"])


def test_group_membership_is_compared_as_a_set() -> None:
    check_equal(
        probe.normalize("clamav.rspamd_groups", "_rspamd clamav\n"),
        probe.normalize("clamav.rspamd_groups", "clamav _rspamd\n"),
    )


def test_fingerprint_diff_names_the_source_and_finds_duplicate_entries() -> None:
    reference = {"postconf": ["a = 1", "b = 2"], "clamav.amavis_bypass": ["1"]}
    image = {"postconf": ["a = 1", "b = 2"], "clamav.amavis_bypass": ["2"], "doveconf": ["x"]}
    duplicated = {"postconf": ["a = 1", "a = 1", "b = 2"]}

    check_equal(probe.diff_fingerprints(reference, reference), {})
    check_equal(
        probe.diff_fingerprints(reference, image),
        {
            "clamav.amavis_bypass": {"only_reference": ["1"], "only_image": ["2"]},
            "doveconf": {"only_reference": [], "only_image": ["x"]},
        },
    )
    check_equal(
        probe.diff_fingerprints({"postconf": ["a = 1", "b = 2"]}, duplicated),
        {"postconf": {"only_reference": [], "only_image": ["a = 1"]}},
    )


def test_outputs_directory_must_be_complete(tmp_path: Path) -> None:
    (tmp_path / "postconf.out").write_text("a = 1\n")
    (tmp_path / "postconf.rc").write_text("0\n")

    check_equal(probe.read_outputs(tmp_path, ["postconf"]), {"postconf": (0, "a = 1\n")})
    with pytest.raises(FileNotFoundError):
        probe.read_outputs(tmp_path, ["postconf", "doveconf"])


# --- queue IDs ---------------------------------------------------------------------------------------------


def test_queue_ids_come_from_the_250_reply_including_a_nested_one() -> None:
    check_equal(probe.parse_queue_ids("2.0.0 Ok: queued as 4dLsdJ3b9Gz1xyz"), ["4dLsdJ3b9Gz1xyz"])
    nested = "2.0.0 from MTA(smtp:[127.0.0.1]:10025): 250 2.0.0 Ok: queued as 4dLsdK1ZpSz1abc"
    check_equal(probe.parse_queue_ids(nested), ["4dLsdK1ZpSz1abc"])
    check_equal(probe.parse_queue_ids("554 5.7.1 rejected"), [])


def test_every_accepted_message_is_delivered_or_still_queued() -> None:
    queued = probe.parse_postqueue(QUEUE_JSON)
    sent = probe.parse_sent_ids(MAIL_LOG)

    verdict = probe.classify_accepted(["4dLsdJ3b9Gz1xyz", "4dLsdK1ZpSz1abc", "4dLsdKaaaaaaaaa"], queued, sent)

    check_equal((verdict.accepted, verdict.delivered, verdict.still_queued), (3, 1, 1))
    # A deferred log line is not a delivery, and an ID that is neither sent nor queued any more is gone.
    check_equal(verdict.lost, ["4dLsdKaaaaaaaaa"])


def test_the_queue_before_the_change_is_kept_under_the_same_ids() -> None:
    before = list(probe.parse_postqueue(QUEUE_JSON))

    intact = probe.classify_accepted(before, probe.parse_postqueue(QUEUE_JSON), set())
    emptied = probe.classify_accepted(before, {}, set())

    check_equal(intact.lost, [])
    check_equal(sorted(emptied.lost), sorted(before))


# --- Mail_Baseline_Data -------------------------------------------------------------------------------------


def sha_lines(files: dict[str, str]) -> str:
    return "".join(f"{digest(content)}  {path}\n" for path, content in files.items())


def snapshot(maildir: dict[str, str], state: dict[str, str] | None = None) -> object:
    return probe.baseline_from_outputs(
        {
            "maildir": (0, sha_lines(maildir)),
            "mail_state": (0, sha_lines(state or {})),
            "dkim": (0, ""),
        }
    )


def _outputs(**overrides: tuple[int, str]) -> dict[str, tuple[int, str]]:
    base = {"maildir": (0, ""), "mail_state": (0, ""), "dkim": (0, "")}
    return {**base, **overrides}


def test_a_failed_baseline_command_is_an_error_not_an_empty_file_set() -> None:
    for name in ("maildir", "mail_state", "dkim"):
        for code in (1, 2):
            with pytest.raises(probe.BaselineError):
                probe.baseline_from_outputs(_outputs(**{name: (code, "")}))


def test_a_failed_sha256sum_with_partial_output_is_an_error() -> None:
    partial = sha_lines({"/var/mail/a/u/new/1": "hello"})
    with pytest.raises(probe.BaselineError):
        probe.baseline_from_outputs(_outputs(maildir=(1, partial)))


def test_absent_optional_key_directories_give_an_empty_baseline() -> None:
    baseline = probe.baseline_from_outputs(_outputs())
    check_equal(dict(baseline.messages), {})
    check_equal(baseline.stable, {})


def test_the_baseline_command_exits_non_zero_when_a_command_failed(tmp_path: Path) -> None:
    for name, code in {"maildir": 1, "mail_state": 0, "dkim": 0}.items():
        (tmp_path / f"{name}.out").write_text("")
        (tmp_path / f"{name}.rc").write_text(f"{code}\n")
    check_equal(probe.main(["baseline", str(tmp_path)]), 1)


def test_a_legitimate_test_delivery_does_not_violate_the_baseline() -> None:
    before = snapshot(
        {"/var/mail/a/u/new/1": "hello", "/var/mail/a/u/cur/2": "old"}, {"/var/mail-state/postsrsd.secret": "s"}
    )
    after = snapshot(
        {"/var/mail/a/u/new/1": "hello", "/var/mail/a/u/cur/2": "old", "/var/mail/a/u/new/3": "probe message"},
        {"/var/mail-state/postsrsd.secret": "s"},
    )

    verdict = probe.compare_baseline(before, after)

    check(verdict.unchanged, "a test delivery was counted as a violation")
    check_equal(verdict.test_deliveries, 1)


def test_dovecot_renaming_a_message_from_new_to_cur_is_not_a_loss() -> None:
    before = snapshot({"/var/mail/a/u/new/1": "hello"})
    after = snapshot({"/var/mail/a/u/cur/1:2,S": "hello"})

    check(probe.compare_baseline(before, after).unchanged, "a rename was taken for a loss")


def test_a_lost_message_a_changed_key_and_a_new_key_are_detected() -> None:
    before = snapshot(
        {"/var/mail/a/u/cur/1": "keep", "/var/mail/a/u/cur/2": "lose"}, {"/var/mail-state/postsrsd.secret": "s"}
    )

    lost = probe.compare_baseline(
        before, snapshot({"/var/mail/a/u/cur/1": "keep"}, {"/var/mail-state/postsrsd.secret": "s"})
    )
    changed = probe.compare_baseline(
        before,
        snapshot(
            {"/var/mail/a/u/cur/1": "keep", "/var/mail/a/u/cur/2": "lose"}, {"/var/mail-state/postsrsd.secret": "t"}
        ),
    )
    extra = probe.compare_baseline(
        before,
        snapshot(
            {"/var/mail/a/u/cur/1": "keep", "/var/mail/a/u/cur/2": "lose"},
            {"/var/mail-state/postsrsd.secret": "s", "/var/mail-state/other.secret": "x"},
        ),
    )

    check_equal((lost.unchanged, lost.lost_messages), (False, 1))
    check_equal((changed.unchanged, changed.changed_stable), (False, ["/var/mail-state/postsrsd.secret"]))
    check_equal((extra.unchanged, extra.unexpected_stable), (False, ["/var/mail-state/other.secret"]))


def test_baseline_survives_a_json_round_trip() -> None:
    before = snapshot({"/var/mail/a/u/cur/1": "keep"}, {"/var/mail-state/postsrsd.secret": "s"})

    check_equal(probe.Baseline.from_json(json.loads(json.dumps(before.to_json()))), before)


# --- send loop, network checks, command line -----------------------------------------------------------------


def test_send_loop_returns_every_accepted_id_and_counts_refusals() -> None:
    started = threading.Event()
    calls: list[str] = []

    def send(subject: str) -> list[str]:
        calls.append(subject)
        started.set()
        if len(calls) == REFUSED_CALL:
            raise ConnectionResetError
        return [f"ID{len(calls)}"]

    loop = probe.SendLoop(send, interval=0)
    loop.start()
    started.wait()
    accepted = loop.stop()

    check(accepted, "nothing was accepted")
    check_equal(len(accepted) + loop.refused, len(calls))


def test_smtp_and_imap_checks_report_a_closed_port_as_down() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    check(not probe.smtp_up("127.0.0.1", port, timeout=2), "closed port reported as up")
    check(not probe.imap_up("127.0.0.1", port, timeout=2), "closed port reported as up")


def test_command_line_lists_commands_and_exits_nonzero_on_a_lost_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check_equal(probe.main(["commands", "fingerprint"]), 0)
    listed = json.loads(capsys.readouterr().out)
    check_equal(listed["postconf"], ["postconf", "-n"])

    accepted, queue, log = tmp_path / "accepted.json", tmp_path / "queue.txt", tmp_path / "mail.log"
    accepted.write_text(json.dumps(["4dLsdJ3b9Gz1xyz", "4dLsdKaaaaaaaaa"]))
    queue.write_text(QUEUE_JSON)
    log.write_text(MAIL_LOG)
    check_equal(probe.main(["queue", str(accepted), str(queue), str(log)]), 1)
    capsys.readouterr()
    accepted.write_text(json.dumps(["4dLsdJ3b9Gz1xyz", "4dLsdK1ZpSz1abc"]))
    check_equal(probe.main(["queue", str(accepted), str(queue), str(log)]), 0)


CONTROLLER_DUMP = (
    'worker "controller" {\n'
    '    password = "$1$a1b2c3$hashvalueone";\n'
    '    enable_password = "$1$d4e5f6$hashvaluetwo";\n'
    "}\n"
)


def test_controller_hashes_that_differ_only_in_salt_and_value_are_equal() -> None:
    other = CONTROLLER_DUMP.replace("a1b2c3$hashvalueone", "zz99yy$another").replace("d4e5f6$hashvaluetwo", "q$r")

    check_equal(probe.normalize("rspamd", CONTROLLER_DUMP), probe.normalize("rspamd", other))
    check("hashvalue" not in "".join(probe.normalize("rspamd", CONTROLLER_DUMP)), "a hash reached the fingerprint")
    check('password = "<hash $1$>";' in probe.normalize("rspamd", CONTROLLER_DUMP), "the scheme is not kept")


@pytest.mark.parametrize(
    "damaged",
    [
        CONTROLLER_DUMP.replace('    enable_password = "$1$d4e5f6$hashvaluetwo";\n', ""),
        CONTROLLER_DUMP.replace("$1$a1b2c3$hashvalueone", ""),
        CONTROLLER_DUMP.replace("$1$a1b2c3$hashvalueone", "secret"),
        CONTROLLER_DUMP.replace("$1$a1b2c3$hashvalueone", "$2$a1b2c3$hashvalueone"),
    ],
    ids=["missing-line", "empty-value", "plaintext", "other-scheme"],
)
def test_a_lost_or_changed_controller_password_still_differs(damaged: str) -> None:
    check(probe.normalize("rspamd", damaged) != probe.normalize("rspamd", CONTROLLER_DUMP), "the change is hidden")
    check("secret" not in "".join(probe.normalize("rspamd", damaged)), "a plaintext value reached the fingerprint")
