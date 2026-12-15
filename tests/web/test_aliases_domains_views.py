#!/usr/bin/env python3
#
# tests/web/test_aliases_domains_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Alias keys and encodings, antispam form parsing and the domain list limits of the web views."""

from __future__ import annotations

import base64
import html
import json
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.adapters import version_declaration
from app.auth.roles import Role
from app.db.sqlite.repositories import ChangeSetRepository
from app.middleware.csrf import CSRF_COOKIE, CSRF_HEADER
from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsExpectations, DnsReport
from app.services.dms_views import DmsUnavailableError, NotSupportedError
from app.services.dns_status import DnsStatusCache
from app.services.mail_objects import InventoryUnavailableError
from app.services.read_state import REASON_REFRESH_EXHAUSTED
from app.services.readiness import ReadinessFacts, connection
from app.services.staging import StagingError
from app.web.text import ERROR_TEXT, version_lock_text
from app.web.views import domains
from tests.api.support import FORM, LOGIN, ORIGIN, ApiWorld, build_world
from tests.web.test_views import CREDENTIAL, NOT_CONNECTED_CASES, Browser, _without_connection


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": None})


def _keys(world: ApiWorld) -> list[str]:
    return [row["logical_key"] for row in world.rows("SELECT logical_key FROM change_items ORDER BY id")]


@pytest.mark.parametrize(
    ("kind", "source", "key"),
    [
        ("address", "info@example.org", "alias.info@example.org.targets"),
        ("catch_all", "@example.org", "alias.@example.org.targets"),
        ("regex", "/^a.*@example\\.org$/", "regex-alias./^a.*@example\\.org$/.targets"),
    ],
)
def test_alias_set_and_remove_use_the_registry_key_of_their_kind(
    world: ApiWorld, kind: str, source: str, key: str
) -> None:
    world.adapter.state.aliases[(kind, source)] = ["bert@example.org"]
    world.services.drift.refresh_snapshot()
    browser = Browser(world)
    staged = browser.post("/ui/aliases/set", source=source, kind=kind, targets="anna@example.org")
    assert staged.status_code == HTTPStatus.OK
    assert _keys(world) == [key]
    removed = browser.post("/ui/aliases/remove", source=source, kind=kind)
    assert removed.status_code == HTTPStatus.OK
    assert _keys(world) == [key]


@pytest.mark.parametrize("path", ["/ui/aliases/set", "/ui/aliases/remove"])
@pytest.mark.parametrize("kind", ["", "other", "ADDRESS", "bogus"])
def test_alias_refuses_an_unknown_kind_without_staging(world: ApiWorld, path: str, kind: str) -> None:
    answer = Browser(world).post(path, source="info@example.org", kind=kind, targets="anna@example.org")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Unknown alias type" in answer.text
    assert _keys(world) == []


def test_alias_and_antispam_forms_parse_urlencoded_bodies(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    answer = browser.post("/ui/aliases/set", source="info@example.org", kind="address", targets="a@example.org")
    assert answer.status_code == HTTPStatus.OK
    setting = browser.post("/ui/antispam/settings", key="spam.greylisting.enabled", value="true")
    assert setting.status_code == HTTPStatus.OK
    assert _keys(world) == ["alias.info@example.org.targets", "spam.greylisting.enabled"]


def test_alias_refuses_a_non_ascii_source_without_staging(world: ApiWorld) -> None:
    answer = Browser(world).post("/ui/aliases/set", source="ünï@example.org", kind="address", targets="a@example.org")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _keys(world) == []


def test_alias_page_offers_the_managed_domains_and_is_closed_to_viewers() -> None:
    world = build_world(mailboxes={"anna@example.org": None}, users={"viewer": Role.READ_ONLY})
    page = Browser(world).get("/ui/aliases/new").text
    assert '<option value="example.org">' in page
    assert 'id="alias-create"' in page
    assert 'href="/ui/aliases"' in page
    assert "/static/js/alias-create.js" in page
    assert "/static/js/mailbox-create.js" in page
    listing = Browser(world).get("/ui/aliases").text
    assert 'href="/ui/aliases/new"' in listing
    assert "alias-set-dialog" not in listing
    refused = Browser(world, "viewer").client.get("/ui/aliases/new", follow_redirects=False)
    assert refused.status_code == HTTPStatus.SEE_OTHER
    assert refused.headers["location"] == "/ui/aliases"


@pytest.mark.parametrize(
    ("kind", "fields", "key"),
    [
        ("address", {"local_part": "Info", "domain": "example.org"}, "alias.info@example.org.targets"),
        ("catch_all", {"domain": "example.org"}, "alias.@example.org.targets"),
        ("catch_all", {"local_part": "ignored", "domain": "example.org"}, "alias.@example.org.targets"),
        ("regex", {"source": "/^a.*@example\\.org$/"}, "regex-alias./^a.*@example\\.org$/.targets"),
    ],
)
def test_alias_source_is_composed_per_kind_on_the_server(
    world: ApiWorld, kind: str, fields: dict[str, str], key: str
) -> None:
    answer = Browser(world).post("/ui/aliases/set", kind=kind, targets="anna@example.org", **fields)
    assert answer.status_code == HTTPStatus.OK
    assert answer.headers["HX-Push-Url"] == "/ui/aliases"
    assert _keys(world) == [key]


def test_alias_stage_and_new_stays_on_an_empty_form(world: ApiWorld) -> None:
    again = Browser(world).post(
        "/ui/aliases/set", kind="address", local_part="info", domain="example.org", targets="a@example.org", after="new"
    )
    assert again.status_code == HTTPStatus.OK
    assert 'id="alias-create"' in again.text
    assert "HX-Push-Url" not in again.headers
    assert _keys(world) == ["alias.info@example.org.targets"]


@pytest.mark.parametrize(
    ("kind", "fields", "field"),
    [
        ("address", {"local_part": "info@example.org", "domain": "example.org"}, "local_part"),
        ("address", {"local_part": "", "domain": "example.org"}, "local_part"),
        ("address", {"local_part": "info", "domain": ""}, "domain"),
        ("catch_all", {"domain": ""}, "domain"),
        ("regex", {"source": "/(/"}, "source"),
    ],
)
def test_alias_refused_source_stages_nothing_and_names_its_field(
    world: ApiWorld, kind: str, fields: dict[str, str], field: str
) -> None:
    answer = Browser(world).post("/ui/aliases/set", kind=kind, targets="anna@example.org", **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert f'data-field="{field}"' in answer.text
    assert _keys(world) == []


def test_alias_without_recipients_names_the_recipients_field(world: ApiWorld) -> None:
    answer = Browser(world).post(
        "/ui/aliases/set", kind="address", local_part="info", domain="example.org", targets=" "
    )
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert 'data-field="targets"' in answer.text
    assert _keys(world) == []


def _many_domains(count: int) -> ApiWorld:
    return build_world(mailboxes={f"u@d{index:03d}.org": None for index in range(count)})


@pytest.mark.parametrize("count", [101, 250])
def test_domain_list_shows_every_domain_and_queries_dkim_for_the_first_hundred_only(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    world = _many_domains(count)
    queried: list[str] = []
    original = world.services.views.dkim_status

    def counting(actor, domain):
        queried.append(domain)
        return original(actor, domain)

    monkeypatch.setattr(world.services.views, "dkim_status", counting)
    page = Browser(world).get("/ui/domains").text
    assert len(queried) == domains.MAX_DKIM_LOOKUPS
    assert queried == sorted(queried)
    for index in range(count):
        assert f"d{index:03d}.org" in page
    assert page.count("data-dkim-not-read") == count - domains.MAX_DKIM_LOOKUPS


def _inventory_down() -> object:
    message = "list-mailboxes: failed"
    raise InventoryUnavailableError(message)


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("/ui/domains/add", {"domain": "new.example", "password": CREDENTIAL}),
        ("/ui/aliases/set", {"source": "info@example.org", "kind": "address", "targets": "anna@example.org"}),
    ],
)
def test_a_refused_stage_is_a_plain_language_toast_and_not_inline(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str, fields: dict[str, str]
) -> None:
    monkeypatch.setattr(world.services.staging, "_inventory", _inventory_down)
    answer = Browser(world).post(path, **fields)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert answer.headers["X-UI-Fragment"] == "1"
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert toast["kind"] == "error"
    assert ERROR_TEXT["inventory_unavailable"] in toast["text"]
    assert "inventory_unavailable" not in toast["text"]
    assert "ui-notification-error" not in answer.text
    assert _keys(world) == []


_LOCK_STATES = list(version_declaration.LockState)


def _locked(state: str | None) -> Callable[..., object]:
    def read(*_args: object) -> object:
        raise DmsUnavailableError(
            "version_unconfirmed", "DMS version not confirmed; the configuration is not read", state
        )

    return read


@pytest.mark.parametrize("state", _LOCK_STATES)
def test_the_domain_list_explains_each_version_lock_state_in_plain_words(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    monkeypatch.setattr(world.services.views, "domains", _locked(state))
    page = Browser(world).get("/ui/domains").text
    text = version_lock_text("version_unconfirmed", state)
    assert text is not None
    assert html.escape(text, quote=False) in page or html.escape(text) in page
    assert "not supported:" not in page
    assert "not confirmed; the configuration is not read" not in page
    if state == version_declaration.LockState.CHECKING:
        # Only the first version check in flight is pending; it carries the hourglass and settles to Unknown.
        assert "Analyzing" in page
        assert "Unavailable" not in page
        assert page.count("hourglass_empty") == 1
        assert "data-pending-page" in page
        assert REASON_REFRESH_EXHAUSTED in page
    else:
        # A read failure with a confirmed version is this page's Unknown, not the not-connected notice.
        assert "<span>Unknown</span>" in page
        assert "Unavailable" not in page
        assert "Analyzing" not in page
        assert "Mail server not connected" not in page
        assert "domains-connection-notice" not in page
        assert "hourglass_empty" not in page
        assert "data-pending-page" not in page


def test_each_version_lock_state_has_its_own_text() -> None:
    texts = {version_lock_text("version_unconfirmed", state) for state in _LOCK_STATES}
    assert len(texts) == len(_LOCK_STATES)
    assert version_lock_text("unexpected_response", "unreachable") is None


def test_an_unknown_version_lock_state_falls_back_to_a_neutral_text() -> None:
    neutral = version_lock_text("version_unconfirmed", "unconfirmed")
    assert version_lock_text("version_unconfirmed", "some_future_state") == neutral
    assert version_lock_text("version_unconfirmed", None) == neutral


@pytest.mark.parametrize(("path", "view"), [("/ui/aliases", "aliases"), ("/ui/mailboxes", "mailboxes")])
def test_the_alias_and_mailbox_lists_explain_the_version_lock(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch, path: str, view: str
) -> None:
    monkeypatch.setattr(world.services.views, view, _locked("unreachable"))
    page = Browser(world).get(path).text
    assert "starting or not reachable" in page
    assert "Unknown" in page
    assert "Unavailable" not in page
    assert "connection-notice" not in page


STAGED_NOTICE = (
    "Publish this TXT record, then check it. "
    "The key is prepared only: it is not installed and does not sign mail until you install it."
)


@pytest.fixture
def dkim_world(tmp_path: Path) -> ApiWorld:
    world = build_world(
        mailboxes={"postmaster@example.org": None}, users={"operator": Role.OPERATOR, "viewer": Role.READ_ONLY}
    )
    world.services.dkim_managed_dir = tmp_path / "managed"
    world.services.dkim_managed_dir.mkdir()
    world.services.dkim_config_dir = tmp_path / "config"
    (world.services.dkim_config_dir / "rspamd" / "dkim").mkdir(parents=True)
    return world


def _staging(world: ApiWorld) -> Path:
    assert world.services.dkim_managed_dir is not None
    return world.services.dkim_managed_dir / "dkim-staging"


def _tree(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _toast_of(answer: object) -> dict[str, str]:
    return json.loads(answer.headers["HX-Trigger"])["dms-toast"]


def _dkim_audit(world: ApiWorld) -> list[dict[str, object]]:
    return world.rows("SELECT actor, result, target FROM audit_log WHERE action = 'dkim.key.generate' ORDER BY id")


def test_loading_the_dkim_tab_generates_no_key_and_shows_no_signing_status(dkim_world: ApiWorld) -> None:
    answer = Browser(dkim_world).get("/ui/domains/example.org")
    assert answer.status_code == HTTPStatus.OK
    assert 'hx-post="/ui/domains/dkim-generate"' in answer.text
    assert STAGED_NOTICE not in answer.text
    assert not _staging(dkim_world).exists()
    assert _dkim_audit(dkim_world) == []


def test_an_administrator_stages_a_key_and_sees_only_the_public_record(dkim_world: ApiWorld) -> None:
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="Example.ORG", selector="mail")
    assert answer.status_code == HTTPStatus.OK
    body = html.unescape(answer.text)
    assert STAGED_NOTICE in body
    assert _toast_of(answer)["text"] == "DKIM key staged. It is not installed and does not sign mail."
    assert "ui-notification" not in body.split("data-dkim-staged", 1)[1].split("data-copy-status", 1)[0]
    assert "mail._domainkey.example.org" in body
    assert "v=DKIM1; k=rsa; p=" in body
    assert "signing is active" not in body.lower().replace("signing is not active", "")
    staged = _staging(dkim_world) / "example.org-mail.private"
    pem = staged.read_bytes()
    assert pem.startswith(b"-----BEGIN PRIVATE KEY-----")
    key_body = b"".join(pem.splitlines()[1:-1]).decode("ascii")
    for text in (body, answer.headers.get("HX-Trigger", "")):
        assert not any(marker in text for marker in ("PRIVATE KEY", "-----BEGIN"))
        assert key_body[:64] not in text
    assert _dkim_audit(dkim_world) == [{"actor": "root", "result": "success", "target": "mail._domainkey.example.org"}]
    assert "PRIVATE" not in json.dumps(dkim_world.rows("SELECT * FROM audit_log"))
    assert "data-dkim-active-selector" not in body


def test_another_active_selector_is_shown_apart_from_the_staged_key(dkim_world: ApiWorld) -> None:
    assert dkim_world.services.dkim_config_dir is not None
    (dkim_world.services.dkim_config_dir / "rspamd" / "dkim_selectors.map").write_text("example.org mail\n")
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="s2026")
    assert answer.status_code == HTTPStatus.OK
    body = html.unescape(answer.text)
    assert STAGED_NOTICE in body
    active = body.split("data-dkim-active-selector>", 1)[1].split("</p>", 1)[0]
    assert '<span class="u-mono">mail</span>' in active
    assert "Signing has not switched to the prepared selector" in active
    assert '<span class="u-mono">s2026</span>' in active
    assert 'value="s2026._domainkey.example.org"' in body
    assert "mail._domainkey.example.org" not in body
    assert (_staging(dkim_world) / "example.org-s2026.private").is_file()
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["success"]


@pytest.mark.parametrize("name", ["operator", "viewer"])
def test_only_an_administrator_may_generate_a_dkim_key(dkim_world: ApiWorld, name: str) -> None:
    browser = Browser(dkim_world, name)
    assert 'hx-post="/ui/domains/dkim-generate"' not in browser.get("/ui/domains/example.org").text
    answer = browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _toast_of(answer)["title"] == "Not authorized"
    assert not _staging(dkim_world).exists()
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["denied"]


def test_an_anonymous_request_cannot_generate_a_dkim_key(dkim_world: ApiWorld) -> None:
    anonymous = TestClient(dkim_world.app, base_url=ORIGIN)
    answer = anonymous.post(
        "/ui/domains/dkim-generate",
        content=urlencode({"domain": "example.org", "selector": "mail"}),
        headers={"Origin": ORIGIN, "content-type": FORM, "HX-Request": "true"},
        follow_redirects=False,
    )
    assert answer.status_code in {HTTPStatus.SEE_OTHER, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
    assert not _staging(dkim_world).exists()


@pytest.mark.parametrize("token", [None, "forged-token"])
def test_dkim_generation_requires_the_csrf_token(dkim_world: ApiWorld, token: str | None) -> None:
    browser = Browser(dkim_world)
    headers = {"Origin": ORIGIN, "content-type": FORM, "HX-Request": "true"}
    if token is not None:
        headers[CSRF_HEADER] = token
    assert browser.client.cookies.get(CSRF_COOKIE)
    answer = browser.client.post(
        "/ui/domains/dkim-generate", content=urlencode({"domain": "example.org", "selector": "mail"}), headers=headers
    )
    assert answer.status_code == HTTPStatus.FORBIDDEN
    assert not _staging(dkim_world).exists()


@pytest.mark.parametrize(
    ("domain", "selector", "message"),
    [
        ("not a domain", "mail", "Enter a valid domain name"),
        ("../../etc", "mail", "Enter a valid domain name"),
        ("192.168.0.1", "mail", "Enter a valid domain name"),
        ("example.123", "mail", "Enter a valid domain name"),
        ("example.org\nexample.net", "mail", "Enter a valid domain name"),
        ("exam\x00ple.org", "mail", "Enter a valid domain name"),
        ("example.org", "ma\til", "Enter a selector of letters"),
        ("example.org", "../mail", "Enter a selector of letters"),
        ("example.org", "a/b", "Enter a selector of letters"),
        ("example.org", "", "Enter a selector of letters"),
    ],
)
def test_dkim_generation_refuses_an_invalid_domain_or_selector(
    dkim_world: ApiWorld, domain: str, selector: str, message: str
) -> None:
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain=domain, selector=selector)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert message in html.unescape(answer.text)
    assert STAGED_NOTICE not in answer.text
    assert not _staging(dkim_world).exists()


@pytest.mark.parametrize(
    ("root_attribute", "existing", "message"),
    [
        ("dkim_managed_dir", "dkim-staging", "already staged"),
        ("dkim_config_dir", "rspamd/dkim", "already installed"),
    ],
)
def test_dkim_generation_never_replaces_an_existing_key(
    dkim_world: ApiWorld, root_attribute: str, existing: str, message: str
) -> None:
    root = getattr(dkim_world.services, root_attribute)
    assert root is not None
    folder = root / existing
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    folder.chmod(0o700)
    (folder / "example.org-mail.private").write_bytes(b"existing key material")
    before = _tree(root.parent)
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert message in html.unescape(answer.text)
    assert STAGED_NOTICE not in answer.text
    assert _tree(root.parent) == before
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["rejected"]


@pytest.mark.parametrize("domain", ["foreign.example", "sub.example.org"])
def test_dkim_generation_refuses_a_domain_the_mail_server_does_not_manage(dkim_world: ApiWorld, domain: str) -> None:
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain=domain, selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "This domain is not managed by this mail server; no key was generated." in html.unescape(answer.text)
    assert STAGED_NOTICE not in answer.text
    assert not _staging(dkim_world).exists()
    assert _dkim_audit(dkim_world) == [{"actor": "root", "result": "rejected", "target": f"mail._domainkey.{domain}"}]


def test_dkim_generation_refuses_when_the_domain_list_cannot_be_read(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dkim_world.services.views, "domains", _locked("unreachable"))
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "The managed domains of the mail server could not be read; no key was generated." in html.unescape(
        answer.text
    )
    assert STAGED_NOTICE not in answer.text
    assert not _staging(dkim_world).exists()
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["rejected"]


def test_dkim_generation_refuses_when_the_selector_map_cannot_be_read(dkim_world: ApiWorld) -> None:
    assert dkim_world.services.dkim_config_dir is not None
    (dkim_world.services.dkim_config_dir / "rspamd" / "dkim_selectors.map").mkdir()
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "could not be checked; no key was generated" in html.unescape(answer.text)
    assert not _staging(dkim_world).exists()
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["rejected"]


def test_dkim_generation_refuses_when_the_config_root_cannot_be_checked(dkim_world: ApiWorld) -> None:
    dkim_world.services.dkim_config_dir = None
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "could not be checked; no key was generated" in html.unescape(answer.text)
    assert STAGED_NOTICE not in answer.text
    assert not _staging(dkim_world).exists()
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["rejected"]


@pytest.mark.parametrize(
    ("domain", "selector"),
    [
        ("Example.ORG", "mail\n"),
        ("example.org\r\nforged entry", "mail"),
        ("example.org", "ma\x00il"),
        ("example.org", "ma\til"),
        ("exa\x1bmple.org", "\tmail"),
    ],
)
def test_dkim_audit_target_carries_no_control_characters(dkim_world: ApiWorld, domain: str, selector: str) -> None:
    Browser(dkim_world).post("/ui/domains/dkim-generate", domain=domain, selector=selector)
    [row] = _dkim_audit(dkim_world)
    target = str(row["target"])
    assert target in {"(invalid input)", "mail._domainkey.example.org"}
    assert target.isprintable()
    if row["result"] == "success":
        assert domain.strip().lower() == "example.org"
        assert selector.strip() == "mail"


def test_dkim_generation_without_a_managed_dir_is_audited(dkim_world: ApiWorld) -> None:
    dkim_world.services.dkim_managed_dir = None
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="Example.ORG", selector="Mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "the managed directory is not configured" in html.unescape(answer.text)
    assert _dkim_audit(dkim_world) == [
        {"actor": "root", "result": "unavailable", "target": "mail._domainkey.example.org"}
    ]


def test_an_unsafe_staging_directory_is_an_understandable_error(dkim_world: ApiWorld) -> None:
    staging = _staging(dkim_world)
    staging.mkdir(mode=0o755)
    staging.chmod(0o755)
    answer = Browser(dkim_world).post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "The DKIM staging directory is not safe to use; no key was generated." in html.unescape(answer.text)
    assert list(staging.iterdir()) == []


def _cache_with(monkeypatch: pytest.MonkeyPatch, **items: tuple[CheckStatus, str | None]) -> DnsStatusCache:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    report = tuple(
        DnsCheckItem(
            record.upper(),
            "mail._domainkey.example.org" if record == "dkim" else "example.org",
            status,
            None,
            actual,
        )
        for record, (status, actual) in items.items()
    )
    cache.store(DnsReport("example.org", report))
    return cache


PUBLISHED = "v=DKIM1; k=rsa; p=" + base64.b64encode(
    rsa.generate_private_key(65537, 2048)
    .public_key()
    .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
).decode("ascii")


def _dkim_cache(
    monkeypatch: pytest.MonkeyPatch, status: CheckStatus, actual: str | None = None, selector: str = "mail"
) -> DnsStatusCache:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    item = DnsCheckItem("DKIM", f"{selector}._domainkey.example.org", status, None, actual)
    cache.store(DnsReport("example.org", (item,)))
    return cache


def _dkim_panel(browser: Browser, path: str = "/ui/domains/example.org") -> str:
    """The DKIM section of the domain page, unescaped."""
    page = html.unescape(browser.get(path).text)
    return page.split('id="dkim-panel"', 1)[1].split('id="spf-panel"', 1)[0]


def test_a_published_key_is_found_by_the_server_and_judged_without_any_form_input(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    panel = _dkim_panel(Browser(dkim_world))
    assert 'data-dkim-state="unknown"' in panel
    assert "mail._domainkey.example.org" in panel
    assert PUBLISHED in panel
    assert "rsa, 2048 bits" in panel
    assert "no local key to compare" in panel
    assert "Correct" not in panel.split("data-dkim-details", 1)[0]
    assert "data-dkim-expected" not in panel
    assert "Check again</button>" in panel
    assert ">Verify</button>" not in panel
    assert "Look up</button>" not in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel


def test_a_published_key_that_differs_from_the_staged_key_is_a_mismatch_and_the_staged_record_stays_visible(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(dkim_world)
    browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    panel = _dkim_panel(browser)
    assert 'data-dkim-state="mismatch"' in panel
    assert "The published key does not belong to the key on this server." in panel
    assert "data-dkim-expected" in panel
    assert "v=DKIM1; k=rsa; p=MII" in panel.split("data-dkim-expected", 1)[1]
    assert PUBLISHED in panel.split("data-dkim-published", 1)[1].split("</code>", 1)[0]
    assert 'id="dkim-record-value"' in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel.split("data-dkim-generator-disclosure", 1)[0]


def _regenerate(browser: Browser, selector: str, **extra: str) -> Any:
    return browser.post("/ui/domains/dkim-regenerate", domain="example.org", selector=selector, **extra)


def _regenerate_audit(world: ApiWorld) -> list[str]:
    return [
        r["result"] for r in world.rows("SELECT result FROM audit_log WHERE action = 'dkim.regenerate' ORDER BY id")
    ]


@pytest.mark.parametrize("status", [CheckStatus.CORRECT, CheckStatus.DIVERGENT])
def test_a_new_key_is_offered_for_a_published_key_that_is_not_proven_and_never_for_a_proven_one(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch, status: CheckStatus
) -> None:
    _dkim_cache(monkeypatch, status, PUBLISHED)
    panel = _dkim_panel(Browser(dkim_world))
    assert 'hx-post="/ui/domains/dkim-regenerate"' in panel
    assert 'name="reauth_password"' not in panel
    assert 'name="same_selector"' in panel
    assert 'name="selector" type="text" value="mail' in panel


def _proven_key(world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> Browser:
    """A staged key whose public record DNS publishes unchanged."""
    browser = _stage(world)
    record = domains.staged_record(world.services.dkim_managed_dir, "example.org", "mail").record_value
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    item = DnsCheckItem("DKIM", "mail._domainkey.example.org", CheckStatus.CORRECT, record, record)
    cache.store(DnsReport("example.org", (item,)))
    return browser


def test_no_new_key_is_offered_where_the_published_key_equals_the_local_key(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _proven_key(dkim_world, monkeypatch)
    panel = _dkim_panel(browser)
    assert 'data-dkim-state="correct"' in panel
    assert 'hx-post="/ui/domains/dkim-regenerate"' not in panel
    _no_key_material(panel, (_staging(dkim_world) / "example.org-mail.private").read_bytes())


def test_a_new_key_under_a_new_selector_is_staged_without_a_password_and_audited(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    answer = _regenerate(Browser(dkim_world), "mail202612")
    assert answer.status_code == HTTPStatus.OK
    body = html.unescape(answer.text)
    pem = (_staging(dkim_world) / "example.org-mail202612.private").read_bytes()
    assert 'value="mail202612._domainkey.example.org"' in body
    _no_key_material(body, pem)
    assert _regenerate_audit(dkim_world) == ["success"]
    assert _dkim_audit(dkim_world) == []


def test_a_new_key_is_refused_for_non_administrators(dkim_world: ApiWorld) -> None:
    assert _regenerate(Browser(dkim_world), "mail202612").status_code == HTTPStatus.OK
    for name in ("operator", "viewer"):
        answer = _regenerate(Browser(dkim_world, name), "mail202701")
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert _toast_of(answer)["title"] == "Not authorized"
    assert not (_staging(dkim_world) / "example.org-mail202701.private").exists()
    assert _regenerate_audit(dkim_world) == ["success", "denied", "denied"]


def test_the_current_selector_is_regenerated_only_with_the_explicit_acknowledgement(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    browser = Browser(dkim_world)
    refused = _regenerate(browser, "mail")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert not _staging(dkim_world).exists()
    accepted = _regenerate(browser, "mail", same_selector="1")
    assert accepted.status_code == HTTPStatus.OK
    assert (_staging(dkim_world) / "example.org-mail.private").is_file()


def test_a_missing_key_shows_the_generator_instead_of_the_evaluation_with_the_domain_filled_in(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    page = html.unescape(Browser(dkim_world).get("/ui/domains/example.org").text)
    panel = page.split('id="dkim-panel"', 1)[1].split('id="spf-panel"', 1)[0]
    assert 'data-dkim-state="missing"' in panel
    assert 'hx-post="/ui/domains/dkim-generate"' in panel
    assert "<details" not in panel
    assert 'name="domain" value="example.org"' in panel
    assert 'id="dkim-generate-selector" name="selector" type="text" value="mail"' in panel
    assert "Generate DKIM key</button>" in panel
    assert "data-dkim-result" not in panel
    assert "DKIM key staging" not in page
    assert "DKIM verification" not in page


def test_an_unknown_lookup_is_evaluated_as_unknown_and_the_generator_waits_behind_a_disclosure(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.TIMEOUT)
    panel = _dkim_panel(Browser(dkim_world))
    assert 'data-dkim-state="unknown"' in panel
    assert "the state is unknown" in panel
    assert "Check again</button>" in panel
    disclosure = panel.split("data-dkim-generator-disclosure", 1)[1]
    assert "Generate a new key anyway" in disclosure
    assert 'hx-post="/ui/domains/dkim-generate"' in disclosure
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel.split("data-dkim-generator-disclosure", 1)[0]


def test_an_unknown_state_with_a_staged_key_offers_no_second_generator(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(dkim_world)
    browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    _dkim_cache(monkeypatch, CheckStatus.UNAVAILABLE)
    panel = _dkim_panel(browser)
    assert 'data-dkim-state="unknown"' in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel
    assert "data-dkim-staged-record" in panel


def _as_connected_real_adapter(monkeypatch: pytest.MonkeyPatch, adapter: object) -> None:
    """A real adapter reports its version lock; without it the connection stays pending."""
    monkeypatch.setattr(adapter, "simulated", False)
    monkeypatch.setattr(adapter, "version_lock_reason", lambda: None, raising=False)


def _in_order(panel: str, *markers: str) -> None:
    """Every marker occurs, and in the given order."""
    positions = [panel.index(marker) for marker in markers]
    assert positions == sorted(positions), list(zip(markers, positions, strict=True))


def _stage(world: ApiWorld) -> Browser:
    browser = Browser(world)
    assert browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail").status_code == HTTPStatus.OK
    return browser


def _plant_key(world: ApiWorld, bits: int, selector: str = "mail") -> bytes:
    """A key file that was retained from an earlier run: no audit entry, a length other than the generator default."""
    staging = _staging(world)
    staging.mkdir(mode=0o700)
    pem = rsa.generate_private_key(65537, bits).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    (staging / f"example.org-{selector}.private").write_bytes(pem)
    (staging / f"example.org-{selector}.private").chmod(0o600)
    return pem


def _no_key_material(text: str, pem: bytes) -> None:
    body = b"".join(pem.splitlines()[1:-1]).decode("ascii")
    assert "PRIVATE KEY" not in text
    assert "-----BEGIN" not in text
    assert body[:64] not in text


def test_a_retained_key_with_a_missing_record_shows_its_real_length_as_pending_with_unproven_origin(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world))
    assert 'data-dkim-state="missing"' in panel
    assert "ui-status-warning" in panel
    assert ">Pending<" in panel
    assert ">Staged<" not in panel
    assert "Key prepared, not yet published in DNS" in panel
    assert "Prepared key: rsa, 3072 bits." in panel
    assert "2048 bits" not in panel.split("data-dkim-generator-beside", 1)[0]
    assert 'data-dkim-origin="unproven"' in panel
    assert "Origin not proven" in panel
    assert "by root" not in panel
    assert _dkim_audit(dkim_world) == []
    _no_key_material(panel, pem)
    assert (_staging(dkim_world) / "example.org-mail.private").read_bytes() == pem


def test_the_generator_is_visible_beside_a_prepared_key_for_an_administrator_and_never_overwrites_it(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    browser = Browser(dkim_world)
    panel = _dkim_panel(browser)
    beside = panel.split("data-dkim-generator-beside", 1)[1]
    assert "data-dkim-generator-disclosure" not in panel
    assert 'hx-post="/ui/domains/dkim-generate"' in beside
    assert "Generates an RSA 2048 key" in beside
    assert "at most 63 characters" in beside
    assert 'id="dkim-generate-selector" name="selector" type="text" value=""' in beside
    refused = browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "already staged; it was left unchanged" in html.unescape(refused.text)
    assert (_staging(dkim_world) / "example.org-mail.private").read_bytes() == pem
    assert [row["result"] for row in _dkim_audit(dkim_world)] == ["rejected"]


def test_a_key_generated_by_the_manager_names_actor_and_time_on_a_fresh_session(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stage(dkim_world)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world))
    assert 'data-dkim-origin="proven"' in panel
    origin = panel.split('data-dkim-origin="proven"', 1)[1].split("</p>", 1)[0]
    assert "by root" in origin
    assert "<time" in origin
    assert "according to the audit trail" in origin
    assert "Prepared key: rsa, 2048 bits." in panel


def test_an_operator_sees_the_prepared_key_without_the_origin_or_the_generator(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world, "operator"))
    assert "Key prepared, not yet published in DNS" in panel
    assert "Prepared key: rsa, 3072 bits." in panel
    assert 'data-dkim-origin="restricted"' in panel
    assert "data-dkim-generator-denied" in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel
    _no_key_material(panel, pem)


def test_a_read_only_user_gets_no_generator_and_no_key_data_from_the_dkim_pages(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    pem = _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    browser = Browser(dkim_world, "viewer")
    page = browser.get("/ui/domains").text
    assert 'hx-post="/ui/domains/dkim-generate"' not in page
    assert "dkim-generate-selector" not in page
    _no_key_material(page, pem)
    edit = browser.client.get("/ui/domains/example.org", follow_redirects=False)
    assert edit.status_code == HTTPStatus.SEE_OTHER
    assert edit.headers["location"] == "/ui/domains"
    assert browser.get("/ui/domains/dkim-state?domain=example.org").status_code == HTTPStatus.FORBIDDEN


def test_a_published_key_explains_why_no_generator_is_offered(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _dkim_panel(_proven_key(dkim_world, monkeypatch))
    assert "data-dkim-generator-unavailable" in panel
    assert "replacing a published key is not supported" in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel


def test_an_unknown_state_with_a_prepared_key_explains_that_the_key_is_never_replaced(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.TIMEOUT)
    panel = _dkim_panel(Browser(dkim_world))
    assert "data-dkim-generator-unavailable" in panel
    assert "is never replaced" in panel
    assert "Key prepared, not yet published in DNS" in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel


def test_a_published_and_a_prepared_key_are_listed_apart_in_the_details(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    details = _dkim_panel(Browser(dkim_world)).split("data-dkim-details", 1)[1]
    assert "<dt>Published key</dt>" in details
    assert "rsa, 2048 bits" in details.split("data-dkim-key", 1)[1].split("</dd>", 1)[0]
    assert "rsa, 3072 bits" in details.split("data-dkim-local-key-detail", 1)[1].split("</dd>", 1)[0]


def test_the_copy_fields_carry_a_manual_copy_hint_for_browsers_without_the_clipboard_api(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world))
    hint = panel.split("data-copy-fallback>", 1)[1].split("</p>", 1)[0]
    assert "HTTPS or localhost" in hint
    assert "copy it with the keyboard" in hint
    assert 'data-copy-text="dkim-record-value"' in panel


def test_the_polled_panel_shows_the_prepared_key_state_too(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plant_key(dkim_world, 3072)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    fragment = html.unescape(Browser(dkim_world).get("/ui/domains/dkim-state?domain=example.org").text)
    assert "Key prepared, not yet published in DNS" in fragment
    assert "Prepared key: rsa, 3072 bits." in fragment
    assert ">Staged<" not in fragment


def test_a_staged_key_with_a_missing_record_leads_with_staged_then_the_record_then_the_dns_check(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _stage(dkim_world)
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(browser)
    _in_order(
        panel,
        "ui-status-",
        STAGED_NOTICE,
        'id="dkim-record-name"',
        'id="dkim-record-value"',
        "data-dkim-result",
        'id="dkim-recheck"',
        "data-dkim-details",
        "data-dkim-expected",
        "data-dkim-generator-beside",
    )
    assert "data-dkim-generator-disclosure" not in panel
    assert panel.index(">Pending<") < panel.index(">Missing<")
    assert ">Staged<" not in panel
    assert "Key prepared, not yet published in DNS" in panel
    assert panel.count('id="dkim-record-value"') == 1
    assert panel.count('data-copy-text="dkim-record-value"') == 1
    assert "ui-notification" not in panel
    assert '<details class="ui-disclosure" data-dkim-details>' in panel
    assert "v=DKIM1; k=rsa; p=MII" in panel.split("data-dkim-expected", 1)[1]
    assert "PRIVATE KEY" not in panel


def test_a_proven_record_has_no_publishing_block_and_claims_only_the_check(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel = _dkim_panel(_proven_key(dkim_world, monkeypatch))
    _in_order(panel, "DNS check", ">Correct<", 'id="dkim-recheck"', "data-dkim-details", "data-dkim-published")
    assert ">Staged<" not in panel
    assert ">Pending<" not in panel
    assert "dkim-record-name" not in panel
    assert "A DNS match does not prove that DMS signs mail." in panel


def test_a_mismatch_keeps_the_message_visible_before_the_record_details(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = _stage(dkim_world)
    _dkim_cache(monkeypatch, CheckStatus.CORRECT, PUBLISHED)
    panel = _dkim_panel(browser)
    _in_order(
        panel,
        'id="dkim-record-value"',
        ">Mismatch<",
        "The published key does not belong to the key on this server.",
        "data-dkim-details",
        "data-dkim-published",
        "data-dkim-expected",
    )
    assert "data-dkim-details" in panel.split("The published key does not belong to the key on this server.", 1)[1]


def test_an_unknown_state_shows_the_uncertainty_before_the_collapsed_generator(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.TIMEOUT)
    panel = _dkim_panel(Browser(dkim_world))
    _in_order(
        panel,
        "DNS check",
        "the state is unknown",
        'id="dkim-recheck"',
        "data-dkim-details",
        "data-dkim-generator-disclosure",
    )
    assert "dkim-record-name" not in panel


def test_without_a_key_anywhere_the_generator_is_the_main_action_without_an_alarm(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world))
    _in_order(panel, "No DKIM key is published", 'hx-post="/ui/domains/dkim-generate"')
    assert "ui-status-danger" not in panel
    assert "ui-notification" not in panel
    assert "data-dkim-details" not in panel


def test_the_analyzing_state_shows_the_running_check_before_the_details(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", type("R", (), {"request": lambda *_: True})())
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    panel = _dkim_panel(Browser(dkim_world))
    _in_order(panel, "DNS check", "Analyzing", 'id="dkim-recheck"', "data-dkim-details")


def test_an_operator_sees_the_evaluation_but_cannot_generate_a_key(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dkim_panel(Browser(dkim_world, "operator"))
    assert "data-dkim-generator-denied" in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel


def test_without_a_cached_result_the_panel_says_checking_starts_one_lookup_and_polls_with_a_limit(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    class Refresher:
        def request(self, domain: str, _check: object) -> bool:
            started.append(domain)
            return True

    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", Refresher())
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    browser = Browser(dkim_world)
    panel = _dkim_panel(browser)
    assert 'data-dkim-state="analyzing"' in panel
    assert "Analyzing" in panel
    assert panel.count("hourglass_empty") == 1
    assert 'hx-get="/ui/domains/dkim-state?domain=example.org&wait=1"' in panel
    assert 'hx-post="/ui/domains/dkim-generate"' not in panel
    assert started == ["example.org"]
    last = browser.get(f"/ui/domains/dkim-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT}")
    assert last.status_code == HTTPStatus.OK
    assert 'data-dkim-state="unknown"' in last.text
    assert "Analyzing" not in last.text
    assert "hourglass_empty" not in last.text
    assert "hx-get" not in last.text.split('id="dkim-panel"', 1)[1].split(">", 1)[0]


def test_the_polled_panel_is_a_fragment_for_operators_and_refuses_everything_else(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dkim_cache(monkeypatch, CheckStatus.MISSING)
    answer = Browser(dkim_world).get("/ui/domains/dkim-state?domain=example.org")
    assert answer.status_code == HTTPStatus.OK
    assert answer.text.lstrip().startswith('<div id="dkim-panel"')
    assert "<html" not in answer.text
    assert Browser(dkim_world, "viewer").get("/ui/domains/dkim-state?domain=example.org").status_code == (
        HTTPStatus.FORBIDDEN
    )
    assert Browser(dkim_world).get("/ui/domains/dkim-state?domain=other.example").status_code == HTTPStatus.NOT_FOUND
    too_long = f"/ui/domains/dkim-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT + 1}"
    assert Browser(dkim_world).get(too_long).status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_the_edit_page_shows_the_domain_named_in_the_url_and_no_domain_picker() -> None:
    browser = Browser(build_world(mailboxes={"a@alpha.org": None, "b@beta.org": None}))
    for name in ("alpha.org", "beta.org"):
        page = browser.get(f"/ui/domains/{name}").text
        assert f"<h1>Domain {name}</h1>" in page
        assert f"_domainkey.{name}" in html.unescape(page)
        assert "<select" not in page.split('id="dkim-panel"', 1)[1].split('id="spf-panel"', 1)[0]


def test_an_unmanaged_domain_has_no_edit_page_and_the_overview_says_there_is_none() -> None:
    browser = Browser(build_world())
    assert browser.get("/ui/domains/unmanaged.example").status_code == HTTPStatus.NOT_FOUND
    assert "No domains." in browser.get("/ui/domains").text


def test_the_check_again_action_composes_selector_and_expectation_on_the_server(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser(dkim_world)
    staged = browser.post("/ui/domains/dkim-generate", domain="example.org", selector="mail")
    assert staged.status_code == HTTPStatus.OK
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    seen: list[tuple[str, object]] = []

    def check_dns(_actor: object, domain: str, expectations: DnsExpectations) -> DnsReport:
        seen.append((domain, expectations))
        item = DnsCheckItem(
            "DKIM", f"{expectations.dkim_selector}._domainkey.{domain}", CheckStatus.MISSING, None, None
        )
        return DnsReport(domain, (item,))

    monkeypatch.setattr(dkim_world.services.diagnostics, "check_dns", check_dns)
    answer = browser.post("/ui/domains/dkim-recheck", domain="EXAMPLE.org", selector="forged", record="forged")
    assert answer.status_code == HTTPStatus.OK
    [(domain, expectations)] = seen
    assert domain == "example.org"
    assert expectations.dkim_selector == "mail"
    assert str(expectations.dkim_record).startswith("v=DKIM1; k=rsa; p=MII")
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["title"] == "DKIM check"
    assert 'data-dkim-state="missing"' in answer.text
    assert cache.get("example.org") is not None


def test_the_check_again_action_refuses_a_domain_the_server_does_not_manage(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dkim_world.services.diagnostics, "check_dns", lambda *_args: calls.append("lookup"))
    answer = Browser(dkim_world).post("/ui/domains/dkim-recheck", domain="other.example")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "not managed by this mail server" in _toast_of(answer)["text"]
    assert calls == []


def test_cached_dns_results_show_as_row_badges_and_a_failed_lookup_is_never_green(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_with(
        monkeypatch,
        spf=(CheckStatus.MISSING, None),
        dkim=(CheckStatus.TIMEOUT, None),
        dmarc=(CheckStatus.DIVERGENT, "v=DMARC1; p=none"),
    )
    page = Browser(dkim_world).get("/ui/domains").text
    row = page.split("<tbody", 1)[1].split("</tr>", 1)[0]
    assert "Missing" in row and "Unknown" in row and "Correct" not in row
    assert "data-dns-warnings" not in page
    assert "DNS details" not in page


def test_the_domains_list_shows_cached_dns_dkim_spf_and_tls_status_without_the_old_check_tabs(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cache_with(
        monkeypatch,
        mx=(CheckStatus.CORRECT, "10 mail.example.org"),
        spf=(CheckStatus.MISSING, None),
        dkim=(CheckStatus.DIVERGENT, PUBLISHED),
    )
    page = html.unescape(Browser(dkim_world).get("/ui/domains").text)
    header = page.split("<thead", 1)[1].split("</thead>", 1)[0]
    assert [word for word in ("Domain", "DNS", "DKIM", "SPF", "TLS", "Change", "Actions") if f">{word}<" in header] == [
        "Domain",
        "DNS",
        "DKIM",
        "SPF",
        "TLS",
        "Actions",
    ]
    action = page.split('hx-post="/ui/domains/dns-refresh"', 1)[1].split("</form>", 1)[0]
    assert "refresh" in action and "sticky_note_2" not in page
    assert 'aria-label="Check DNS records (SPF and DKIM) of example.org"' in action
    row = page.split("<tbody", 1)[1].split("</tr>", 1)[0]
    assert all(word in row for word in ("Correct", "Missing", "Mismatch"))
    assert "domain-dns" not in page
    assert "domain-tls" not in page


def test_an_uncached_lookup_is_analyzing_for_an_operator_and_unknown_for_a_viewer(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", SimpleNamespace(request=lambda *_args: True))
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    operator_row = Browser(dkim_world).get("/ui/domains").text.split("<tbody", 1)[1].split("</tr>", 1)[0]
    assert "Analyzing" in operator_row
    viewer_row = Browser(dkim_world, "viewer").get("/ui/domains").text.split("<tbody", 1)[1].split("</tr>", 1)[0]
    assert "Analyzing" not in viewer_row
    assert "Unknown" in viewer_row


def test_a_staged_removal_and_a_staged_new_domain_carry_the_staged_badge_next_to_the_name() -> None:
    browser = Browser(_cascade_world())
    assert browser.post("/ui/domains/add", domain="new.example", password=CREDENTIAL).status_code == HTTPStatus.OK
    assert _remove(browser, "beta.org").status_code == HTTPStatus.OK
    page = browser.get("/ui/domains").text
    rows = {
        row.split("</th>", 1)[0].split(">", 1)[1]: row
        for row in page.split("<tbody", 1)[1].split("</tbody>", 1)[0].split('<th scope="row"')[1:]
    }
    new_name = next(name for name in rows if name.startswith("new.example"))
    removed = next(name for name in rows if name.startswith("beta.org"))
    untouched = next(name for name in rows if name.startswith("example.org"))
    assert "Staged" in new_name and "Staged" in removed and "Staged" not in untouched


def _spf_cache(
    monkeypatch: pytest.MonkeyPatch, status: CheckStatus, actual: str | None = None, detail: str = ""
) -> None:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    cache.store(DnsReport("example.org", (DnsCheckItem("SPF", "example.org", status, None, actual, detail),)))


def _spf_panel(browser: Browser, path: str = "/ui/domains/example.org") -> str:
    """The SPF section of the domain page, unescaped."""
    page = html.unescape(browser.get(path).text)
    return page.split('id="spf-panel"', 1)[1].split('id="dmarc-panel"', 1)[0]


def test_a_published_spf_record_is_found_by_the_server_judged_and_prefills_the_builder_behind_a_disclosure(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.CORRECT, "v=spf1 include:spf.example.net ip4:192.0.2.0/24 -all")
    panel = _spf_panel(Browser(dkim_world))
    assert 'data-spf-state="correct"' in panel
    assert "Correct" in panel
    assert "v=spf1 include:spf.example.net ip4:192.0.2.0/24 -all" in panel.split("data-spf-published", 1)[1]
    assert "Check again</button>" in panel
    assert ">Verify</button>" not in panel
    assert "Look up</button>" not in panel
    assert 'id="spf-verify-domain"' not in panel
    assert "Build a changed record" in panel
    builder = panel.split("data-spf-builder-disclosure", 1)[1]
    assert 'name="includes" type="text" value="spf.example.net"' in builder
    assert 'name="addresses" type="text" value="192.0.2.0/24"' in builder
    assert '<option value="-all" selected>' in builder
    assert 'name="domain" value="example.org"' in builder


def test_a_missing_spf_record_shows_the_builder_instead_of_the_evaluation_with_the_domain_filled_in(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.MISSING)
    panel = _spf_panel(Browser(dkim_world))
    assert 'data-spf-state="missing"' in panel
    assert 'hx-post="/ui/domains/spf-build"' in panel
    assert "<details" not in panel
    assert 'name="domain" value="example.org"' in panel
    assert "data-spf-result" not in panel
    assert "spf-recheck" not in panel


def test_an_unknown_spf_lookup_is_unknown_and_the_builder_waits_behind_a_disclosure(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.TIMEOUT)
    panel = _spf_panel(Browser(dkim_world))
    assert 'data-spf-state="unknown"' in panel
    assert "the state is unknown" in panel
    assert "Check again</button>" in panel
    disclosure = panel.split("data-spf-builder-disclosure", 1)[1]
    assert "Build a new record anyway" in disclosure
    assert 'hx-post="/ui/domains/spf-build"' in disclosure
    assert 'hx-post="/ui/domains/spf-build"' not in panel.split("data-spf-builder-disclosure", 1)[0]


def test_an_invalid_spf_record_is_a_mismatch_with_the_reason(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.DIVERGENT, "v=spf1 -all | v=spf1 mx -all", "multiple SPF records")
    panel = _spf_panel(Browser(dkim_world))
    assert 'data-spf-state="mismatch"' in panel
    assert "multiple SPF records" in panel
    assert "Build a replacement record" in panel


def test_a_published_spf_text_is_escaped_and_bounded(dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    hostile = "v=spf1 <script>alert(1)</script> " + "x" * 5000
    _spf_cache(monkeypatch, CheckStatus.DIVERGENT, hostile, "malformed")
    answer = Browser(dkim_world).get("/ui/domains/example.org")
    assert "<script>alert(1)</script>" not in answer.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in answer.text
    assert "x" * 2001 not in answer.text


def test_an_operator_sees_the_spf_evaluation_and_the_builder(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.MISSING)
    assert 'hx-post="/ui/domains/spf-build"' in _spf_panel(Browser(dkim_world, "operator"))


def test_without_a_cached_spf_result_the_panel_says_checking_shares_the_lookup_and_polls_with_a_limit(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[str] = []

    class Refresher:
        def request(self, domain: str, _check: object) -> bool:
            started.append(domain)
            return True

    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", Refresher())
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    browser = Browser(dkim_world)
    panel = _spf_panel(browser)
    assert 'data-spf-state="analyzing"' in panel
    assert "Analyzing" in panel
    assert panel.count("hourglass_empty") == 1
    assert 'hx-get="/ui/domains/spf-state?domain=example.org&wait=1"' in panel
    assert 'hx-post="/ui/domains/spf-build"' not in panel
    assert set(started) == {"example.org"}
    last = browser.get(f"/ui/domains/spf-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT}")
    assert last.status_code == HTTPStatus.OK
    assert 'data-spf-state="unknown"' in last.text
    assert "Analyzing" not in last.text
    assert "hourglass_empty" not in last.text
    assert "hx-get" not in last.text.split('id="spf-panel"', 1)[1].split(">", 1)[0]


def test_the_polled_spf_panel_is_a_fragment_for_operators_and_refuses_everything_else(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.MISSING)
    answer = Browser(dkim_world).get("/ui/domains/spf-state?domain=example.org")
    assert answer.status_code == HTTPStatus.OK
    assert answer.text.lstrip().startswith('<div id="spf-panel"')
    assert "<html" not in answer.text
    assert 'hx-post="/ui/domains/spf-build"' in answer.text
    assert Browser(dkim_world, "viewer").get("/ui/domains/spf-state?domain=example.org").status_code == (
        HTTPStatus.FORBIDDEN
    )
    assert Browser(dkim_world).get("/ui/domains/spf-state?domain=other.example").status_code == HTTPStatus.NOT_FOUND
    too_long = f"/ui/domains/spf-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT + 1}"
    assert Browser(dkim_world).get(too_long).status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def _dmarc_cache(
    monkeypatch: pytest.MonkeyPatch, status: CheckStatus, actual: str | None = None, detail: str = ""
) -> None:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    cache.store(DnsReport("example.org", (DnsCheckItem("DMARC", "_dmarc.example.org", status, None, actual, detail),)))


def _dmarc_panel(browser: Browser, path: str = "/ui/domains/example.org") -> str:
    """The DMARC section of the domain page, unescaped."""
    page = html.unescape(browser.get(path).text)
    return page.split('id="dmarc-panel"', 1)[1]


SUGGESTED = "v=DMARC1; p=none; rua=mailto:postmaster@example.org"


def test_the_dmarc_section_follows_the_spf_section_and_suggests_the_record_for_a_missing_one(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.MISSING)
    page = html.unescape(Browser(dkim_world).get("/ui/domains/example.org").text)
    assert page.index('id="spf-panel"') < page.index('id="dmarc-panel"')
    panel = _dmarc_panel(Browser(dkim_world))
    assert 'data-dmarc-state="missing"' in panel
    assert "No DMARC record is published at _dmarc.example.org." in panel
    assert 'id="dmarc-record-name" type="text" readonly value="_dmarc.example.org"' in panel
    textarea = panel.split('<textarea class="ui-input ui-textarea-record u-mono" id="dmarc-record-value"', 1)[1]
    assert " readonly" in textarea.split(">", 1)[0]
    assert textarea.split(">", 1)[1].startswith(SUGGESTED + "</textarea>")
    assert 'data-copy-text="dmarc-record-name"' in panel
    assert 'data-copy-text="dmarc-record-value"' in panel
    assert "data-copy-fallback" in panel
    assert "never publishes DNS" in panel
    assert "data-dmarc-suggestion-disclosure" not in panel


def test_a_correct_dmarc_record_is_shown_and_the_suggestion_waits_behind_a_disclosure(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.CORRECT, "v=DMARC1; p=reject")
    panel = _dmarc_panel(Browser(dkim_world))
    assert 'data-dmarc-state="correct"' in panel
    assert "v=DMARC1; p=reject" in panel.split("data-dmarc-published", 1)[1]
    assert "/ui/domains/dmarc-recheck" in panel
    assert SUGGESTED in panel.split("data-dmarc-suggestion-disclosure", 1)[1]
    assert SUGGESTED not in panel.split("data-dmarc-suggestion-disclosure", 1)[0]


def test_other_txt_data_at_the_dmarc_name_is_a_mismatch_with_the_reason(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.DIVERGENT, "google-site-verification=abc", "no record starts with v=DMARC1")
    panel = _dmarc_panel(Browser(dkim_world))
    assert 'data-dmarc-state="mismatch"' in panel
    assert "no record starts with v=DMARC1" in panel
    assert "google-site-verification=abc" in panel.split("data-dmarc-published", 1)[1]
    assert "Show a replacement record" in panel


def test_a_failed_dmarc_lookup_is_unknown_and_never_correct(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.TIMEOUT)
    panel = _dmarc_panel(Browser(dkim_world))
    assert 'data-dmarc-state="unknown"' in panel
    assert "Correct" not in panel
    assert "Publish a new record only if you know none exists." in panel


def test_a_published_dmarc_text_is_escaped_and_bounded(dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.DIVERGENT, "<script>alert(1)</script>" + "x" * 5000, "malformed entry")
    raw = Browser(dkim_world).get("/ui/domains/example.org").text
    assert "<script>alert(1)</script>" not in raw
    assert "x" * 2100 not in raw


def test_without_a_cached_dmarc_result_the_panel_says_checking_and_polls_with_a_limit(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Refresher:
        def request(self, _domain: str, _check: object) -> bool:
            return True

    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", Refresher())
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    browser = Browser(dkim_world)
    panel = _dmarc_panel(browser)
    assert 'data-dmarc-state="analyzing"' in panel
    assert 'hx-get="/ui/domains/dmarc-state?domain=example.org&wait=1"' in panel
    last = browser.get(f"/ui/domains/dmarc-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT}")
    assert last.status_code == HTTPStatus.OK
    assert 'data-dmarc-state="unknown"' in last.text
    assert "hx-get" not in last.text.split('id="dmarc-panel"', 1)[1].split(">", 1)[0]


def test_the_polled_dmarc_panel_is_a_fragment_for_operators_and_refuses_everything_else(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.MISSING)
    answer = Browser(dkim_world).get("/ui/domains/dmarc-state?domain=example.org")
    assert answer.status_code == HTTPStatus.OK
    assert answer.text.lstrip().startswith('<div id="dmarc-panel"')
    assert "dmarc-record-value" in answer.text
    assert Browser(dkim_world, "viewer").get("/ui/domains/dmarc-state?domain=example.org").status_code == (
        HTTPStatus.FORBIDDEN
    )
    assert Browser(dkim_world).get("/ui/domains/dmarc-state?domain=other.example").status_code == HTTPStatus.NOT_FOUND


def test_an_operator_sees_the_dmarc_suggestion_with_no_write_control_and_a_viewer_gets_no_tab(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.MISSING)
    panel = _dmarc_panel(Browser(dkim_world, "operator"))
    assert SUGGESTED in panel
    assert panel.count("hx-post=") == 1
    assert 'hx-post="/ui/domains/dmarc-recheck"' in panel
    viewer = Browser(dkim_world, "viewer").get("/ui/domains").text
    assert "domain-dmarc" not in viewer
    assert "dmarc-record-value" not in viewer


def test_an_invalid_domain_gets_no_dmarc_suggestion(dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    _dmarc_cache(monkeypatch, CheckStatus.MISSING)

    def refuse(_domain: str) -> str:
        raise ValueError

    monkeypatch.setattr("app.services.dmarc_overview.build_dmarc_record", refuse)
    panel = _dmarc_panel(Browser(dkim_world))
    assert "data-dmarc-no-suggestion" in panel
    assert "dmarc-record-value" not in panel
    assert "v=DMARC1" not in panel


def test_the_dmarc_check_again_action_looks_up_the_managed_domain_and_writes_no_dns(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    seen: list[str] = []

    def check(_actor: object, name: str, _expectations: DnsExpectations) -> DnsReport:
        seen.append(name)
        return DnsReport(name, (DnsCheckItem("DMARC", f"_dmarc.{name}", CheckStatus.MISSING, None, None),))

    monkeypatch.setattr(dkim_world.services.diagnostics, "check_dns", check)
    answer = Browser(dkim_world).post("/ui/domains/dmarc-recheck", domain="EXAMPLE.org")
    assert answer.status_code == HTTPStatus.OK
    assert seen == ["example.org"]
    assert 'data-dmarc-state="missing"' in answer.text
    refused = Browser(dkim_world).post("/ui/domains/dmarc-recheck", domain="other.example")
    assert seen == ["example.org"]
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "not managed by this mail server" in _toast_of(refused)["text"]


def test_the_spf_check_again_action_looks_up_the_managed_domain_on_the_server(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    seen: list[tuple[str, object]] = []

    def check_dns(_actor: object, domain: str, expectations: DnsExpectations) -> DnsReport:
        seen.append((domain, expectations))
        return DnsReport(domain, (DnsCheckItem("SPF", domain, CheckStatus.MISSING, None, None),))

    monkeypatch.setattr(dkim_world.services.diagnostics, "check_dns", check_dns)
    answer = Browser(dkim_world).post("/ui/domains/spf-recheck", domain="EXAMPLE.org", spf="forged")
    assert answer.status_code == HTTPStatus.OK
    [(domain, expectations)] = seen
    assert domain == "example.org"
    assert expectations.spf is None
    assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["title"] == "SPF check"
    assert 'data-spf-state="missing"' in answer.text
    assert cache.get("example.org") is not None


def test_the_spf_check_again_action_refuses_a_domain_the_server_does_not_manage(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(dkim_world.services.diagnostics, "check_dns", lambda *_args: calls.append("lookup"))
    answer = Browser(dkim_world).post("/ui/domains/spf-recheck", domain="other.example")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "not managed by this mail server" in _toast_of(answer)["text"]
    assert calls == []


def test_the_spf_builder_composes_a_record_for_the_chosen_domain_and_refuses_bad_input(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spf_cache(monkeypatch, CheckStatus.MISSING)
    browser = Browser(dkim_world)
    built = browser.post(
        "/ui/domains/spf-build",
        domain="example.org",
        use_mx="1",
        includes="spf.Example.net",
        addresses="192.0.2.0/24",
        policy="-all",
    )
    assert built.status_code == HTTPStatus.OK
    assert "v=spf1 mx include:spf.example.net ip4:192.0.2.0/24 -all" in html.unescape(built.text)
    assert "data-spf-built" in built.text
    refused = browser.post("/ui/domains/spf-build", domain="example.org", includes="bad host!", policy="-all")
    assert refused.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "data-spf-built" not in refused.text


FAILING_ITEM = 3
REGEX_ALIAS = r"^help\..*@example\.org$"
CASCADE_KEYS = {
    "domain.example.org.exists",
    "mailbox.anna@example.org.exists",
    "mailbox.bert@example.org.exists",
    "alias.info@example.org.targets",
    "alias.@example.org.targets",
}


def _cascade_world() -> ApiWorld:
    world = build_world(
        mailboxes={"anna@example.org": None, "bert@example.org": None, "zed@beta.org": None},
        users={"viewer": Role.READ_ONLY, "operator": Role.OPERATOR},
    )
    aliases = world.adapter.state.aliases
    aliases[("address", "info@example.org")] = ["anna@example.org"]
    aliases[("catch_all", "@example.org")] = ["bert@example.org"]
    aliases[("regex", REGEX_ALIAS)] = ["anna@example.org"]
    aliases[("address", "fwd@beta.org")] = ["anna@example.org"]
    world.services.drift.refresh_snapshot()
    return world


def _remove(browser: Browser, domain: str = "example.org", confirm: str | None = None) -> object:
    return browser.post("/ui/domains/remove", domain=domain, confirm_domain=domain if confirm is None else confirm)


def test_the_removal_dialog_names_the_objects_that_go_with_the_domain() -> None:
    page = Browser(_cascade_world()).get("/ui/domains").text
    assert "<strong>2 mailboxes</strong> and <strong>2 aliases</strong>" in page
    assert "The review shows whether apply deletes or retains mailbox data" in page
    assert "cannot be undone after apply" not in page
    assert 'name="confirm_domain"' in page and "ui-notification-warning" not in page
    assert REGEX_ALIAS in page and "fwd@beta.org" in page
    assert "remove-domain-dialog" not in Browser(_cascade_world(), "viewer").get("/ui/domains").text


@pytest.mark.parametrize("who", ["root", "operator"])
def test_removing_a_domain_stages_it_with_all_its_mailboxes_and_aliases_in_one_step(who: str) -> None:
    world = _cascade_world()
    answer = _remove(Browser(world, who), confirm="EXAMPLE.ORG")
    assert answer.status_code == HTTPStatus.OK
    assert set(_keys(world)) == CASCADE_KEYS
    rows = world.rows("SELECT logical_key, new_value FROM change_items")
    values = {row["logical_key"]: row["new_value"] for row in rows}
    assert {value for key, value in values.items() if key.startswith(("mailbox.", "domain."))} == {"false"}
    assert {values["alias.info@example.org.targets"], values["alias.@example.org.targets"]} == {"[]"}
    text = json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"]
    assert text.startswith("Removal of example.org staged: 2 mailboxes, 2 aliases. Mail data is handled in the review")
    assert REGEX_ALIAS in text and "fwd@beta.org" in text
    [event] = world.rows("SELECT action, result, target FROM audit_log WHERE action = 'changeset.stage_domain_removal'")
    assert (event["result"], event["target"]) == ("success", "example.org")


@pytest.mark.parametrize(
    ("who", "domain", "confirm", "status"),
    [
        ("root", "example.org", "exampl.org", HTTPStatus.UNPROCESSABLE_ENTITY),
        ("root", "example.org", "", HTTPStatus.UNPROCESSABLE_ENTITY),
        ("root", "nowhere.example", "nowhere.example", HTTPStatus.UNPROCESSABLE_ENTITY),
        ("viewer", "example.org", "example.org", HTTPStatus.UNPROCESSABLE_ENTITY),
    ],
)
def test_a_domain_removal_stages_nothing_without_confirmation_a_real_domain_or_permission(
    who: str, domain: str, confirm: str, status: HTTPStatus
) -> None:
    world = _cascade_world()
    answer = _remove(Browser(world, who), domain, confirm)
    assert answer.status_code == status
    assert _keys(world) == []


def test_the_confirmation_mismatch_names_the_field() -> None:
    answer = _remove(Browser(_cascade_world()), confirm="other.example")
    assert 'data-field="confirm_domain"' in answer.text


def test_a_failure_part_way_through_the_cascade_stages_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    world = _cascade_world()
    original, calls = ChangeSetRepository.add_item, []

    def failing(repository: ChangeSetRepository, *args: Any) -> int:
        calls.append(args)
        if len(calls) == FAILING_ITEM:
            raise StagingError("invalid_value", "simulated failure")
        return original(repository, *args)

    monkeypatch.setattr(ChangeSetRepository, "add_item", failing)
    answer = _remove(Browser(world))
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert len(calls) == FAILING_ITEM
    assert _keys(world) == []


def test_the_cascade_discards_staged_changes_of_the_domain_instead_of_leaving_them_dangling() -> None:
    world = _cascade_world()
    browser = Browser(world)
    assert (
        browser.post("/ui/mailboxes/create", address="carl@example.org", password=CREDENTIAL).status_code
        == HTTPStatus.OK
    )
    assert browser.post("/ui/mailboxes/quota", address="anna@example.org", quota_mib="5").status_code == HTTPStatus.OK
    staged = browser.post("/ui/aliases/set", source="sales@example.org", kind="address", targets="anna@example.org")
    assert staged.status_code == HTTPStatus.OK
    assert _remove(browser).status_code == HTTPStatus.OK
    assert set(_keys(world)) == CASCADE_KEYS


def test_a_domain_removal_without_its_objects_in_the_change_set_is_still_refused() -> None:
    world = _cascade_world()
    actor = world.services.auth.login("root", LOGIN).principal.actor
    change_set = world.services.staging.create_change_set(actor)
    with pytest.raises(StagingError) as refused:
        world.services.staging.stage_change(actor, change_set.id, "domain.example.org.exists", False)
    assert refused.value.code == "domain_has_dependents"


_TAB_PATHS = {
    "status": "/ui/domains/status-state?domain=example.org",
    "dkim": "/ui/domains/dkim-state?domain=example.org",
    "spf": "/ui/domains/spf-state?domain=example.org",
    "dmarc": "/ui/domains/dmarc-state?domain=example.org",
}


def _open_button(page: str) -> str:
    start = page.rindex("<button", 0, page.index('id="domain-add-open"'))
    return page[start : page.index(">", start)]


_MIXED_WORDS = ("Not supported", "Unreadable", "No managed domain yet", "Domain list", "Not ready to save")


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_domains_pages_show_the_shared_notice_when_the_dms_is_not_connected(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = build_world(mailboxes={"postmaster@example.org": None})
    reason, title, badge = _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    for path, notice_id in (("/ui/domains", "domains"), ("/ui/domains/example.org", "domain-edit")):
        page = browser.get(path).text
        notice = page[page.index(f'id="{notice_id}-connection-notice"') :].split("</div>")[0]
        assert f'aria-label="{title}"' in notice
        assert f"<span>{badge}</span>" in notice
        assert html.escape(reason, quote=False) in notice
        assert 'href="/ui/system?tab=services"' in notice
        if notice_id == "domains":
            assert "example.org" not in page
        for word in _MIXED_WORDS:
            assert word not in page


def test_the_domains_notice_keeps_the_setup_call_to_action_off_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    world = build_world(mailboxes={"postmaster@example.org": None})
    signal = connection(ReadinessFacts(setup_offered=True, adapter_selected=True, dms_reachable=False))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    notice = Browser(world).get("/ui/domains").text.split('id="domains-connection-notice"', 1)[1].split("</div>")[0]
    assert "Start setup" not in notice
    assert signal.next_step not in notice
    assert "/ui/system?tab=services" not in notice


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_create_domain_is_disabled_with_the_reason_and_the_server_refuses_a_post(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = build_world(mailboxes={"postmaster@example.org": None})
    reason, _title, _badge = _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    page = browser.get("/ui/domains").text
    button = _open_button(page)
    assert "disabled" in button
    assert 'aria-describedby="domains-connection-notice"' in button
    assert "Create domain</button>" in page
    answer = browser.post("/ui/domains/add", domain="new.example", password=CREDENTIAL)
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    toast = json.loads(answer.headers["HX-Trigger"])["dms-toast"]
    assert toast["kind"] == "error"
    assert toast["text"] == f"{reason} Nothing was staged."
    assert _keys(world) == []
    removal = browser.post("/ui/domains/remove", domain="example.org", confirm_domain="example.org")
    assert removal.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _keys(world) == []
    assert reason


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_domain_checks_and_the_key_generator_refuse_without_a_connection(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reason, _title, _badge = _without_connection(dkim_world, monkeypatch, case)
    browser = Browser(dkim_world)
    for path, fields in (
        ("/ui/domains/dkim-generate", {"domain": "example.org", "selector": "mail"}),
        ("/ui/domains/status-recheck", {"domain": "example.org"}),
        ("/ui/domains/dkim-recheck", {"domain": "example.org"}),
        ("/ui/domains/spf-recheck", {"domain": "example.org"}),
        ("/ui/domains/dmarc-recheck", {"domain": "example.org"}),
        ("/ui/domains/dns-refresh", {"domain": "example.org"}),
    ):
        answer = browser.post(path, **fields)
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, path
        assert _toast_of(answer)["text"] == f"{reason} Nothing was staged.", path
    assert not _staging(dkim_world).exists()


@pytest.mark.parametrize("tab", _TAB_PATHS)
@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_polled_tab_panels_show_the_notice_without_a_connection(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch, tab: str, case: str
) -> None:
    reason, title, badge = _without_connection(dkim_world, monkeypatch, case)
    answer = Browser(dkim_world).get(_TAB_PATHS[tab], **{"HX-Request": "true"})
    assert answer.status_code == HTTPStatus.OK
    assert f'id="{tab}-connection-notice"' in answer.text
    assert f'aria-label="{title}"' in answer.text
    assert f"<span>{badge}</span>" in answer.text
    assert html.escape(reason, quote=False) in answer.text
    assert "hx-get" not in answer.text.split(f'id="{tab}-panel"', 1)[1].split(">", 1)[0]


def test_a_connected_dms_shows_the_domains_page_without_a_notice_and_with_the_create_button_enabled() -> None:
    page = Browser(build_world(mailboxes={"postmaster@example.org": None})).get("/ui/domains").text
    assert "connection-notice" not in page
    button = _open_button(page)
    assert "disabled" not in button
    assert "aria-describedby" not in button
    assert "example.org" in page


def test_a_read_only_user_sees_the_notice_and_no_write_control_without_a_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world(mailboxes={"postmaster@example.org": None}, users={"viewer": Role.READ_ONLY})
    _without_connection(world, monkeypatch, "not_connected")
    page = Browser(world, "viewer").get("/ui/domains").text
    assert 'id="domains-connection-notice"' in page
    assert "domain-add-open" not in page
    assert "dkim-connection-notice" not in page


def _alias_button(page: str) -> str:
    start = page.rindex("<button", 0, page.index("Create alias</button>"))
    return page[start : page.index(">", start)]


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_aliases_page_shows_the_shared_notice_and_disables_create_when_the_dms_is_not_connected(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = build_world(mailboxes={"anna@example.org": None})
    world.adapter.state.aliases[("address", "info@example.org")] = ["anna@example.org"]
    world.services.drift.refresh_snapshot()
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = Browser(world).get("/ui/aliases").text
    notice = page[page.index('id="aliases-connection-notice"') :].split("</div>")[0]
    assert f'aria-label="{title}"' in notice
    assert f"<span>{badge}</span>" in notice
    assert html.escape(reason, quote=False) in notice
    assert 'href="/ui/system?tab=services"' in notice
    button = _alias_button(page)
    assert "disabled" in button
    assert 'aria-describedby="aliases-connection-notice"' in button
    assert "info@example.org" not in page
    assert "Stage removal" not in page
    for word in ("Not supported", "Unreadable", "Alias list", "Not ready to save"):
        assert word not in page


def test_the_aliases_notice_offers_the_setup_link_and_the_read_only_view_has_no_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = build_world(
        mailboxes={"anna@example.org": None}, users={"operator": Role.OPERATOR, "viewer": Role.READ_ONLY}
    )
    signal = connection(ReadinessFacts(setup_offered=True, adapter_selected=True, dms_reachable=False))
    monkeypatch.setattr(world.services, "dms_connection", lambda: signal)
    page = Browser(world).get("/ui/aliases").text
    assert "Start setup" not in page.split('id="aliases-connection-notice"', 1)[1].split("</div>")[0]
    viewer = Browser(world, "viewer").get("/ui/aliases").text
    assert "aliases-connection-notice" in viewer
    assert "Create alias" not in viewer


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_alias_create_page_shows_the_notice_and_no_form_when_the_dms_is_not_connected(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = build_world(mailboxes={"anna@example.org": None})
    reason, title, badge = _without_connection(world, monkeypatch, case)
    page = Browser(world).get("/ui/aliases/new").text
    notice = page[page.index('id="alias-connection-notice"') :].split("</div>")[0]
    assert f'aria-label="{title}"' in notice
    assert f"<span>{badge}</span>" in notice
    assert html.escape(reason, quote=False) in notice
    assert 'id="alias-create"' not in page
    for word in ("Domain list", "No managed domain", "Not supported", "Not ready to save"):
        assert word not in page
    assert 'href="/ui/aliases"' in page


@pytest.mark.parametrize("case", NOT_CONNECTED_CASES)
def test_the_server_refuses_alias_posts_when_the_dms_is_not_connected(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    world = build_world(mailboxes={"anna@example.org": None})
    reason, _title, _badge = _without_connection(world, monkeypatch, case)
    browser = Browser(world)
    for path, fields in (
        ("/ui/aliases/set", {"kind": "address", "source": "info@example.org", "targets": "anna@example.org"}),
        ("/ui/aliases/set", {"kind": "bogus", "source": "x", "targets": " "}),
        ("/ui/aliases/remove", {"kind": "address", "source": "info@example.org"}),
    ):
        answer = browser.post(path, **fields)
        assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
        assert json.loads(answer.headers["HX-Trigger"])["dms-toast"]["text"] == f"{reason} Nothing was staged."
    assert _keys(world) == []


def test_the_aliases_page_is_unchanged_with_a_connected_dms(world: ApiWorld) -> None:
    world.adapter.state.aliases[("address", "info@example.org")] = ["anna@example.org"]
    world.services.drift.refresh_snapshot()
    page = Browser(world).get("/ui/aliases").text
    assert "info@example.org" in page
    assert 'href="/ui/aliases/new"' in page
    assert "connection-notice" not in page
    assert "Stage removal" in page


def test_missing_domain_offers_the_prerequisite_before_alias_creation() -> None:
    browser = Browser(build_world(mailboxes={}))
    listed = browser.get("/ui/aliases").text
    assert 'href="/ui/domains"' in listed
    assert "Create a domain first" in listed
    create = browser.get("/ui/aliases/new").text
    assert "Create alias" in create
    assert 'id="alias-create"' not in create
    assert "Create a domain first" in create


@pytest.mark.parametrize(
    ("error", "label"),
    [
        (NotSupportedError(None, "no integration path"), "Not supported"),
        (DmsUnavailableError("unavailable", "down"), "Unavailable"),
    ],
)
def test_domain_list_badges_a_dkim_key_that_is_not_supported_or_unavailable(
    monkeypatch: pytest.MonkeyPatch, error: Exception, label: str
) -> None:
    world = _many_domains(1)

    def refuse(_actor, _domain):
        raise error

    monkeypatch.setattr(world.services.views, "dkim_status", refuse)
    page = Browser(world).get("/ui/domains").text
    assert "data-dkim-problem" in page
    assert label in page[page.index("data-dkim-problem") :]


def _install_productive_key(world: ApiWorld, marker: bytes = b"PRODUCTIVE-KEY-MATERIAL") -> Path:
    assert world.services.dkim_config_dir is not None
    key = world.services.dkim_config_dir / "rspamd" / "dkim" / "example.org-mail.private"
    key.write_bytes(marker)
    key.chmod(0)
    return key


def test_an_existing_productive_dkim_key_offers_reuse_or_a_new_key(dkim_world: ApiWorld) -> None:
    key = _install_productive_key(dkim_world)
    body = Browser(dkim_world).get("/ui/domains/example.org").text
    assert 'hx-post="/ui/domains/dkim-reuse"' in body
    assert 'hx-post="/ui/domains/dkim-regenerate"' in body
    answer = Browser(dkim_world).post("/ui/domains/dkim-reuse", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.OK
    assert key.stat().st_mode & 0o777 == 0
    assert not _staging(dkim_world).exists()
    audit = dkim_world.rows("SELECT result, target FROM audit_log WHERE action = 'dkim.reuse'")
    assert audit == [{"result": "success", "target": "mail._domainkey.example.org"}]


@pytest.mark.parametrize("name", ["operator", "viewer"])
def test_reusing_a_dkim_key_needs_settings_manage(dkim_world: ApiWorld, name: str) -> None:
    _install_productive_key(dkim_world)
    browser = Browser(dkim_world, name)
    answer = browser.client.get("/ui/domains/example.org", follow_redirects=False)
    assert answer.status_code == (HTTPStatus.SEE_OTHER if name == "viewer" else HTTPStatus.OK)
    assert "dkim-reuse" not in answer.text
    answer = browser.post("/ui/domains/dkim-reuse", domain="example.org", selector="mail")
    assert answer.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert _toast_of(answer)["title"] == "Not authorized"
    audit = dkim_world.rows("SELECT result FROM audit_log WHERE action = 'dkim.reuse'")
    assert [row["result"] for row in audit] == ["denied"]


def test_the_dkim_reuse_choice_shows_no_key_material(dkim_world: ApiWorld) -> None:
    _install_productive_key(dkim_world, b"-----BEGIN PRIVATE KEY-----SECRET")
    browser = Browser(dkim_world)
    pages = [
        browser.get("/ui/domains/example.org").text,
        browser.post("/ui/domains/dkim-reuse", domain="example.org", selector="mail").text,
    ]
    for page in pages:
        assert "SECRET" not in page
        assert "PRIVATE KEY" not in page


def test_the_overview_has_no_tabs_and_links_each_dms_domain_to_its_edit_page(dkim_world: ApiWorld) -> None:
    page = Browser(dkim_world).get("/ui/domains").text
    assert 'role="tablist"' not in page
    assert 'id="dkim-panel"' not in page
    assert 'href="/ui/domains/example.org"' in page
    assert 'aria-label="Edit domain example.org (DKIM, SPF, DMARC)"' in page
    viewer = Browser(dkim_world, "viewer").get("/ui/domains").text
    assert "/ui/domains/example.org" not in viewer


def test_the_edit_page_is_for_operators_only_and_static_panel_paths_still_win(dkim_world: ApiWorld) -> None:
    refused = Browser(dkim_world, "viewer").client.get("/ui/domains/example.org", follow_redirects=False)
    assert refused.status_code == HTTPStatus.SEE_OTHER
    assert refused.headers["location"] == "/ui/domains"
    browser = Browser(dkim_world)
    panel = browser.get("/ui/domains/dkim-state?domain=example.org")
    assert panel.status_code == HTTPStatus.OK
    assert 'id="dkim-panel"' in panel.text
    assert "<h1>" not in panel.text
    assert browser.get("/ui/domains/Example.ORG").status_code == HTTPStatus.OK
    assert browser.get("/ui/domains/other.example").status_code == HTTPStatus.NOT_FOUND


def test_the_edit_page_holds_dkim_spf_and_dmarc_in_that_order(dkim_world: ApiWorld) -> None:
    page = Browser(dkim_world).get("/ui/domains/example.org").text
    _in_order(page, 'id="dkim-panel"', 'id="spf-panel"', 'id="dmarc-panel"')
    assert 'role="tablist"' not in page


def test_the_edit_page_renders_four_panels_in_the_order_status_dkim_spf_dmarc(dkim_world: ApiWorld) -> None:
    page = Browser(dkim_world).get("/ui/domains/example.org").text
    order = ('id="status-panel"', 'id="dkim-panel"', 'id="spf-panel"', 'id="dmarc-panel"')
    _in_order(page, *order)
    assert page.count('class="panel"') == len(order)


def test_the_status_panel_shows_unknown_for_an_unread_state_and_never_correct_without_a_reading(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    page = html.unescape(Browser(dkim_world).get("/ui/domains/example.org").text)
    panel = page.split('id="status-panel"', 1)[1].split('id="dkim-panel"', 1)[0]
    assert 'data-status-state="unknown"' in panel
    assert panel.count("ui-status-neutral") > panel.count("data-status-row") - 1
    assert "Correct" not in panel
    assert "Not checked yet" in panel
    assert 'hx-post="/ui/domains/status-recheck"' in panel


def test_the_status_panel_reports_the_cached_readings_and_the_age_of_the_check(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = DnsStatusCache()
    monkeypatch.setattr(domains, "DNS_CACHE", cache)
    cache.store(
        DnsReport("example.org", (DnsCheckItem("DMARC", "_dmarc.example.org", CheckStatus.MISSING, None, None),))
    )
    panel = html.unescape(Browser(dkim_world).get("/ui/domains/status-state?domain=example.org").text)
    assert 'data-status-state="mismatch"' in panel
    row = panel.split('data-status-row="dmarc"', 1)[1].split("</dd>", 1)[0]
    assert "ui-status-danger" in row
    assert "Missing" in row
    assert "less than a minute ago" in panel


def test_the_status_panel_polls_with_a_limit_while_the_lookup_is_pending(
    dkim_world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Refresher:
        def request(self, _domain: str, _check: object) -> bool:
            return True

    monkeypatch.setattr(domains, "DNS_CACHE", DnsStatusCache())
    monkeypatch.setattr(domains, "DNS_REFRESHER", Refresher())
    _as_connected_real_adapter(monkeypatch, dkim_world.adapter)
    browser = Browser(dkim_world)
    page = browser.get("/ui/domains/example.org").text
    assert 'hx-get="/ui/domains/status-state?domain=example.org&amp;wait=1"' in page
    last = browser.get(f"/ui/domains/status-state?domain=example.org&wait={domains.MAX_LOOKUP_WAIT}")
    assert 'data-status-state="unknown"' in last.text
    assert "hx-get" not in last.text.split('id="status-panel"', 1)[1].split(">", 1)[0]
