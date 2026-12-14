#!/usr/bin/env python3
#
# tests/web/test_readiness.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""The first-start dialog and the Setup entry replace the readiness banner."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters.incompatible import IncompatibleDmsAdapter
from app.adapters.v17.adapter import LOG_ACCESS_REASON
from app.auth.roles import Role
from app.container import ServiceParts
from app.services.actual_snapshot import ActualSnapshotStore, ReadState, Snapshot
from app.services.actual_state import ActualState
from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsExpectations, DnsReport
from app.services.dms_connection import observe_connection
from app.services.dms_views import CapabilityStatus, NotSupportedError, ResourceUnreadableError
from app.services.dns_status import DnsStatusCache
from app.services.onboarding_activation import ActivationState, ActivationStatus
from app.services.ports import Actor
from app.services.readiness import PARTIAL_READ_REASON, ConnectionState, ReadinessFacts, connection
from app.services.staging import DMS_NOT_CONNECTED, StagingError
from app.web import readiness as web_readiness
from app.web.support import attempt, read_view
from tests.api.support import ORIGIN, ApiWorld, build_world
from tests.web.test_onboarding import attach
from tests.web.test_views import Browser

PAGE = "/ui/domains"
PROMPT = 'id="setup-prompt"'
SETUP_ENTRY = 'href="/ui/setup"'
NO_BANNER = ("readiness-banner", "readiness-title", "data-readiness", "data-dms-stage")


@pytest.fixture
def world() -> ApiWorld:
    return build_world(mailboxes={"anna@example.org": 1048576}, users={"operator": Role.OPERATOR})


def nav_of(page: str) -> str:
    return page[page.index('<nav class="app-nav"') : page.index("</nav>")]


@pytest.mark.parametrize("path", [PAGE, "/ui/changes", "/ui/dashboard"])
def test_a_fresh_installation_asks_for_the_setup_on_every_page_without_a_banner(world: ApiWorld, path: str) -> None:
    attach(world, "fresh")
    page = Browser(world).get(path).text
    assert PROMPT in page
    assert "New setup detected" in page
    assert "Do you want to start the setup wizard now?" in page
    assert ">Yes</a>" in page
    assert ">No</button>" in page
    assert "ask me again</button>" in page
    assert 'href="/ui/setup" data-setup-prompt-yes' in page
    dialog = page[page.index(PROMPT) : page.index("</dialog>", page.index(PROMPT))]
    assert 'aria-describedby="setup-prompt-question"' in dialog
    assert dialog.count('id="setup-prompt-question"') == 1
    assert page.count('id="setup-prompt-question"') == 1
    assert 'data-dialog-close aria-label="Close dialog"' in dialog
    assert re.search(r'setup-prompt\.js" data-session="[0-9a-f]{16}"', page)
    assert SETUP_ENTRY in nav_of(page)
    assert not [marker for marker in NO_BANNER if marker in page]


def test_the_setup_page_has_the_entry_but_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    page = Browser(world).get("/ui/setup").text
    assert PROMPT not in page
    assert 'aria-current="page"' in nav_of(page).split(SETUP_ENTRY)[1].split("</a>")[0]


def test_an_existing_installation_gets_no_dialog_no_entry_and_no_banner(world: ApiWorld) -> None:
    attach(world, "existing")
    for path in (PAGE, "/ui/dashboard"):
        page = Browser(world).get(path).text
        assert PROMPT not in page
        assert SETUP_ENTRY not in nav_of(page)
        assert not [marker for marker in NO_BANNER if marker in page]


def test_a_user_who_may_not_run_the_setup_is_not_asked(world: ApiWorld) -> None:
    attach(world, "fresh")
    page = Browser(world, "operator").get(PAGE).text
    assert PROMPT not in page
    assert SETUP_ENTRY not in nav_of(page)


def test_the_missing_dms_state_stays_on_the_dashboard_of_an_existing_installation(world: ApiWorld) -> None:
    attach(world, "existing")
    page = Browser(world).get("/ui/dashboard").text
    assert "data-overview-state" in page
    assert "DMS could not be read" not in Browser(world).get(PAGE).text


def test_the_dashboard_notice_links_to_the_setup_while_it_is_offered_and_to_the_services_otherwise(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = ReadinessFacts(version_confirmed=False, version_lock="check_failed")
    for offered, href in ((True, "/ui/setup"), (False, "/ui/system?tab=services")):
        signal = connection(replace(facts, setup_offered=offered))
        monkeypatch.setattr(world.services, "dms_connection", lambda signal=signal: signal)
        page = Browser(world).get("/ui/dashboard").text
        assert signal.reason in page
        assert signal.next_step in page
        if offered:
            button = r'<a class="ui-button ui-button-primary" href="/ui/setup">.*?play_circle.*?Start setup</a>'
            assert re.search(button, page, re.DOTALL)
        else:
            assert f'href="{href}">{signal.next_step}</a>' in page
            assert "Start setup" not in page
        assert "data-card=" not in page


def test_the_readiness_facts_read_the_environment_the_app_was_created_with(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = {"DMS_MANAGER_DMS_CONFIG_DIR": "/created-with"}
    seen: list[object] = []
    monkeypatch.setattr(web_readiness, "directories", lambda given: seen.append(given) or (Path("/nowhere"),) * 3)
    world.app.state.environ = environment
    Browser(world).get("/ui/dashboard")
    assert seen
    assert all(given is environment for given in seen)


def test_an_htmx_fragment_without_the_shell_carries_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    answer = Browser(world).get(PAGE, **{"HX-Request": "true", "HX-Target": "view-body"})
    assert answer.status_code == HTTPStatus.OK
    assert PROMPT not in answer.text


def test_the_login_page_has_no_dialog(world: ApiWorld) -> None:
    attach(world, "fresh")
    assert PROMPT not in TestClient(world.app, base_url=ORIGIN).get("/ui/login").text


class _Diagnostics:
    def __init__(self) -> None:
        self.calls: list[tuple[str, DnsExpectations]] = []

    def check_dns(self, _actor: object, domain: str, expectations: DnsExpectations) -> DnsReport:
        self.calls.append((domain, expectations))
        return DnsReport(domain, ())


def _ctx(
    *, operate: bool = True, diagnostics: object | None = None, managed_dir: Path | None = None
) -> SimpleNamespace:
    services = SimpleNamespace(
        diagnostics=diagnostics,
        dkim_managed_dir=managed_dir,
        views=SimpleNamespace(
            dkim_status=lambda _actor, _domain: SimpleNamespace(data=SimpleNamespace(selector="mail"))
        ),
    )
    return SimpleNamespace(simulated=False, access=SimpleNamespace(operate=operate), services=services, actor="a")


@pytest.fixture
def dns_state(monkeypatch: pytest.MonkeyPatch) -> tuple[DnsStatusCache, list[str]]:
    cache = DnsStatusCache()
    started: list[str] = []

    class Refresher:
        def request(self, domain: str, _check: object) -> bool:
            started.append(domain)
            return True

    monkeypatch.setattr(web_readiness, "DNS_CACHE", cache)
    monkeypatch.setattr(web_readiness, "DNS_REFRESHER", Refresher())
    return cache, started


def _stored(cache: DnsStatusCache, *, dkim_expected: str | None = "v=DKIM1; p=KEY", **statuses: CheckStatus) -> None:
    base = {
        "MX": CheckStatus.CORRECT,
        "SPF": CheckStatus.CORRECT,
        "DKIM": CheckStatus.CORRECT,
        "DMARC": CheckStatus.CORRECT,
    }
    base |= {name.upper(): status for name, status in statuses.items()}
    items = tuple(
        DnsCheckItem(
            record,
            "example.org",
            status,
            dkim_expected if record == "DKIM" else None,
            "10 mail.example.org" if record == "MX" else None,
        )
        for record, status in base.items()
    )
    cache.store(DnsReport("example.org", items))


def test_correct_cached_records_make_the_dns_fact_pass(dns_state: tuple[DnsStatusCache, list[str]]) -> None:
    cache, started = dns_state
    _stored(cache)
    assert web_readiness.dns_fact(_ctx(), "example.org", "mail.example.org") == (True, "")
    assert started == []


def test_a_published_dkim_key_without_a_local_key_never_passes_the_dns_fact(
    dns_state: tuple[DnsStatusCache, list[str]],
) -> None:
    cache, _ = dns_state
    _stored(cache, dkim_expected=None)
    assert web_readiness.dns_fact(_ctx(), "example.org", "mail.example.org") == (
        None,
        "DKIM: no local key to compare",
    )
    _stored(cache, dkim_expected=None, dmarc=CheckStatus.TIMEOUT)
    assert web_readiness.dns_fact(_ctx(), "example.org", "mail.example.org") == (
        None,
        "DMARC could not be looked up; DKIM: no local key to compare",
    )


def test_a_missing_record_is_named_in_the_dns_fact(dns_state: tuple[DnsStatusCache, list[str]]) -> None:
    cache, _ = dns_state
    _stored(cache, dmarc=CheckStatus.MISSING)
    assert web_readiness.dns_fact(_ctx(), "example.org", "mail.example.org") == (False, "DMARC missing")


def test_failed_lookups_and_an_empty_cache_stay_unknown_and_start_one_background_lookup(
    dns_state: tuple[DnsStatusCache, list[str]],
) -> None:
    cache, started = dns_state
    _stored(cache, spf=CheckStatus.TIMEOUT)
    assert web_readiness.dns_fact(_ctx(), "example.org", "mail.example.org")[0] is None
    assert started == []
    empty = web_readiness.dns_fact(_ctx(), "other.org", "mail.other.org")
    assert empty[0] is None
    assert started == ["other.org"]
    web_readiness.dns_fact(_ctx(operate=False), "third.org", "mail.third.org")
    assert started == ["other.org"]


def test_the_background_lookup_expects_the_mail_host_and_the_dkim_selector() -> None:
    diagnostics = _Diagnostics()
    web_readiness.dns_lookup(_ctx(diagnostics=diagnostics), "example.org", "mail.example.org")
    [(domain, expectations)] = diagnostics.calls
    assert domain == "example.org"
    assert expectations.mx_hosts == ("mail.example.org",)
    assert expectations.dkim_selector == "mail"
    assert expectations.dkim_record is None


def test_the_background_lookup_compares_dkim_with_the_staged_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[Path, str, str]] = []

    def staged(root: Path, domain: str, selector: str) -> SimpleNamespace:
        seen.append((root, domain, selector))
        return SimpleNamespace(record_value="v=DKIM1; p=KEY")

    monkeypatch.setattr(web_readiness, "staged_record", staged)
    diagnostics = _Diagnostics()
    web_readiness.dns_lookup(_ctx(diagnostics=diagnostics, managed_dir=tmp_path), "example.org", "mail.example.org")
    assert seen == [(tmp_path, "example.org", "mail")]
    assert diagnostics.calls[0][1].dkim_record == "v=DKIM1; p=KEY"


def test_a_verified_activation_never_turns_a_current_outage_or_version_lock_into_a_pass() -> None:
    status = ActivationStatus(
        state=ActivationState.VERIFIED,
        restart_required=False,
        operation="",
        previous_saved=False,
        previous_sha256=None,
        artifact_sha256=None,
        mismatches=(),
        unknown=(),
        message="",
    )
    ctx = SimpleNamespace(
        simulated=False,
        access=SimpleNamespace(operate=False),
        principal="p",
        services=SimpleNamespace(activation=SimpleNamespace(status=lambda _principal: status)),
    )
    current = ReadinessFacts(dms_reachable=False, version_confirmed=False)
    folded = web_readiness.with_activation(ctx, current)
    assert folded.dms_reachable is False
    assert folded.version_confirmed is False
    assert folded.activation == ActivationState.VERIFIED.value


class _RealAdapter:
    """A non-simulated adapter that answers only its cached version lock; any other call fails the test."""

    simulated = False

    def __init__(self, lock: tuple[str, str] | None) -> None:
        self.lock = lock
        self.reads = 0

    def version_lock_reason(self) -> str | None:
        self.reads += 1
        return None if self.lock is None else self.lock[1]

    def version_lock_state(self) -> str | None:
        return None if self.lock is None else self.lock[0]


def _snapshot(*, complete: bool | None, read_ok: bool = False) -> ActualSnapshotStore:
    if complete is None:
        return ActualSnapshotStore()
    now = datetime.now(UTC)
    reads = {("list-mailboxes", ""): ReadState(now, True)} if read_ok else {}
    return ActualSnapshotStore(_snapshot=Snapshot(now, ActualState(now, {}, False, complete), {}, None, reads))


@pytest.mark.parametrize(
    ("lock", "complete", "state"),
    [
        (None, True, ConnectionState.CONNECTED),
        (None, None, ConnectionState.PENDING),
        (None, False, ConnectionState.NOT_CONNECTED),
        (("checking", "still being checked"), None, ConnectionState.VERSION_CHECKING),
        (("behavior_mismatch", "does not behave"), False, ConnectionState.VERSION_NOT_CONFIRMED),
        (("unreachable", "probes failed"), False, ConnectionState.NOT_CONNECTED),
    ],
)
def test_the_connection_signal_reads_the_cached_lock_and_snapshot_without_asking_dms(
    lock: tuple[str, str] | None, complete: bool | None, state: ConnectionState
) -> None:
    adapter = _RealAdapter(lock)
    assert observe_connection(adapter, _snapshot(complete=complete)).state is state
    assert adapter.reads == 1


def test_an_incomplete_reading_with_some_good_reads_is_pending_not_disconnected() -> None:
    signal = observe_connection(_RealAdapter(None), _snapshot(complete=False, read_ok=True))
    assert signal.state is ConnectionState.PENDING
    assert signal.reason == PARTIAL_READ_REASON
    assert observe_connection(_RealAdapter(None), _snapshot(complete=False)).state is ConnectionState.NOT_CONNECTED


def test_an_incompatible_adapter_is_a_missing_adapter_with_its_own_reason() -> None:
    adapter = IncompatibleDmsAdapter("DMS version 99 has no released adapter")
    signal = observe_connection(adapter, _snapshot(complete=None))
    assert signal.state is ConnectionState.NO_ADAPTER
    assert (signal.badge, signal.reason) == ("failed", "DMS version 99 has no released adapter")


def test_the_container_exposes_the_signal_and_a_simulated_adapter_counts_as_connected(world: ApiWorld) -> None:
    assert world.services.dms_connection().connected
    attach(world, "fresh")
    assert world.services.dms_connection().connected


def test_the_container_wires_the_real_signal_into_staging_without_an_adapter() -> None:
    parts = ServiceParts(adapter=IncompatibleDmsAdapter("DMS version 99 has no released adapter"))
    services = build_world(parts=parts).services
    admin = Actor("root")
    change_set = services.staging.create_change_set(admin)
    with pytest.raises(StagingError) as caught:
        services.staging.stage_change(admin, change_set.id, "mailbox.anna@example.org.quota", 4096)
    assert caught.value.code == DMS_NOT_CONNECTED
    assert caught.value.message == "DMS version 99 has no released adapter"


def test_the_container_signal_offers_the_setup_while_it_is_offered(world: ApiWorld) -> None:
    attach(world, "fresh")
    world.services.adapter = _RealAdapter(None)
    world.services.snapshot.reset()
    signal = world.services.dms_connection()
    assert signal.state is ConnectionState.PENDING
    assert signal.target is not None
    assert signal.target.value == "setup"


def test_the_container_signal_does_not_offer_the_setup_again_once_the_setup_is_finished(
    world: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    attach(world, "fresh")
    world.services.adapter = _RealAdapter(None)
    world.services.snapshot.reset()
    assert world.services.onboarding.offer().offered
    monkeypatch.setattr(world.services, "activation", SimpleNamespace(setup_finished=lambda: True))
    signal = world.services.dms_connection()
    assert signal.target is None or signal.target.value != "setup"


def _refused() -> str:
    raise NotSupportedError(None, LOG_ACCESS_REASON)


@pytest.mark.parametrize(
    ("lock", "complete", "badge"),
    [
        (None, False, "unavailable"),
        (("checking", "still being checked"), None, "analyzing"),
        (("behavior_mismatch", "does not behave"), False, "unknown"),
    ],
)
def test_a_refusal_without_a_connection_is_never_classified_as_not_supported(
    lock: tuple[str, str] | None, complete: bool | None, badge: str
) -> None:
    signal = observe_connection(_RealAdapter(lock), _snapshot(complete=complete))
    view, problem = read_view(_refused, lambda: signal)
    assert view is None and problem is not None
    assert (problem.state, problem.reason) == (signal.badge, signal.reason)
    assert problem.state == badge
    notice = attempt(_refused, "Staged", connection=lambda: signal)
    assert (notice.title, notice.text) == (signal.title, signal.reason)
    assert "not supported" not in notice.text.lower()


def test_a_missing_adapter_keeps_its_failed_tone_in_the_refusal() -> None:
    signal = observe_connection(
        IncompatibleDmsAdapter("DMS version 99 has no released adapter"), _snapshot(complete=None)
    )
    _, problem = read_view(_refused, lambda: signal)
    assert problem is not None and problem.state == "failed"
    assert attempt(_refused, "Staged", connection=lambda: signal).title == signal.title


def test_a_capability_refusal_keeps_its_wording_while_the_dms_is_connected(world: ApiWorld) -> None:
    connection = world.services.dms_connection
    _, problem = read_view(_refused, connection)
    assert problem is not None and problem.state == "unsupported"
    assert attempt(_refused, "Staged", connection=connection).text == f"not supported: {LOG_ACCESS_REASON}"
    _, plain = read_view(_refused)
    assert plain is not None and plain.state == "unsupported"


def test_an_unreadable_resource_of_a_connected_dms_is_unavailable_with_its_reason() -> None:
    status = CapabilityStatus(
        capability="log_access", evidence="unverified", availability="unavailable", simulated=False
    )

    def unreadable() -> str:
        raise ResourceUnreadableError(status, LOG_ACCESS_REASON)

    notice = attempt(unreadable, "Staged")
    assert (notice.kind, notice.title, notice.text) == ("error", "Unavailable", LOG_ACCESS_REASON)
    view, problem = read_view(unreadable)
    assert view is None and problem is not None
    assert (problem.state, problem.reason) == ("unavailable", LOG_ACCESS_REASON)


def test_a_genuinely_unsupported_capability_stays_not_supported() -> None:
    notice = attempt(_refused, "Staged")
    assert (notice.title, notice.text) == ("Not supported", f"not supported: {LOG_ACCESS_REASON}")
