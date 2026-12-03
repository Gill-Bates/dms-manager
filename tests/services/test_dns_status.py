#!/usr/bin/env python3
#
# tests/services/test_dns_status.py
# Copyright (C) 2026 Gill-Bates http://github.com/Gill-Bates
#

"""SPF record builder and the Unknown-not-pass mapping of cached DNS results."""

from __future__ import annotations

import threading

import pytest

from app.services.diagnostics import CheckStatus, DnsCheckItem, DnsReport
from app.services.dns_status import DnsRefresher, DnsStatusCache, build_spf_record, display_status, dns_verdict


def _item(record: str, status: CheckStatus) -> DnsCheckItem:
    return DnsCheckItem(record, "example.org", status, None, None)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (CheckStatus.CORRECT, "ok"),
        (CheckStatus.DIVERGENT, "deviating"),
        (CheckStatus.MISSING, "missing"),
        (CheckStatus.TIMEOUT, "unknown"),
        (CheckStatus.UNAVAILABLE, "unknown"),
    ],
)
def test_only_a_found_record_maps_to_ok(status: CheckStatus, kind: str) -> None:
    assert display_status(_item("SPF", status))[0] == kind
    assert display_status(None)[0] == "unknown"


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


@pytest.mark.parametrize("host", ["spf.mail.example.org", "xn--bcher-kva.example", "a-b.example.org"])
def test_spf_builder_accepts_valid_include_hosts(host: str) -> None:
    assert f"include:{host}" in build_spf_record(use_mx=False, includes=[host], addresses=[], policy="~all")


HOST = "mail.example.org"


def _report(**statuses: CheckStatus) -> DnsReport:
    actual = {"MX": f"10 {HOST}"}
    base = {
        "MX": CheckStatus.CORRECT,
        "SPF": CheckStatus.CORRECT,
        "DKIM": CheckStatus.CORRECT,
        "DMARC": CheckStatus.CORRECT,
    }
    base |= {name.upper(): status for name, status in statuses.items()}
    return DnsReport(
        "example.org",
        tuple(DnsCheckItem(record, "example.org", status, None, actual.get(record)) for record, status in base.items()),
    )


def _verdict(report: DnsReport, host: str = HOST) -> tuple[bool | None, str]:
    cache = DnsStatusCache()
    cache.store(report)
    return dns_verdict(cache.get("example.org"), host)


def test_correct_records_for_the_mail_host_pass() -> None:
    assert _verdict(_report()) == (True, "")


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
