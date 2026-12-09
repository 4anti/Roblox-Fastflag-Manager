"""Tests for offset header version parsing and offline known-flag catalog loading."""

from src.core import offset_loader, offset_sources


def _synthesize_body(build_version: str, count: int = 600) -> bytes:
    lines = [f'ClientVersion = "{build_version}"\n'.encode("ascii")]
    for i in range(count):
        rva = 0x200000 + i * 0x10
        lines.append(
            f"inline constexpr uintptr_t FFlagTest{i} = 0x{rva:X};\n".encode("ascii")
        )
    return b"".join(lines)


def test_extract_client_version_forms_and_non_ascii():
    assert offset_loader._extract_client_version(
        b'ClientVersion = "version-abc123"\n'
    ) == "version-abc123"
    assert offset_loader._extract_client_version(
        b'// Roblox Version: version-deadbeef\n'
    ) == "version-deadbeef"
    assert offset_loader._extract_client_version(
        b'ClientVersion = "version-ca\xfefe"\n'
    ) == "version-cafe"
    assert offset_loader._extract_client_version(b"no version\n") is None


def test_load_known_flag_names_prefers_local_dump_cache_build(monkeypatch):
    offset_loader.reset_cache()
    monkeypatch.setattr(
        offset_loader, "_known_names_from_disk_cache",
        lambda: ({f"FFlagLocal{i}": "bool" for i in range(600)}, "version-localdump"),
    )
    monkeypatch.setattr(offset_sources, "read_bundled_baseline", lambda: b"unused")

    names = offset_loader.load_known_flag_names()
    assert len(names) == 600
    assert offset_loader.last_source_build() == "version-localdump"
    assert offset_loader.last_source_id() == offset_sources.SRC_DISK_CACHE


def test_load_known_flag_names_bundled_fallback_keeps_build_none(monkeypatch):
    """Bundled baseline populates searchable names offline without claiming a dumped build."""
    offset_loader.reset_cache()
    body = _synthesize_body("version-stalebaseline")
    monkeypatch.setattr(offset_loader, "_known_names_from_disk_cache", lambda: ({}, None))
    monkeypatch.setattr(offset_sources, "read_bundled_baseline", lambda: body)

    names = offset_loader.load_known_flag_names()
    assert len(names) == 600
    assert offset_loader.last_source_id() == offset_sources.SRC_BUNDLED
    assert offset_loader.last_source_build() is None
    assert offset_loader.is_baseline_stale() is True


def test_load_known_flag_names_does_not_clobber_prior_source_build(monkeypatch):
    offset_loader.reset_cache()
    offset_loader._last_source_build = "version-authoritative"
    offset_loader._last_source_id = "live_discovery"
    monkeypatch.setattr(
        offset_loader, "_known_names_from_disk_cache",
        lambda: ({"FFlagX": "bool"}, "version-different"),
    )

    offset_loader.load_known_flag_names()
    assert offset_loader.last_source_build() == "version-authoritative"
    assert offset_loader.last_source_id() == "live_discovery"


def test_load_known_flag_names_reads_real_cache_file(monkeypatch, tmp_path):
    offset_loader.reset_cache()
    cache_path = tmp_path / "offsets_cache.json"
    cache_path.write_text(
        '{"source_build_version": "version-fromcache", '
        '"flags": {"TestFlag": {"full_name": "FFlagTestFlag", "type": "bool"}}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(offset_loader, "CACHE_PATH", str(cache_path))
    monkeypatch.setattr(offset_loader, "_migrate_legacy_cache_if_needed", lambda: None)

    names = offset_loader.load_known_flag_names()
    assert names == {"FFlagTestFlag": "bool"}
    assert offset_loader.last_source_build() == "version-fromcache"
