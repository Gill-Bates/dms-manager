#!/usr/bin/env python3
#
# tests/web/test_dkim_install_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#
"""DKIM key installation and the signing selector dropdown: the web adapter, the application use cases and the audit."""

from __future__ import annotations

import base64
import html
import json
from http import HTTPStatus
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from app.auth.roles import Role
from app.executor_link import ExecutorError, ExecutorLink
from app.services import dkim_install
from tests.api.support import ApiWorld, build_world
from tests.web.test_views import Browser


class FakeExecutor:
    """Stands in for the privileged executor: it writes what the real operations write, and records the calls."""

    def __init__(self, config: Path, staging: Path) -> None:
        self.config, self.staging, self.calls = config, staging, []
        self.refuse: str | None = None
        self.reloaded = True

    def install(self, _link: ExecutorLink, domain: str, selector: str) -> dict[str, object]:
        self.calls.append(("install", domain, selector))
        if self.refuse:
            raise ExecutorError(self.refuse)
        staged = self.staging / f"{domain}-{selector}.private"
        keys = self.config / "rspamd" / "dkim"
        (keys / f"{domain}-{selector}.private").write_bytes(staged.read_bytes())
        (keys / f"{domain}-{selector}.public.dns.txt").write_text(
            "v=DKIM1; k=rsa; p=" + _public_part(staged) + "\n", encoding="ascii"
        )
        staged.unlink()
        return {"installed": staged.name, "reloaded": self.reloaded}

    def select(self, _link: ExecutorLink, domain: str, selector: str) -> dict[str, object]:
        self.calls.append(("select", domain, selector))
        if self.refuse:
            raise ExecutorError(self.refuse)
        (self.config / "rspamd" / "dkim_selectors.map").write_text(f"{domain} {selector}\n")
        return {"domain": domain, "selector": selector, "reloaded": self.reloaded}


def _public_part(private: Path) -> str:

    key = serialization.load_pem_private_key(private.read_bytes(), None)
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode("ascii")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ApiWorld:
    built = build_world(
        mailboxes={"postmaster@example.org": None}, users={"operator": Role.OPERATOR, "viewer": Role.READ_ONLY}
    )
    built.services.dkim_managed_dir = tmp_path / "managed"
    built.services.dkim_managed_dir.mkdir()
    built.services.dkim_config_dir = tmp_path / "config"
    (built.services.dkim_config_dir / "rspamd" / "dkim").mkdir(parents=True)
    fake = FakeExecutor(built.services.dkim_config_dir, built.services.dkim_managed_dir / "dkim-staging")
    monkeypatch.setattr(dkim_install, "install_dkim_key", fake.install)
    monkeypatch.setattr(dkim_install, "set_dkim_selector", fake.select)
    built.executor = fake
    return built


def _audit(world: ApiWorld, action: str) -> list[str]:
    rows = world.rows("SELECT action, result FROM audit_log ORDER BY id")
    return [row["result"] for row in rows if row["action"] == action]


def _toast(answer: object) -> dict[str, str]:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]


def test_a_staged_key_is_installed_through_the_executor_and_then_shown_as_installed_and_pending(
    world: ApiWorld,
) -> None:
    browser = Browser(world)
    page = browser.post("/ui/domains/dkim-generate", domain="example.org", selector="s2026").text
    assert 'hx-post="/ui/domains/dkim-install"' in page
    answer = browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    assert answer.status_code == HTTPStatus.OK
    assert world.executor.calls == [("install", "example.org", "s2026")]
    assert _audit(world, "dkim.key.install") == ["success"]
    page = html.unescape(answer.text)
    assert "data-dkim-installed" in page
    assert "installed on this server" in page
    assert "Rspamd reloaded" in _toast(answer)["text"]
    assert 'hx-post="/ui/domains/dkim-install"' not in page
    assert "BEGIN" not in page


def test_installing_without_a_staged_key_or_over_an_installed_key_is_rejected_and_calls_no_executor(
    world: ApiWorld,
) -> None:
    browser = Browser(world)
    answer = browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    (world.services.dkim_config_dir / "rspamd" / "dkim" / "example.org-s2026.private").write_bytes(b"x")
    browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    assert world.executor.calls == []
    assert _audit(world, "dkim.key.install") == ["rejected", "rejected"]


def test_an_executor_refusal_is_reported_and_audited_as_failed(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.post("/ui/domains/dkim-generate", domain="example.org", selector="s2026")
    world.executor.refuse = "no space left"
    answer = browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "no space left" in html.unescape(answer.text)
    assert _audit(world, "dkim.key.install") == ["failed"]


@pytest.mark.parametrize("name", ["operator", "viewer"])
def test_only_an_administrator_installs_a_key_or_chooses_a_selector(world: ApiWorld, name: str) -> None:
    browser = Browser(world, name)
    for path in ("/ui/domains/dkim-install", "/ui/domains/dkim-select"):
        answer = browser.post(path, domain="example.org", selector="s2026")
        assert _toast(answer)["title"] == "Not authorized"
    assert world.executor.calls == []
    assert _audit(world, "dkim.key.install") == ["denied"]
    assert _audit(world, "dkim.selector.set") == ["denied"]


def test_the_selector_dropdown_lists_only_selectors_with_a_key_and_writes_the_choice_through_the_executor(
    world: ApiWorld,
) -> None:
    keys = world.services.dkim_config_dir / "rspamd" / "dkim"
    for name in (
        "example.org-mail.private",
        "example.org-s2026.private",
        "other.example-x.private",
        "example.org-bad.pub",
    ):
        (keys / name).write_bytes(b"x")
    browser = Browser(world)
    page = browser.get("/ui/domains/example.org").text
    assert 'hx-post="/ui/domains/dkim-select"' in page
    assert 'value="mail"' in page
    assert 'value="s2026"' in page
    assert 'value="x"' not in page
    assert browser.post("/ui/domains/dkim-select", domain="example.org", selector="s2026").status_code == HTTPStatus.OK
    assert world.executor.calls == [("select", "example.org", "s2026")]
    assert _audit(world, "dkim.selector.set") == ["success"]
    selected = browser.get("/ui/domains/example.org").text
    assert 'value="s2026" selected' in selected


def test_a_selector_without_a_key_on_this_server_is_rejected_before_the_executor(world: ApiWorld) -> None:
    answer = Browser(world).post("/ui/domains/dkim-select", domain="example.org", selector="ghost")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert world.executor.calls == []
    assert _audit(world, "dkim.selector.set") == ["rejected"]


def test_an_unobserved_reload_is_not_reported_as_done(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.post("/ui/domains/dkim-generate", domain="example.org", selector="s2026")
    world.executor.reloaded = False
    installed = browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    assert "Rspamd was not reloaded" in _toast(installed)["text"]
    selected = browser.post("/ui/domains/dkim-select", domain="example.org", selector="s2026")
    assert "Rspamd was not reloaded" in _toast(selected)["text"]


def test_an_installed_key_named_only_by_the_selector_map_is_shown_after_a_reload(world: ApiWorld) -> None:
    browser = Browser(world)
    browser.post("/ui/domains/dkim-generate", domain="example.org", selector="s2026")
    browser.post("/ui/domains/dkim-install", domain="example.org", selector="s2026")
    browser.post("/ui/domains/dkim-select", domain="example.org", selector="s2026")
    page = html.unescape(browser.get("/ui/domains/example.org").text)
    assert "data-dkim-installed" in page
