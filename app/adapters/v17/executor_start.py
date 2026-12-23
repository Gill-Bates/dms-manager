#!/usr/bin/env python3
#
# app/adapters/v17/executor_start.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Derivation of the v17 start-settings operations: the manager stages, the Privileged_Executor activates.

`managed/start/` belongs to root in the single image, so a write goes to the staging directory and one
`apply-start-settings` call per key, in the order the Apply planned. The written state is read back from the
active file, and the running state of two keys comes from `read-state`.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from app.adapters import registry
from app.adapters.base import FunctionalError, TechnicalError
from app.adapters.binding import bind
from app.adapters.contract import (
    Acknowledged,
    NoParams,
    RestoreStartSettingsParams,
    RunningSettingReading,
    SetSpamRulesParams,
    SpamRulesReading,
    SpamRulesResult,
    StartWriteResult,
    StartWriteState,
    TrainParams,
    WriteStartSettingsParams,
)
from app.adapters.v17.adapter import DmsAdapterV17
from app.adapters.v17.start_operations import APPLY_CHANGE_SET, StartSettingsOperations, _Target, start_variable
from app.adapters.v17.start_set import START_VARIABLE_BY_KEY
from app.config.volume import LockTimeoutError
from app.executor_link import (
    ExecutorError,
    ExecutorLink,
    read_spam_lists,
    set_spam_rules,
    stage_spam_file,
    stage_value,
    train_spam,
)
from app.settings.registry import (
    KEY_HFILTER,
    KEY_HFILTER_SCORE,
    KEY_LOGROTATE_COUNT,
    KEY_LOGROTATE_INTERVAL,
    KEY_LOGWATCH_INTERVAL,
    KEY_LOGWATCH_RECIPIENT,
    KEY_LOGWATCH_SENDER,
    KEY_MAILBOX_SIZE_LIMIT,
    KEY_MARK_SPAM_AS_READ,
    KEY_MESSAGE_SIZE_LIMIT,
    KEY_PFLOGSUMM_RECIPIENT,
    KEY_PFLOGSUMM_SENDER,
    KEY_PFLOGSUMM_TRIGGER,
    KEY_REJECT_UNKNOWN_HOSTNAME,
    KEY_RELAY_DEFAULT_HOST,
    KEY_REPORT_RECIPIENT,
    KEY_REPORT_SENDER,
    KEY_SRS_EXCLUDE_DOMAINS,
)

log = logging.getLogger(__name__)

KEY_CLAMAV = "services.clamav.enabled"
KEY_POSTGREY = "services.postgrey.enabled"
KEY_FAIL2BAN = "services.fail2ban.enabled"
KEY_POP3 = "services.pop3.enabled"
KEY_MANAGESIEVE = "services.managesieve.enabled"
KEY_GREYLISTING = "spam.greylisting.enabled"
KEY_LEARNING = "spam.learning.auto.enabled"
KEY_MOVE_TO_JUNK = "spam.move_to_junk.enabled"
KEY_CHECK_AUTHENTICATED = "spam.check_authenticated.enabled"
KEY_SPOOF_PROTECTION = "security.sender_spoof_protection.enabled"
KEY_TLS_LEVEL = "tls.level"
KEY_DNSBL = "smtp.dnsbl.enabled"
KEY_POSTSCREEN_ACTION = "smtp.postscreen.action"
KEY_SRS_ENABLED = "forwarding.srs.enabled"
KEY_SRS_SENDER_CLASSES = "forwarding.srs.sender_classes"
APPLY_TIMEOUT = 330.0
OBSERVE_TIMEOUT = 20.0
SOURCE = "executor"
COVERS = {
    KEY_CLAMAV: (
        "The ClamAV program, its cron and logrotate files, the Amavis bypass line and the Rspamd integration "
        "as the executor measured them together; not a scan of a message"
    ),
    KEY_POSTGREY: (
        "The Postfix policy fragment, the Postgrey program and its policy port as the executor measured them together; "
        "not a greylisting decision for a message"
    ),
    KEY_FAIL2BAN: (
        "The Fail2ban program, its server socket and the NET_ADMIN capability as the executor measured them; "
        "not a ban of an address"
    ),
    KEY_POP3: "A running Dovecot that accepts connections on the POP3S port; not a login or a retrieval",
    KEY_MANAGESIEVE: "A running Dovecot that accepts connections on the ManageSieve port; not a login or a script",
    KEY_GREYLISTING: (
        "The Rspamd greylisting module as `rspamadm configdump` shows it and a running Rspamd; not a greylisting "
        "decision for a message"
    ),
    KEY_LEARNING: (
        "The Dovecot IMAP Sieve learning scripts and their compiled files with a running Rspamd and Dovecot; "
        "not a learned message"
    ),
    KEY_MOVE_TO_JUNK: (
        "The Dovecot Sieve script that files marked spam into Junk and its compiled file with a running Dovecot; "
        "not the filing of a message"
    ),
    KEY_CHECK_AUTHENTICATED: (
        "Whether the Rspamd settings, as `rspamadm configdump` shows them, still exempt authenticated senders, "
        "with a running Rspamd; not a check of a message"
    ),
    KEY_HFILTER: (
        "The Rspamd host name filter group file `hfilter_group.conf` with a running Rspamd; a configuration reading "
        "of the file, not a running-value read and not a scored message"
    ),
    KEY_HFILTER_SCORE: (
        "The `score` line of the Rspamd `hfilter_group.conf` file with a running Rspamd, while the filter is on; "
        "a reading of the file, not a running-value read and not a scored message"
    ),
    KEY_MARK_SPAM_AS_READ: (
        "The Dovecot Sieve script that marks spam as read and its compiled file with a running Dovecot; "
        "not the flagging of a message"
    ),
    KEY_SPOOF_PROTECTION: (
        "The Postfix parameters `smtpd_sender_login_maps` and `mua_sender_restrictions` as `postconf -h` shows them "
        "with a running Postfix; not the refusal of a message"
    ),
    KEY_TLS_LEVEL: (
        "The Postfix cipher list `tls_high_cipherlist` as `postconf -h` shows it, matched to a level, with a running "
        "Postfix; not a negotiated TLS session"
    ),
    KEY_DNSBL: (
        "Whether `postscreen_dnsbl_sites` is set, as `postconf -h` shows it, with a running Postfix; not a DNSBL lookup"
    ),
    KEY_REJECT_UNKNOWN_HOSTNAME: (
        "Whether `reject_unknown_client_hostname` is part of `dms_smtpd_sender_restrictions` as `postconf -h` shows it "
        "with a running Postfix; not the refusal of a message"
    ),
    KEY_POSTSCREEN_ACTION: (
        "The Postfix parameters `postscreen_greet_action` and `postscreen_bare_newline_action` as `postconf -h` shows "
        "them; not a postscreen decision"
    ),
    KEY_MAILBOX_SIZE_LIMIT: (
        "The Postfix parameters `mailbox_size_limit` and `virtual_mailbox_limit` as `postconf -h` shows them and, "
        "when quotas are enabled, the Dovecot quota size; not a quota applied to an account"
    ),
    KEY_RELAY_DEFAULT_HOST: (
        "The Postfix parameter `relayhost` as `postconf -h` shows it with a running Postfix; not a delivery through it"
    ),
    KEY_SRS_ENABLED: (
        "The four Postfix SRS parameters as `postconf -h` shows them, the postsrsd program and its two lookup ports "
        "as the executor measured them together; not the rewriting of a message"
    ),
    KEY_SRS_EXCLUDE_DOMAINS: (
        "The `SRS_EXCLUDE_DOMAINS` line of /etc/default/postsrsd while SRS is on; not the rewriting of a message"
    ),
    KEY_SRS_SENDER_CLASSES: (
        "The Postfix parameter `sender_canonical_classes` as `postconf -h` shows it while SRS is on; "
        "not the rewriting of a message"
    ),
    KEY_LOGROTATE_INTERVAL: (
        "The interval word of the logrotate files of Postfix, Rspamd and Fail2Ban as the executor read them while cron "
        "runs; not a completed rotation"
    ),
    KEY_LOGROTATE_COUNT: (
        "The `rotate` count of the logrotate files of Postfix, Rspamd and Fail2Ban as the executor read them while "
        "cron runs; not a completed rotation"
    ),
    KEY_PFLOGSUMM_TRIGGER: (
        "The pflogsumm cron file and the `postrotate` block of the Postfix logrotate file as the executor read them; "
        "not a sent report"
    ),
    KEY_PFLOGSUMM_RECIPIENT: (
        "The recipients named by the pflogsumm cron file or postrotate line while a trigger is set; not a sent report"
    ),
    KEY_PFLOGSUMM_SENDER: (
        "The sender named by the pflogsumm cron file or postrotate line while a trigger is set; not a sent report"
    ),
    KEY_LOGWATCH_INTERVAL: ("The logwatch cron files as the executor read them; not a sent report"),
    KEY_LOGWATCH_RECIPIENT: (
        "The `--mailto` list of the logwatch cron file while an interval is set; not a sent report"
    ),
    KEY_LOGWATCH_SENDER: (
        "The single `MailFrom` line of logwatch.conf, which DMS writes whatever the interval; not a sent report"
    ),
    KEY_REPORT_RECIPIENT: (
        "The address that every active report without an own recipient names, when they agree; not a sent report"
    ),
    KEY_REPORT_SENDER: (
        "The sender that every active report without an own sender names, when they agree; not a sent report"
    ),
    KEY_MESSAGE_SIZE_LIMIT: (
        "The largest single message the SMTP service accepts, as announced in its greeting; not a quota"
    ),
}
SWITCH_KEYS = (KEY_CLAMAV, KEY_POSTGREY, KEY_FAIL2BAN)
# Dovecot protocol keys: one area, one field per key; null is unknown.
DOVECOT_FIELDS = {KEY_POP3: "pop3", KEY_MANAGESIEVE: "managesieve"}
# Rspamd and Sieve keys: one area, one field per key; the field is true, false or null (unknown or not applicable).
RSPAMD_FIELDS = {
    KEY_GREYLISTING: "greylisting",
    KEY_LEARNING: "learning",
    KEY_MOVE_TO_JUNK: "move_to_junk",
    KEY_CHECK_AUTHENTICATED: "check_authenticated",
    KEY_HFILTER: "hfilter",
    KEY_HFILTER_SCORE: "hfilter_score",
    KEY_MARK_SPAM_AS_READ: "mark_as_read",
}
# Postfix and Dovecot keys: one area, one field per key; null is unknown.
POSTFIX_FIELDS = {
    KEY_SPOOF_PROTECTION: "spoof_protection",
    KEY_TLS_LEVEL: "tls_level",
    KEY_DNSBL: "dnsbl",
    KEY_POSTSCREEN_ACTION: "postscreen_action",
    KEY_REJECT_UNKNOWN_HOSTNAME: "reject_unknown_hostname",
    KEY_MAILBOX_SIZE_LIMIT: "mailbox_size_limit",
    KEY_RELAY_DEFAULT_HOST: "relay_default_host",
}
# SRS keys: one area, one field per key; null is unknown or not applicable (the list and the classes need SRS on).
SRS_FIELDS = {
    KEY_SRS_ENABLED: "enabled",
    KEY_SRS_EXCLUDE_DOMAINS: "exclude_domains",
    KEY_SRS_SENDER_CLASSES: "sender_classes",
}
# Report keys: one area, one field per key; null is unknown, also while cron is not running.
REPORTS_FIELDS = {
    KEY_LOGROTATE_INTERVAL: "logrotate_interval",
    KEY_LOGROTATE_COUNT: "logrotate_count",
    KEY_PFLOGSUMM_TRIGGER: "pflogsumm_trigger",
    KEY_PFLOGSUMM_RECIPIENT: "pflogsumm_recipient",
    KEY_PFLOGSUMM_SENDER: "pflogsumm_sender",
    KEY_LOGWATCH_INTERVAL: "logwatch_interval",
    KEY_LOGWATCH_RECIPIENT: "logwatch_recipient",
    KEY_LOGWATCH_SENDER: "logwatch_sender",
    KEY_REPORT_RECIPIENT: "report_recipient",
    KEY_REPORT_SENDER: "report_sender",
}
OBSERVED_KEYS = (
    *SWITCH_KEYS,
    *DOVECOT_FIELDS,
    *RSPAMD_FIELDS,
    *POSTFIX_FIELDS,
    *SRS_FIELDS,
    *REPORTS_FIELDS,
    KEY_MESSAGE_SIZE_LIMIT,
)
_AREA = {
    KEY_CLAMAV: "clamav",
    KEY_POSTGREY: "services",
    KEY_FAIL2BAN: "fail2ban",
    KEY_MESSAGE_SIZE_LIMIT: "message_size",
    **dict.fromkeys(RSPAMD_FIELDS, "rspamd"),
    **dict.fromkeys(POSTFIX_FIELDS, "postfix"),
    **dict.fromkeys(SRS_FIELDS, "srs"),
    **dict.fromkeys(DOVECOT_FIELDS, "dovecot"),
    **dict.fromkeys(REPORTS_FIELDS, "reports"),
}


class ExecutorStartSettingsOperations(StartSettingsOperations):
    """Staging and executor instead of the volume for the write; the original code does the planning and the checks."""

    def __init__(self, *args: Any, link: ExecutorLink | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._link = link or ExecutorLink.from_environment()
        # Text of each file before this change set wrote it, for `restore`; the executor has no journal.
        self._before: dict[int, dict[str, str | None]] = {}

    # --- write path ------------------------------------------------------------------------------------------

    def _targets(self, params: WriteStartSettingsParams) -> list[_Target]:
        targets = super()._targets(params)
        for index, target in enumerate(targets):
            # An empty file is the DMS default of these variables, so the executor gets the empty text as the reset.
            if target.text is None and START_VARIABLE_BY_KEY[target.key].empty_resets:
                targets[index] = replace(target, text="")
            elif target.text is None:
                message = (
                    f"{target.key} cannot be reset in the shared container: the executor has no removal; set a value"
                )
                raise FunctionalError("invalid_value", message)
        return targets

    def _apply(self, target: _Target) -> bool:
        change_set = APPLY_CHANGE_SET.get()
        if change_set is not None:
            self._before.setdefault(change_set, {})[target.key] = target.before
        self._activate(START_VARIABLE_BY_KEY[target.key].name, target.text or "")
        return True

    def _compensate(self, touched: list[_Target]) -> None:
        """Stage the text each touched file had before and let the executor activate it, in reverse order."""
        for target in reversed(touched):
            variable = START_VARIABLE_BY_KEY[target.key]
            text = target.before if target.before is not None else variable.dms_default
            try:
                self._activate(variable.name, text)
            except ExecutorError, OSError:
                log.warning("restoring the start value %s failed", target.key, exc_info=True)

    def restore(self, params: RestoreStartSettingsParams) -> StartWriteResult:
        """Put the files of an Apply's earlier write back; a file never removed here gets the DMS default.

        The `_before` journal lives in process memory only, so after a manager restart every key counts as unclear.
        """
        change_set = APPLY_CHANGE_SET.get()
        if change_set is None:
            raise TechnicalError("unexpected_response", "no change set is in scope; nothing was restored")
        journal = self._before.get(change_set, {})
        rolled_back: list[str] = []
        unclear: list[str] = []
        try:
            with self._volume.lock():
                for key in reversed(params.keys):
                    variable = start_variable(key)
                    if key not in journal:
                        unclear.append(key)
                        continue
                    before = journal[key]
                    try:
                        self._activate(variable.name, before if before is not None else variable.dms_default)
                    except ExecutorError, OSError:
                        log.warning("restoring the start value %s failed", key, exc_info=True)
                        unclear.append(key)
                    else:
                        rolled_back.append(key)
        except LockTimeoutError as error:
            raise TechnicalError("timeout", str(error)) from error
        state = StartWriteState.UNCLEAR if unclear else StartWriteState.ROLLED_BACK
        result = StartWriteResult(state=state, rolled_back=rolled_back, unclear=unclear)
        if unclear:
            message = f"{len(unclear)} of {len(params.keys)} start values could not be restored"
            raise FunctionalError("external_change", message, data=result)
        return result

    def _activate(self, name: str, text: str) -> None:
        stage_value(self._link, name, text)
        self._link.call("apply-start-settings", {"variables": [name]}, timeout=APPLY_TIMEOUT)

    # --- running state ---------------------------------------------------------------------------------------

    def running(self, keys: list[str]) -> list[RunningSettingReading]:
        others = {reading.key: reading for reading in super().running([k for k in keys if k not in OBSERVED_KEYS])}
        observed = [key for key in keys if key not in others]
        # One executor request per area; every key of the area reads its value from that single answer.
        by_area: dict[str, list[str]] = {}
        for key in observed:
            by_area.setdefault(_AREA[key], []).append(key)
        readings: dict[str, RunningSettingReading] = {}
        for area, area_keys in by_area.items():
            started_at = datetime.now(UTC)
            state = self._read_area(area)
            for key in area_keys:
                readings[key] = self._reading(key, state, started_at)
        return [others[key] if key in others else readings[key] for key in keys]

    def _read_area(self, area: str) -> dict[str, Any] | None:
        """One observation of the executor; an executor that cannot answer gives None, never a guess."""
        try:
            return self._link.call("read-state", {"area": area}, timeout=OBSERVE_TIMEOUT)
        except ExecutorError:
            log.warning("the executor could not observe the area %s", area, exc_info=True)
            return None

    def _reading(self, key: str, state: dict[str, Any] | None, started_at: datetime) -> RunningSettingReading:
        if state is None:
            return RunningSettingReading(
                key=key,
                state="unknown",
                started_at=started_at,
                observed_at=datetime.now(UTC),
                source=SOURCE,
                covers=COVERS[key],
            )
        if key in RSPAMD_FIELDS:
            value = state.get(RSPAMD_FIELDS[key])
        elif key in POSTFIX_FIELDS:
            value = state.get(POSTFIX_FIELDS[key])
        elif key in SRS_FIELDS:
            value = state.get(SRS_FIELDS[key])
        elif key in DOVECOT_FIELDS:
            value = state.get(DOVECOT_FIELDS[key])
        elif key in REPORTS_FIELDS:
            value = state.get(REPORTS_FIELDS[key])
        else:
            value = state.get("enabled") if key in SWITCH_KEYS else state.get("value")
        known = value is not None and (key != KEY_MESSAGE_SIZE_LIMIT or state.get("state") == "known")
        if value == "" and key in (KEY_RELAY_DEFAULT_HOST, KEY_PFLOGSUMM_TRIGGER):
            # The registry shows no relay and no trigger as no value, which a known reading cannot carry.
            known = False
        return RunningSettingReading(
            key=key,
            state="known" if known else "unknown",
            value=value if known else None,
            started_at=started_at,
            observed_at=datetime.now(UTC),
            source=SOURCE,
            covers=COVERS[key],
        )


class ExecutorAdapterV17(DmsAdapterV17):
    """The v17 adapter with the executor's start-settings and anti-spam operations; the rest is the original."""

    def _handlers(self) -> dict[str, Any]:
        return {
            **super()._handlers(),
            "read-spam-rules": bind(NoParams, self._read_spam_rules),
            "set-spam-rules": bind(SetSpamRulesParams, self._set_spam_rules),
            "train-spam": bind(TrainParams, self._train_spam),
        }

    # The staged request files have fixed names, so one request at a time must stage, call and clean up.
    _spam_request_lock = threading.Lock()

    def _spam_link(self) -> ExecutorLink:
        return self._link if self._link is not None else ExecutorLink.from_environment()

    def _executor_call(self, call: Any) -> Any:
        try:
            return call(self._spam_link())
        except ExecutorError as error:
            raise TechnicalError("interface_unreachable", str(error)[:300]) from error

    def _read_spam_rules(self, _params: NoParams) -> SpamRulesReading:
        state = self._executor_call(read_spam_lists)
        rules = state.get("rules")
        if not isinstance(rules, dict):
            rules = {name: {"score": score, "entries": []} for name, score in (("allow", -10), ("block", 10))}
        symbols = state.get("symbols")
        return SpamRulesReading(
            allow=rules["allow"] | {"entries": [{"kind": k, "value": v} for k, v in rules["allow"]["entries"]]},
            block=rules["block"] | {"entries": [{"kind": k, "value": v} for k, v in rules["block"]["entries"]]},
            expected_symbols=state.get("expected_symbols", []),
            loaded_symbols=symbols if isinstance(symbols, list) else None,
        )

    def _set_spam_rules(self, params: SetSpamRulesParams) -> SpamRulesResult:
        document = {name: getattr(params, name).model_dump(mode="json") for name in ("allow", "block")}
        with self._spam_request_lock:
            stage_spam_file(self._spam_link(), "rules.json", json.dumps(document).encode())
            answer = self._executor_call(set_spam_rules)
        expected, shown = answer.get("expected_symbols", []), answer.get("symbols")
        observed = isinstance(shown, list) and set(expected) == set(shown)
        reason = None if observed else "Rspamd's configuration does not show the symbols yet; the effect is unknown."
        entries = sum(answer.get("entries", {}).values())
        return SpamRulesResult(
            applied=observed, reloaded=answer.get("reloaded") is True, entries=entries, reason=reason
        )

    def _train_spam(self, params: TrainParams) -> Acknowledged:
        with self._spam_request_lock:
            stage_spam_file(self._spam_link(), "message.eml", params.message.encode())
            self._executor_call(lambda link: train_spam(link, params.verdict))
        return Acknowledged(applied=True)

    def __init__(self, volume: Any, *, link: ExecutorLink | None = None, **kwargs: Any) -> None:
        self._link = link
        super().__init__(volume, **kwargs)
        sources = kwargs.get("sources")
        self._start = ExecutorStartSettingsOperations(
            volume, running=None if sources is None else sources.running, link=link
        )


def register_executor_adapter() -> None:
    """Make the v17 adapter write through staging and the executor; called once, before the services are built."""
    released = registry.REAL_ADAPTERS["17.0.0"]
    registry.REAL_ADAPTERS["17.0.0"] = replace(
        released,
        create=lambda volume, version, probe, **sources: ExecutorAdapterV17(
            volume, version=version, probe=probe, **sources
        ),
    )
