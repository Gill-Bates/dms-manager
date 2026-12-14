#!/usr/bin/env python3
#
# tests/services/test_dns_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SPF record builder and the Unknown-not-pass mapping of cached DNS results."""

from __future__ import annotations

import socket
import threading
import time
from datetime import UTC, datetime

import dns.flags
import dns.message
import dns.resolver
import dns.rrset
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsReport
from app.services.dkim_keygen import dns_record
from app.services.dkim_overview import (
    DkimState,
    DkimTarget,
    build_dkim_overview,
    describe_key,
    dkim_provenance,
)
from app.services.dmarc_overview import build_dmarc_overview
from app.services.dns_record_state import MAX_SHOWN_LENGTH, RecordState
from app.services.dns_resolver import DnspythonResolver
from app.services.dns_status import (
    DnsRefresher,
    DnsStatusCache,
    build_dmarc_record,
    build_spf_record,
    display_status,
    dkim_display,
    dns_verdict,
    mx_display,
    parse_spf,
    spf_warnings,
)
from app.services.spf_overview import build_spf_overview


def _item(record: str, status: CheckStatus) -> DnsCheckItem:
    return DnsCheckItem(record, "example.org", status, None, None)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (CheckStatus.CORRECT, "correct"),
        (CheckStatus.DIVERGENT, "mismatch"),
        (CheckStatus.MISSING, "missing"),
        (CheckStatus.TIMEOUT, "unknown"),
        (CheckStatus.UNAVAILABLE, "unknown"),
    ],
)
def test_only_a_found_record_maps_to_ok(status: CheckStatus, kind: str) -> None:
    assert display_status(_item("SPF", status)) == kind
    assert display_status(None) == "unknown"


def test_the_default_cache_keeps_a_lookup_for_a_day(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = DnsStatusCache()
    cache.store(DnsReport("example.org", (_item("SPF", CheckStatus.CORRECT),)))
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 23 * 3600)
    assert cache.get("example.org") is not None
    monkeypatch.setattr(time, "monotonic", lambda: now + 25 * 3600)
    assert cache.get("example.org") is None


def test_cache_serves_stored_spf_and_dkim_and_expires() -> None:
    cache = DnsStatusCache(ttl_seconds=0.0)
    cache.store(DnsReport("example.org", (_item("SPF", CheckStatus.CORRECT), _item("DKIM", CheckStatus.MISSING))))
    assert cache.get("example.org") is None
    cache = DnsStatusCache()
    cache.store(DnsReport("example.org", (_item("SPF", CheckStatus.CORRECT), _item("DKIM", CheckStatus.MISSING))))
    stored = cache.get("example.org")
    assert stored is not None
    assert stored.spf.status is CheckStatus.CORRECT
    assert stored.dkim.status is CheckStatus.MISSING


def test_spf_builder_composes_and_rejects_injection() -> None:
    record = build_spf_record(
        use_mx=True, includes=["spf.Example.net"], addresses=["192.0.2.0/24", "2001:db8::1"], policy="-all"
    )
    assert record == "v=spf1 mx include:spf.example.net ip4:192.0.2.0/24 ip6:2001:db8::1 -all"
    for bad in (
        {"includes": ["a b;x"]},
        {"addresses": ["1.2.3.4 +all"]},
        {"policy": "+all"},
    ):
        args = {"use_mx": False, "includes": [], "addresses": [], "policy": "~all"} | bad
        with pytest.raises(ValueError, match=r"."):
            build_spf_record(**args)


@pytest.mark.parametrize("host", ["mail.-example.org", "mail-.example.org", "a..example.org", ".example.org", "x.org."])
def test_spf_builder_rejects_an_include_host_with_a_bad_label(host: str) -> None:
    with pytest.raises(ValueError, match="Invalid include host"):
        build_spf_record(use_mx=False, includes=[host], addresses=[], policy="~all")


@pytest.mark.parametrize(
    "host", ["spf.mail.example.org", "xn--bcher-kva.example", "a-b.example.org", "_spf.example.org"]
)
def test_spf_builder_accepts_valid_include_hosts(host: str) -> None:
    assert f"include:{host}" in build_spf_record(use_mx=False, includes=[host], addresses=[], policy="~all")


def test_spf_builder_refuses_more_than_ten_dns_lookups() -> None:
    includes = [f"s{index}.io" for index in range(11)]
    with pytest.raises(ValueError, match="10 DNS lookups"):
        build_spf_record(use_mx=False, includes=includes, addresses=[], policy="~all")
    assert build_spf_record(use_mx=False, includes=includes[:10], addresses=[], policy="~all")
    with pytest.raises(ValueError, match="10 DNS lookups"):
        build_spf_record(use_mx=True, includes=includes[:10], addresses=[], policy="~all")


@pytest.mark.parametrize("policy", ["-all", "~all", "?all"])
def test_a_built_spf_record_parses_back_to_its_builder_settings(policy: str) -> None:
    settings = {"use_mx": True, "includes": ["_spf.example.org", "spf.example.net"], "addresses": ["192.0.2.0/24"]}
    assert parse_spf(build_spf_record(**settings, policy=policy)) == settings | {"policy": policy}


HOST = "mail.example.org"


def _report(*, dkim_expected: str | None = "v=DKIM1; p=KEY", **statuses: CheckStatus) -> DnsReport:
    actual = {"MX": f"10 {HOST}"}
    expected = {"DKIM": dkim_expected}
    base = {
        "MX": CheckStatus.CORRECT,
        "SPF": CheckStatus.CORRECT,
        "DKIM": CheckStatus.CORRECT,
        "DMARC": CheckStatus.CORRECT,
    }
    base |= {name.upper(): status for name, status in statuses.items()}
    return DnsReport(
        "example.org",
        tuple(
            DnsCheckItem(record, "example.org", status, expected.get(record), actual.get(record))
            for record, status in base.items()
        ),
    )


def _verdict(report: DnsReport, host: str = HOST) -> tuple[bool | None, str]:
    cache = DnsStatusCache()
    cache.store(report)
    return dns_verdict(cache.get("example.org"), host)


def test_correct_records_for_the_mail_host_pass() -> None:
    assert _verdict(_report()) == (True, "")


def test_a_published_dkim_key_without_a_local_key_is_unknown_never_a_pass() -> None:
    assert _verdict(_report(dkim_expected=None)) == (None, "DKIM: no local key to compare")


def test_missing_and_deviating_records_are_named_and_fail() -> None:
    assert _verdict(_report(spf=CheckStatus.MISSING, dmarc=CheckStatus.DIVERGENT)) == (
        False,
        "SPF missing, DMARC deviates",
    )


def test_an_mx_that_does_not_name_the_mail_host_fails() -> None:
    assert _verdict(_report(), host="other.example.net") == (False, "MX deviates")


@pytest.mark.parametrize("status", [CheckStatus.TIMEOUT, CheckStatus.UNAVAILABLE])
def test_a_failed_lookup_is_unknown_never_a_pass(status: CheckStatus) -> None:
    assert _verdict(_report(dkim=status)) == (None, "DKIM could not be looked up")


def test_no_cached_result_is_unknown() -> None:
    assert dns_verdict(None, HOST) == (None, "")


def test_a_missing_record_wins_over_a_failed_lookup() -> None:
    assert _verdict(_report(spf=CheckStatus.MISSING, dkim=CheckStatus.TIMEOUT)) == (False, "SPF missing")


def test_a_failed_refresh_thread_start_can_be_retried_after_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    attempts = []

    def start(thread: threading.Thread) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            message = "cannot start a new thread"
            raise RuntimeError(message)
        thread.run()

    monkeypatch.setattr("app.services.dns_status.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(threading.Thread, "start", start)
    cache = DnsStatusCache()
    refresher = DnsRefresher(cache, retry_seconds=60.0)
    assert refresher.request("example.org", _report) is False
    assert refresher.request("example.org", _report) is False
    assert cache.get("example.org") is None
    clock[0] += 60.0
    assert refresher.request("example.org", _report) is True
    assert attempts == [1, 1]
    assert cache.get("example.org") is not None


def test_the_refresher_fills_the_cache_once_and_retries_a_failure_only_after_the_pause() -> None:
    cache = DnsStatusCache()
    refresher = DnsRefresher(cache, retry_seconds=3600.0)
    done = threading.Event()
    calls: list[int] = []

    def check() -> DnsReport:
        calls.append(1)
        done.set()
        return _report()

    assert refresher.request("example.org", check) is True
    assert done.wait(5)
    assert refresher.request("example.org", check) is False
    assert len(calls) == 1
    for _ in range(100):
        if cache.get("example.org") is not None:
            break
        threading.Event().wait(0.05)
    assert cache.get("example.org") is not None


def test_parse_spf_reads_builder_parts_and_refuses_what_the_builder_cannot_express() -> None:
    assert parse_spf("v=spf1 mx include:a.example ip6:2001:db8::1 ~all") == {
        "use_mx": True,
        "includes": ["a.example"],
        "addresses": ["2001:db8::1"],
        "policy": "~all",
    }
    assert parse_spf("v=spf1 a:other.example -all") is None
    assert parse_spf("v=DKIM1") is None


def _status(**items: tuple[CheckStatus, str | None, str]) -> object:
    cache = DnsStatusCache()
    cache.store(
        DnsReport(
            "example.org",
            tuple(
                DnsCheckItem(name.upper(), "example.org", s, None, actual, detail)
                for name, (s, actual, detail) in items.items()
            ),
        )
    )
    return cache.get("example.org")


def test_spf_notes_name_an_open_policy_and_the_lookup_limit_and_a_foreign_mx_is_a_mismatch() -> None:
    lookups = " ".join(f"include:h{n}.example" for n in range(11))
    status = _status(
        spf=(CheckStatus.CORRECT, f"v=spf1 {lookups} +all", ""),
        mx=(CheckStatus.CORRECT, "10 other.example.net", ""),
    )
    texts = [warning.text for warning in spf_warnings(status.spf)]
    assert any("+all" in text for text in texts)
    assert any("more than 10 DNS lookups" in text for text in texts)
    assert mx_display(status.mx, "mail.example.org") == "mismatch"
    assert spf_warnings(_status(spf=(CheckStatus.CORRECT, "v=spf1 mx -all", "")).spf) == []
    assert spf_warnings(None) == []


def _dkim_status(status: CheckStatus, actual: str | None = None, detail: str = "", selector: str = "mail"):
    item = DnsCheckItem("DKIM", f"{selector}._domainkey.example.org", status, None, actual, detail)
    cache = DnsStatusCache()
    cache.store(DnsReport("example.org", (item,)))
    return cache.get("example.org")


@pytest.fixture(scope="module")
def staged_record() -> str:
    return dns_record(rsa.generate_private_key(65537, 2048), "example.org", "mail").record_value


def test_a_published_key_without_a_local_key_is_unknown_never_correct(staged_record: str) -> None:
    status = _dkim_status(CheckStatus.CORRECT, staged_record)
    overview = build_dkim_overview(DkimTarget("example.org", "mail", "default"), status)
    assert overview.state is DkimState.UNKNOWN
    assert (overview.key_type, overview.key_bits) == ("rsa", 2048)
    assert overview.expected is None
    assert "no local key to compare" in overview.reason
    assert overview.regenerate_offered
    assert not overview.generator_open


def test_a_staged_key_is_the_only_expected_record_and_a_stale_cached_pass_is_compared_again(
    staged_record: str,
) -> None:
    other = dns_record(rsa.generate_private_key(65537, 2048), "example.org", "mail").record_value
    same = build_dkim_overview(
        DkimTarget("example.org", "mail", "staged", staged_record), _dkim_status(CheckStatus.CORRECT, staged_record)
    )
    differs = build_dkim_overview(
        DkimTarget("example.org", "mail", "staged", staged_record), _dkim_status(CheckStatus.CORRECT, other)
    )
    assert (same.state, differs.state) == (DkimState.CORRECT, DkimState.MISMATCH)
    assert "matches the key on this server" in same.reason
    assert "does not belong to the key on this server" in differs.reason
    assert differs.expected == staged_record
    assert (same.regenerate_offered, differs.regenerate_offered) == (False, True)


def test_an_unusable_published_record_is_a_mismatch_with_the_reason() -> None:
    status = _dkim_status(CheckStatus.DIVERGENT, "v=DKIM1; k=rsa; p=", "key empty (revoked)")
    overview = build_dkim_overview(DkimTarget("example.org", "mail", "active"), status)
    assert overview.state is DkimState.MISMATCH
    assert "key empty (revoked)" in overview.reason
    assert overview.key_bits is None


def test_a_missing_key_opens_the_generator_unless_one_is_staged(staged_record: str) -> None:
    status = _dkim_status(CheckStatus.MISSING)
    bare = build_dkim_overview(DkimTarget("example.org", "mail", "default"), status)
    staged = build_dkim_overview(DkimTarget("example.org", "mail", "staged", staged_record), status)
    assert bare.state is DkimState.MISSING
    assert (bare.generator_open, bare.generator_beside, bare.generator_offered) == (True, False, False)
    assert (staged.generator_open, staged.generator_beside, staged.generator_offered) == (False, True, False)
    assert bare.generator_unavailable is staged.generator_unavailable is None


@pytest.mark.parametrize("status", [CheckStatus.TIMEOUT, CheckStatus.UNAVAILABLE])
def test_a_failed_lookup_is_unknown_and_never_opens_the_generator(status: CheckStatus, staged_record: str) -> None:
    cached = _dkim_status(status)
    bare = build_dkim_overview(DkimTarget("example.org", "mail", "default"), cached)
    staged = build_dkim_overview(DkimTarget("example.org", "mail", "staged", staged_record), cached)
    assert bare.state is staged.state is DkimState.UNKNOWN
    assert (bare.generator_open, bare.generator_offered) == (False, True)
    assert (staged.generator_open, staged.generator_offered) == (False, False)


@pytest.fixture(scope="module")
def long_record() -> str:
    return dns_record(rsa.generate_private_key(65537, 3072), "example.org", "mail").record_value


def test_the_local_key_metadata_comes_from_the_actual_key_even_while_dns_is_missing(long_record: str) -> None:
    overview = build_dkim_overview(
        DkimTarget("example.org", "mail", "staged", long_record), _dkim_status(CheckStatus.MISSING)
    )
    assert overview.state is DkimState.MISSING
    assert (overview.local_key_type, overview.local_key_bits) == ("rsa", 3072)
    assert (overview.key_type, overview.key_bits) == (None, None)


def test_local_and_published_key_metadata_are_kept_apart(staged_record: str, long_record: str) -> None:
    overview = build_dkim_overview(
        DkimTarget("example.org", "mail", "staged", long_record), _dkim_status(CheckStatus.CORRECT, staged_record)
    )
    assert (overview.local_key_bits, overview.key_bits) == (3072, 2048)


def test_without_a_prepared_key_there_is_no_local_metadata_and_no_provenance() -> None:
    overview = build_dkim_overview(
        DkimTarget("example.org", "mail", "default"),
        _dkim_status(CheckStatus.MISSING),
        provenance=dkim_provenance([], "x"),
    )
    assert (overview.local_key_type, overview.local_key_bits, overview.provenance) == (None, None, None)


@pytest.mark.parametrize(
    ("status", "needle"),
    [
        (CheckStatus.CORRECT, "replacing a published key is not supported"),
        (CheckStatus.TIMEOUT, "is never replaced"),
    ],
)
def test_an_unavailable_generator_is_explained_where_a_key_is_published_or_prepared(
    status: CheckStatus, needle: str, staged_record: str
) -> None:
    overview = build_dkim_overview(
        DkimTarget("example.org", "mail", "staged", staged_record), _dkim_status(status, staged_record)
    )
    assert overview.generator_unavailable is not None
    assert needle in overview.generator_unavailable


def test_a_malformed_published_record_is_a_mismatch_and_offers_a_new_key() -> None:
    status = _dkim_status(CheckStatus.DIVERGENT, "v=DKIM1; k=rsa; p=%%%", "key is not valid base64")
    overview = build_dkim_overview(DkimTarget("example.org", "mail", "default"), status)
    assert overview.state is DkimState.MISMATCH
    assert overview.regenerate_offered
    assert overview.generator_unavailable is None


def test_the_rotation_selector_is_mail_and_the_month() -> None:
    overview = build_dkim_overview(
        DkimTarget("example.org", "mail", "default"), None, now=datetime(2026, 12, 8, tzinfo=UTC)
    )
    assert overview.rotation_selector == "mail202612"
    assert not overview.regenerate_offered


def test_the_dkim_cell_never_passes_a_key_without_a_local_key_to_compare(staged_record: str) -> None:
    bare = _dkim_status(CheckStatus.CORRECT, staged_record).dkim
    compared = DnsCheckItem("DKIM", bare.name, CheckStatus.CORRECT, staged_record, staged_record)
    assert (dkim_display(bare), dkim_display(compared)) == ("unknown", "correct")
    assert dkim_display(None) == "unknown"


def test_provenance_is_proven_only_by_a_successful_generation_of_the_same_record_newest_first() -> None:
    name = "mail._domainkey.example.org"
    generate = "dkim.key.generate"
    rows = [
        {
            "action": generate,
            "result": "rejected",
            "target": name,
            "actor": "mallory",
            "ts_utc": "2026-12-03T00:00:00+00:00",
        },
        {"action": generate, "result": "success", "target": "s2._domainkey.example.org", "actor": "eve", "ts_utc": "t"},
        {
            "action": generate,
            "result": "success",
            "target": name,
            "actor": "root",
            "ts_utc": "2026-12-01T10:00:00+00:00",
        },
        {
            "action": generate,
            "result": "success",
            "target": name,
            "actor": "older",
            "ts_utc": "2026-11-01T10:00:00+00:00",
        },
    ]
    proven = dkim_provenance(rows, name)
    assert (proven.origin, proven.actor, proven.when) == ("proven", "root", "2026-12-01T10:00:00+00:00")
    unproven = dkim_provenance(rows[:2], name)
    assert (unproven.origin, unproven.actor, unproven.when) == ("unproven", None, None)


def test_without_a_lookup_of_this_selector_the_state_is_checking_or_unknown_but_never_missing() -> None:
    target = DkimTarget("example.org", "mail", "default")
    other_selector = _dkim_status(CheckStatus.MISSING, selector="s2026")
    for cached in (None, other_selector):
        assert build_dkim_overview(target, cached, waiting=True).state is DkimState.CHECKING
        assert build_dkim_overview(target, cached).state is DkimState.UNKNOWN


def test_describe_key_reads_rsa_and_ed25519_and_refuses_garbage(staged_record: str) -> None:
    assert describe_key(staged_record) == ("rsa", 2048)
    assert describe_key("v=DKIM1; k=ed25519; p=" + "A" * 43 + "=") == ("ed25519", 256)
    assert describe_key("v=DKIM1; p=not base64!") == ("rsa", None)
    assert describe_key("v=DKIM1; p=AAAA") == ("rsa", None)


def _spf_status(status: CheckStatus, actual: str | None = None, detail: str = ""):
    cache = DnsStatusCache()
    cache.store(DnsReport("example.org", (DnsCheckItem("SPF", "example.org", status, None, actual, detail),)))
    return cache.get("example.org")


def test_a_published_spf_record_is_judged_correct_and_offers_its_own_settings_to_the_builder() -> None:
    overview = build_spf_overview(
        "example.org", _spf_status(CheckStatus.CORRECT, "v=spf1 mx include:spf.example.net -all")
    )
    assert overview.state is RecordState.CORRECT
    assert overview.published == "v=spf1 mx include:spf.example.net -all"
    assert overview.settings_from_published
    assert overview.settings["includes"] == ["spf.example.net"]
    assert (overview.builder_open, overview.builder_offered) == (False, True)


def test_a_published_spf_record_the_builder_cannot_express_keeps_the_default_settings() -> None:
    overview = build_spf_overview("example.org", _spf_status(CheckStatus.CORRECT, "v=spf1 a:other.example -all"))
    assert overview.state is RecordState.CORRECT
    assert not overview.settings_from_published
    assert overview.settings["use_mx"] is True


def test_an_invalid_spf_record_is_a_mismatch_with_the_reason_and_notes_for_a_permissive_policy() -> None:
    multiple = build_spf_overview(
        "example.org",
        _spf_status(CheckStatus.DIVERGENT, "v=spf1 -all | v=spf1 mx -all", "multiple SPF records"),
    )
    assert multiple.state is RecordState.MISMATCH
    assert "multiple SPF records" in multiple.reason
    assert multiple.builder_offered
    permissive = build_spf_overview("example.org", _spf_status(CheckStatus.CORRECT, "v=spf1 +all"))
    assert any("+all" in note for note in permissive.notes)


def test_a_missing_spf_record_opens_the_builder() -> None:
    overview = build_spf_overview("example.org", _spf_status(CheckStatus.MISSING))
    assert overview.state is RecordState.MISSING
    assert (overview.builder_open, overview.builder_offered) == (True, False)
    assert overview.published is None


@pytest.mark.parametrize("status", [CheckStatus.TIMEOUT, CheckStatus.UNAVAILABLE])
def test_a_failed_spf_lookup_is_unknown_and_never_opens_the_builder(status: CheckStatus) -> None:
    overview = build_spf_overview("example.org", _spf_status(status))
    assert overview.state is RecordState.UNKNOWN
    assert "the state is unknown" in overview.reason
    assert (overview.builder_open, overview.builder_offered) == (False, True)


def test_without_a_cached_spf_lookup_the_state_is_checking_or_unknown_but_never_missing() -> None:
    no_spf = DnsStatusCache()
    no_spf.store(
        DnsReport(
            "example.org", (DnsCheckItem("DKIM", "mail._domainkey.example.org", CheckStatus.MISSING, None, None),)
        )
    )
    for cached in (None, no_spf.get("example.org")):
        assert build_spf_overview("example.org", cached, waiting=True).state is RecordState.CHECKING
        assert build_spf_overview("example.org", cached).state is RecordState.UNKNOWN


def test_a_published_spf_text_is_bounded_before_it_is_shown() -> None:
    long = "v=spf1 " + "ip4:192.0.2.1 " * 400 + "-all"
    overview = build_spf_overview("example.org", _spf_status(CheckStatus.DIVERGENT, long, "record too long"))
    assert overview.published is not None
    assert len(overview.published) == MAX_SHOWN_LENGTH + 1


def test_the_refresher_never_exceeds_its_global_limit_of_concurrent_checks() -> None:
    refresher = DnsRefresher(DnsStatusCache(), max_domains=16, max_running=2)
    release = threading.Event()
    started = threading.Semaphore(0)

    def check() -> DnsReport:
        started.release()
        release.wait(5)
        return _report()

    try:
        results = [refresher.request(f"d{i}.example.org", check) for i in range(5)]
        assert results == [True, True, False, False, False]
        assert started.acquire(timeout=5)
        assert started.acquire(timeout=5)
    finally:
        release.set()


def test_an_older_check_never_overwrites_a_newer_result() -> None:
    cache = DnsStatusCache()
    older = _report(spf=CheckStatus.MISSING)
    newer = _report(spf=CheckStatus.CORRECT)
    cache.store(newer, started_at=20.0)
    cache.store(older, started_at=10.0)
    assert cache.get("example.org").spf.status is CheckStatus.CORRECT


def test_the_dmarc_record_is_a_monitoring_start_for_the_domain_alone() -> None:
    assert build_dmarc_record("example.org") == "v=DMARC1; p=none; rua=mailto:postmaster@example.org"


@pytest.mark.parametrize(
    "domain",
    ["", "localhost", "bad_domain.example", "Example.org", "a b.example", "example.org;p=reject", "x@example.org"],
)
def test_the_dmarc_record_is_refused_for_an_invalid_domain(domain: str) -> None:
    with pytest.raises(ValueError, match="valid domain"):
        build_dmarc_record(domain)


def _dmarc_status(status: CheckStatus, actual: str | None = None, detail: str = "") -> object:
    cache = DnsStatusCache()
    cache.store(DnsReport("example.org", (DnsCheckItem("DMARC", "_dmarc.example.org", status, None, actual, detail),)))
    return cache.get("example.org")


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (CheckStatus.CORRECT, RecordState.CORRECT),
        (CheckStatus.MISSING, RecordState.MISSING),
        (CheckStatus.DIVERGENT, RecordState.MISMATCH),
        (CheckStatus.TIMEOUT, RecordState.UNKNOWN),
        (CheckStatus.UNAVAILABLE, RecordState.UNKNOWN),
    ],
)
def test_the_dmarc_overview_judges_the_cached_lookup_with_the_shared_states(
    status: CheckStatus, state: RecordState
) -> None:
    overview = build_dmarc_overview("example.org", _dmarc_status(status, "v=DMARC1; p=none"))
    assert overview.state is state
    assert overview.record_name == "_dmarc.example.org"
    assert overview.suggestion == "v=DMARC1; p=none; rua=mailto:postmaster@example.org"
    assert overview.suggestion_open is (state is RecordState.MISSING)


def test_the_dmarc_overview_without_a_lookup_is_checking_while_one_is_expected_else_unknown() -> None:
    assert build_dmarc_overview("example.org", None, waiting=True).state is RecordState.CHECKING
    assert build_dmarc_overview("example.org", None).state is RecordState.UNKNOWN
    no_dmarc = DnsStatusCache()
    no_dmarc.store(DnsReport("example.org", ()))
    assert build_dmarc_overview("example.org", no_dmarc.get("example.org")).state is RecordState.UNKNOWN


def test_the_dmarc_overview_of_an_invalid_domain_suggests_nothing_and_bounds_the_published_text() -> None:
    assert build_dmarc_overview("bad_domain", None).suggestion is None
    long_text = "v=DMARC1; p=none; " + "x" * (MAX_SHOWN_LENGTH + 10)
    overview = build_dmarc_overview("example.org", _dmarc_status(CheckStatus.DIVERGENT, long_text, "malformed entry"))
    assert overview.published is not None
    assert len(overview.published) <= MAX_SHOWN_LENGTH + 1
    assert "malformed entry" in overview.reason


def test_a_txt_answer_over_512_bytes_is_read_from_a_resolver_that_fails_the_tcp_retry() -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(5)
    port = server.getsockname()[1]
    chunks = [f"v=spf1 {n}" + "a" * 200 for n in range(4)]

    def serve() -> None:
        data, peer = server.recvfrom(4096)
        query = dns.message.from_wire(data)
        reply = dns.message.make_response(query)
        if query.edns < 0:
            reply.flags |= dns.flags.TC
        else:
            reply.answer.append(dns.rrset.from_text_list("big.test.", 60, "IN", "TXT", [f'"{c}"' for c in chunks]))
        server.sendto(reply.to_wire(), peer)

    resolver_class = dns.resolver.Resolver

    def local_resolver() -> dns.resolver.Resolver:
        resolver = resolver_class(configure=False)
        resolver.nameservers = ["127.0.0.1"]
        resolver.nameserver_ports = {"127.0.0.1": port}
        return resolver

    thread = threading.Thread(target=serve)
    thread.start()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dns.resolver, "Resolver", local_resolver)
        texts = DnspythonResolver().txt("big.test", 5.0)
    thread.join()
    server.close()
    assert sorted(texts) == chunks
