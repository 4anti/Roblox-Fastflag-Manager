"""Self-Dumper source resolution chain tests."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader  # noqa: E402


BASE = 0x7FF600000000
BUILD = "version-aaaabbbbccccdddd"


def _canned(base_addr, source="live_discovery", count=600):
    flags = {
        f"Flag{i}": {
            "abs_addr": base_addr + 0x200000 + i * 8,
            "full_name": f"FFlagFlag{i}",
            "type": "bool",
            "source": source,
        }
        for i in range(count)
    }
    return flags, {"Pointer": 0x8100E00, "ToFlag": 0x50, "ToValue": 0x28}


class FakeReader:
    module_size = 0x4000000


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    offset_loader.reset_cache()
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: ({}, {}, None))
    monkeypatch.setattr(offset_loader, "_load_from_history",
                        lambda base, build: ({}, {}, None))
    monkeypatch.setattr(offset_loader, "_write_disk_cache", lambda *a, **k: None)
    yield
    offset_loader.reset_cache()


def test_live_discovery_populates_offsets(monkeypatch):
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: True)
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: _canned(base))

    flags, structs = offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert offset_loader.last_source_id() == offset_loader.SRC_LIVE_DISCOVERY
    assert offset_loader.last_source_build() == BUILD
    assert structs["Pointer"] == 0x8100E00
    assert len(flags) == 600


def test_discovery_is_skipped_when_the_setting_is_off(monkeypatch):
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: False)
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: pytest.fail("discovery ran"))

    flags, structs = offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert (flags, structs) == ({}, {})


def test_matching_disk_cache_short_circuits_the_scan(monkeypatch):
    cached_flags, cached_structs = _canned(BASE, source="cache")
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: True)
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: (cached_flags, cached_structs, BUILD))
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: pytest.fail("scanned despite a warm cache"))

    flags, _ = offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert offset_loader.last_source_id() == offset_loader.SRC_DISK_CACHE
    assert len(flags) == 600


def test_cache_for_another_build_triggers_live_discovery(monkeypatch):
    cached_flags, cached_structs = _canned(BASE, source="cache")
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: True)
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, build: (cached_flags, cached_structs, "version-0000"))
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: _canned(base))

    offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert offset_loader.last_source_id() == offset_loader.SRC_LIVE_DISCOVERY


def test_a_short_scan_result_is_rejected(monkeypatch):
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: True)
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: _canned(base, count=10))

    flags, structs = offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert (flags, structs) == ({}, {})


def test_no_reader_means_no_scan():
    flags, structs = offset_loader.load_offsets(BASE, BUILD)
    assert (flags, structs) == ({}, {})


def test_discovery_result_is_persisted(monkeypatch):
    written = {}
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: True)
    monkeypatch.setattr(offset_loader, "_run_live_discovery",
                        lambda reader, base: _canned(base))
    monkeypatch.setattr(offset_loader, "_write_disk_cache",
                        lambda flags, structs, bv, base, source_build_version=None:
                        written.update(build=bv, source=source_build_version, count=len(flags)))

    offset_loader.load_offsets(BASE, BUILD, reader=FakeReader())
    assert written == {"build": BUILD, "source": BUILD, "count": 600}
