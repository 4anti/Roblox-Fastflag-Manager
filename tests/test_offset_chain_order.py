"""Self-Dumper source chain tests (zero external offset APIs)."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader, offset_sources  # noqa: E402


BASE = 0x7FF600000000
BUILD = "version-aaaabbbbccccdddd"


def test_no_external_offset_apis_remain():
    """All third-party offset API helpers and URLs must be removed."""
    assert not hasattr(offset_sources, "PRIMARY_NETWORK_SOURCES")
    assert not hasattr(offset_sources, "fetch_via_requests")
    assert not hasattr(offset_sources, "fetch_via_curl")
    assert not hasattr(offset_loader, "fetch_latest_build")
    assert not hasattr(offset_loader, "_iter_network_sources")


def test_chain_prefers_exact_disk_cache_before_history_or_discovery(monkeypatch):
    offset_loader.reset_cache()
    flags = {
        f"F{i}": {"abs_addr": BASE + 0x200000 + i * 8, "full_name": f"FFlagF{i}", "type": "bool"}
        for i in range(600)
    }
    structs = {"Pointer": 0x8100E00}
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: (flags, structs, BUILD))
    monkeypatch.setattr(offset_loader, "_load_from_history",
                        lambda base, build: pytest_fail("history tried"))
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: pytest_fail("discovery tried"))

    loaded, _ = offset_loader.load_offsets(BASE, BUILD, reader=object())
    assert len(loaded) == 600
    assert offset_loader.last_source_id() == offset_sources.SRC_DISK_CACHE
    assert offset_loader.last_source_build() == BUILD
    offset_loader.reset_cache()


def pytest_fail(msg):
    raise AssertionError(msg)


def test_stale_disk_cache_never_returns_wrong_build_rvas(monkeypatch):
    offset_loader.reset_cache()
    stale = {
        f"F{i}": {"abs_addr": BASE + 0x200000 + i * 8, "full_name": f"FFlagF{i}", "type": "bool"}
        for i in range(600)
    }
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: (stale, {"Pointer": 0x8100E00}, "version-OLD"))
    monkeypatch.setattr(offset_loader, "_load_from_history",
                        lambda base, build: ({}, {}, None))
    monkeypatch.setattr(offset_loader, "_run_live_discovery", lambda r, b: ({}, {}))
    monkeypatch.setattr(offset_loader, "_write_disk_cache", lambda *a, **k: None)

    loaded, structs = offset_loader.load_offsets(BASE, BUILD, reader=None)
    assert (loaded, structs) == ({}, {})
    assert offset_loader.last_source_build() is None
    offset_loader.reset_cache()


def test_history_match_serves_before_live_discovery(monkeypatch):
    offset_loader.reset_cache()
    hist_flags = {
        f"H{i}": {"abs_addr": BASE + 0x200000 + i * 8, "full_name": f"FFlagH{i}", "type": "int"}
        for i in range(600)
    }
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: ({}, {}, None))
    monkeypatch.setattr(offset_loader, "_load_from_history",
                        lambda base, build: (hist_flags, {"Pointer": 0x8100E00}, BUILD))
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: pytest_fail("discovery ran despite matching history"))
    monkeypatch.setattr(offset_loader, "_write_disk_cache", lambda *a, **k: None)

    loaded, _ = offset_loader.load_offsets(BASE, BUILD, reader=object())
    assert len(loaded) == 600
    assert offset_loader.last_source_id() == offset_sources.SRC_OLDER_DUMP
    assert offset_loader.last_source_build() == BUILD
    offset_loader.reset_cache()
