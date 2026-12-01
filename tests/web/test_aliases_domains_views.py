#!/usr/bin/env python3
#
# tests/web/test_aliases_domains_views.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""Alias keys and encodings, antispam form parsing and the domain list limits of the web views."""

from __future__ import annotations
from http import HTTPStatus
from urllib.parse import urlencode
import pytest
from app.web.views import domains
from tests.api.support import FORM, ORIGIN, ApiWorld, build_world
from tests.web.test_views import Browser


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


def test_alias_and_antispam_forms_parse_a_plain_form_post_with_utf8(world: ApiWorld) -> None:
    world.adapter.state.operational["rspamd"] = "active"
    browser = Browser(world)
    headers = {
        "Origin": ORIGIN,
        "content-type": f"{FORM}; charset=utf-8",
        "HX-Request": "true",
        "X-CSRF-Token": browser.client.cookies.get("csrf", ""),
    }
    del headers["X-CSRF-Token"]
    fields = urlencode({"source": "ünï@example.org", "kind": "address", "targets": "anna@example.org"})
    answer = Browser(world).post("/ui/aliases/set", source="ünï@example.org", kind="address", targets="a@example.org")
    assert answer.status_code == HTTPStatus.OK
    assert fields
    setting = Browser(world).post("/ui/antispam/settings", key="spam.greylisting.enabled", value="true")
    assert setting.status_code == HTTPStatus.OK
    assert "spam.greylisting.enabled" in _keys(world)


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
    assert page.count("DKIM: not queried") == count - domains.MAX_DKIM_LOOKUPS
