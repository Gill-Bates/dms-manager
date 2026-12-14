#!/usr/bin/env python3
#
# app/services/dkim_install.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""Application use cases: install a staged DKIM key and choose the signing selector, both as executor operations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.auth.roles import PERMISSION_SETTINGS
from app.db.sqlite.repositories import AuditEvent
from app.executor_link import ExecutorError, ExecutorLink, install_dkim_key, set_dkim_selector
from app.services.dkim_keygen import (
    DkimKeyError,
    mapped_selectors,
    normalize_domain,
    normalize_selector,
    productive_key_exists,
    productive_selectors,
    staged_record,
)
from app.services.ports import Actor, AuditSink, PermissionChecker, PermissionDeniedError

INSTALL_ACTION = "dkim.key.install"
SELECT_ACTION = "dkim.selector.set"
_INVALID_TARGET = "(invalid input)"
_UNAVAILABLE = "DKIM installation is unavailable: the managed directory is not configured."
_NOT_STAGED = "No DKIM key is staged for this domain and selector; generate one first."
_ALREADY = "A DKIM key for this domain and selector is already installed; it was left unchanged."
_NO_KEY = "No DKIM key exists on this server for this selector; install a key for it first."
_REFUSED = "The mail server refused the request: "
_MAX_REASON = 300


@dataclass(frozen=True)
class DkimInstall:
    permissions: PermissionChecker
    audit_log: AuditSink
    managed_dir: Path | None
    config_dir: Path | None
    link: Callable[[], ExecutorLink] = ExecutorLink.from_environment

    def install(self, actor: Actor, domain: str, selector: str) -> bool:
        """Install the staged key; returns whether Rspamd was reloaded. The audit entry never holds key material."""
        target = self._target(domain, selector)
        self._authorize(actor, INSTALL_ACTION, target)
        try:
            domain, selector = self._check_install(domain, selector)
        except ValueError:
            self._audit(actor, INSTALL_ACTION, "rejected", target)
            raise
        return self._call(actor, INSTALL_ACTION, target, install_dkim_key, (domain, selector))

    def select(self, actor: Actor, domain: str, selector: str) -> bool:
        """Write the selector map entry of the domain; returns whether Rspamd was reloaded."""
        target = self._target(domain, selector)
        self._authorize(actor, SELECT_ACTION, target)
        try:
            domain, selector = self._check_select(domain, selector)
        except ValueError:
            self._audit(actor, SELECT_ACTION, "rejected", target)
            raise
        return self._call(actor, SELECT_ACTION, target, set_dkim_selector, (domain, selector))

    def _check_install(self, domain: str, selector: str) -> tuple[str, str]:
        domain, selector = normalize_domain(domain), normalize_selector(selector)
        if self.managed_dir is None:
            raise ValueError(_UNAVAILABLE)
        if productive_key_exists(self.config_dir, domain, selector):
            raise ValueError(_ALREADY)
        if staged_record(self.managed_dir, domain, selector) is None:
            raise ValueError(_NOT_STAGED)
        return domain, selector

    def _check_select(self, domain: str, selector: str) -> tuple[str, str]:
        domain, selector = normalize_domain(domain), normalize_selector(selector)
        if selector not in productive_selectors(self.config_dir, domain):
            raise ValueError(_NO_KEY)
        return domain, selector

    def _call(
        self,
        actor: Actor,
        action: str,
        target: str,
        operation: Callable[[ExecutorLink, str, str], dict[str, Any]],
        pair: tuple[str, str],
    ) -> bool:
        try:
            answer = operation(self.link(), *pair)
        except ExecutorError as error:
            self._audit(actor, action, "failed", target)
            raise ValueError(_REFUSED + str(error)[:_MAX_REASON]) from error
        self._audit(actor, action, "success", target)
        return answer.get("reloaded") is True

    def selectors(self, domain: str) -> tuple[str, ...]:
        """Selectors with a key on this server: the choices of the selector dropdown."""
        return productive_selectors(self.config_dir, domain)

    def selected(self, domain: str) -> str | None:
        """The selector the selector map names for the domain, or None when none or when the map is unreadable."""
        mapped = mapped_selectors(self.config_dir, domain)
        return mapped[-1] if mapped else None

    def install_offered(self, actor: Actor, domain: str, selector: str) -> bool:
        """Whether installing is offered: the actor may manage settings, a key is staged and none is installed."""
        try:
            self.permissions.require(actor, PERMISSION_SETTINGS)
            domain, selector = normalize_domain(domain), normalize_selector(selector)
            staged = self.managed_dir is not None and staged_record(self.managed_dir, domain, selector) is not None
        except PermissionDeniedError, DkimKeyError:
            return False
        return staged and not productive_key_exists(self.config_dir, domain, selector)

    def _authorize(self, actor: Actor, action: str, target: str) -> None:
        try:
            self.permissions.require(actor, PERMISSION_SETTINGS)
        except PermissionDeniedError:
            self._audit(actor, action, "denied", target)
            raise

    def _audit(self, actor: Actor, action: str, result: str, target: str) -> None:
        self.audit_log.record(AuditEvent(actor.name, action, result, target, actor.source_ip))

    @staticmethod
    def _target(domain: str, selector: str) -> str:
        try:
            return f"{normalize_selector(selector)}._domainkey.{normalize_domain(domain)}"
        except DkimKeyError:
            return _INVALID_TARGET
