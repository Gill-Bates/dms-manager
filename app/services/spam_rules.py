#!/usr/bin/env python3
#
# app/services/spam_rules.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Application use cases: anti-spam allow and block lists and manual training, audited without their content."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from typing import Any

from app.adapters.contract import SpamRulesReading
from app.db.sqlite.repositories import AuditEvent
from app.services.dms_views import DmsUnavailableError, DmsViewService, NotSupportedError, View
from app.services.ports import Actor, AuditSink, PermissionDeniedError

SET_ACTION = "spam.rules.set"
TRAIN_ACTION = "spam.train"
LISTS = ("allow", "block")
KINDS = ("sender", "domain", "ip")
MAX_ENTRIES = 1000
SCORE_LIMIT = 50
MAX_MESSAGE_BYTES = 1048576
_SENDER = re.compile(r"[a-z0-9._%+'-]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def normalize_entry(kind: str, value: str) -> str:
    """The canonical lowercase form of one list entry; the executor validates again and stays authoritative."""
    text = value.strip().lower()
    if kind not in KINDS:
        message = f"The kind must be one of: {', '.join(KINDS)}."
        raise ValueError(message)
    if not text or not text.isascii() or _CONTROL.search(text):
        message = f"A {kind} entry must be plain ASCII text."
        raise ValueError(message)
    if kind == "ip":
        try:
            return str(ipaddress.ip_network(text, strict=True))
        except ValueError as error:
            message = f"{text[:64]!r} is not an IP address or a CIDR network without host bits."
            raise ValueError(message) from error
    if not (_SENDER if kind == "sender" else _DOMAIN).fullmatch(text):
        message = f"{text[:64]!r} is not a valid {kind} entry."
        raise ValueError(message)
    return text


def normalize_rules(rules: dict[str, Any]) -> dict[str, Any]:
    """Both lists with canonical entries; a duplicate or more than 1000 entries in total is refused."""
    result: dict[str, Any] = {}
    total = 0
    for name in LISTS:
        seen: set[tuple[str, str]] = set()
        for entry in rules[name]["entries"]:
            pair = (entry["kind"], normalize_entry(entry["kind"], entry["value"]))
            if pair in seen:
                message = f"The {name} list holds {pair[1]!r} twice."
                raise ValueError(message)
            seen.add(pair)
        total += len(seen)
        result[name] = {"score": rules[name]["score"], "entries": [{"kind": k, "value": v} for k, v in sorted(seen)]}
    if total > MAX_ENTRIES:
        message = f"The lists hold {total} entries, at most {MAX_ENTRIES} are allowed."
        raise ValueError(message)
    return result


def rule_rows(reading: SpamRulesReading) -> list[dict[str, Any]]:
    """One row per entry with its list, score and whether Rspamd shows the symbol it is loaded under."""
    loaded = None if reading.loaded_symbols is None else set(reading.loaded_symbols)
    rows = []
    for name in LISTS:
        spam_list = getattr(reading, name)
        for entry in spam_list.entries:
            symbol = f"MANAGER_{name.upper()}_{entry.kind.upper()}"
            rows.append(
                {
                    "list": name,
                    "kind": entry.kind,
                    "value": entry.value,
                    "score": spam_list.score,
                    "symbol": symbol,
                    "loaded": None if loaded is None else symbol in loaded,
                }
            )
    return rows


@dataclass(frozen=True)
class SpamRules:
    views: DmsViewService
    audit_log: AuditSink

    def rules(self, actor: Actor) -> View:
        return self.views.spam_rules(actor)

    def replace(self, actor: Actor, rules: dict[str, Any]) -> View:
        """Replace both lists; the audit target names only the entry counts, never an address or an IP."""
        count = sum(len(rules.get(name, {}).get("entries", [])) for name in ("allow", "block"))
        return self._run(actor, SET_ACTION, f"{count} entries", lambda: self.views.set_spam_rules(actor, rules))

    def train(self, actor: Actor, message: str, verdict: str) -> View:
        """Teach one message; neither the message nor a header of it reaches the audit log."""
        return self._run(actor, TRAIN_ACTION, verdict, lambda: self.views.train(actor, message, verdict))

    def _run(self, actor: Actor, action: str, target: str, call: Any) -> View:
        try:
            view = call()
        except PermissionDeniedError:
            self._audit(actor, action, "denied", target)
            raise
        except NotSupportedError:
            self._audit(actor, action, "unsupported", target)
            raise
        except DmsUnavailableError, ValueError:
            self._audit(actor, action, "failed", target)
            raise
        self._audit(actor, action, "success", target)
        return view

    def _audit(self, actor: Actor, action: str, result: str, target: str) -> None:
        self.audit_log.record(AuditEvent(actor.name, action, result, target, actor.source_ip))
