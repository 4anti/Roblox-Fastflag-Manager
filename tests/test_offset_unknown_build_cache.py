"""A disk cache must not be served when the running build is unknown:
wrong-build RVAs would be used for live memory writes."""
from src.core import offset_loader


def _fake_cache(monkeypatch):
    flags = {"DebugDisplayFPS": {"abs_addr": 0x1000, "full_name": "FFlagDebugDisplayFPS"}}
    monkeypatch.setattr(offset_loader, "_load_from_disk_cache",
                        lambda base, bv: (flags, {"Pointer": 0x10}, "version-cached"))
    monkeypatch.setattr(offset_loader, "_discovery_enabled", lambda: False)


def test_unknown_build_rejects_disk_cache(monkeypatch):
    _fake_cache(monkeypatch)
    flags, _structs, _build, source, _stale = offset_loader._load_chain(0, "")
    assert source != offset_loader.SRC_DISK_CACHE
    assert flags == {}


def test_matching_build_uses_disk_cache(monkeypatch):
    _fake_cache(monkeypatch)
    _flags, _structs, build, source, _stale = offset_loader._load_chain(0, "version-cached")
    assert source == offset_loader.SRC_DISK_CACHE
    assert build == "version-cached"
