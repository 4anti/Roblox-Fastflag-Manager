"""Centralized FFlag offset loader for FFM's local self-dumper.

Sources tried in order (first matching build wins):
  0. In-process session cache (same Roblox base address).
  1. Disk cache matching the running build (~/.FFlagManager/offsets_cache.json).
  2. Pointer-history cache slots (offsets_cache_v*.json) matching the running build.
  3. Live local discovery, read straight out of the attached Roblox client's
     memory via ``offset_discovery``.

The bundled ``FFlags_baseline.hpp`` is used strictly as an offline catalog of
known flag names and types for UI search before the first local dump completes;
stale baseline RVAs are never returned for live memory access.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from typing import Optional

from src.utils.logger import log
from src.utils.helpers import clean_flag_name, infer_type_from_name
from src.utils.paths import user_data_dir
from src.core import offset_sources
from src.core.offset_sources import (
    SRC_LIVE_DISCOVERY,
    SRC_DISK_CACHE,
    SRC_OLDER_DUMP,
    SRC_BUNDLED,
)


# ───────────────────────── paths ─────────────────────────

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE_PATH = os.path.join(user_data_dir(), "offsets_cache.json")
_LEGACY_CACHE_PATH = os.path.join(_REPO_ROOT, "offsets_cache.json")

# Pointer-history rollover: keep the previous N offsets_cache files so users
# on an older Roblox build can fall back to a matching pointer set.
_HISTORY_MAX = 10  # absolute upper bound; user setting is clamped to this
DUMP_KEEP_DEFAULT = 1  # a dump is ~2.9 MB, so extra copies are not free
_HISTORY_PREFIX = "offsets_cache_v"

def _history_path(idx: int) -> str:
    return os.path.join(user_data_dir(), f"{_HISTORY_PREFIX}{idx}.json")

def _dump_keep() -> int:
    """How many offset dumps to keep on disk, counting the current one.

    # Wait/retention cap for older build pointer caches.
    1 (the default) means a new dump replaces the previous one, which is the
    whole storage cost. Higher values keep older builds beside it so a user
    on a slower Roblox channel can reuse a prior local dump without re-scanning.
    """
    try:
        from src.utils.config import Config
        count = int(Config.load_settings().get("offset_dump_keep",
                                               DUMP_KEEP_DEFAULT))
        return max(1, min(count, _HISTORY_MAX))
    except Exception:
        return DUMP_KEEP_DEFAULT


# ───────────────────────── safety constants ─────────────────────────

HPP_MAX_BYTES = 5 * 1024 * 1024

RVA_MIN = 0x100000
RVA_MAX = 0x10000000

STRUCT_OFF_MIN = 0x100000
STRUCT_OFF_MAX = 0x10000000

# Baseline sanity guard: a valid FFlags header has thousands of entries.
MIN_VALID_FLAGS = 500

# Matches BOTH C++ offset header layouts: optional `inline constexpr ` before `uintptr_t NAME = 0x...`.
_RX_UINTPTR = re.compile(
    rb'(?:inline\s+constexpr\s+)?uintptr_t\s+([A-Za-z_][A-Za-z0-9_]{0,127})\s*=\s*0x([0-9a-fA-F]{1,8})'
)

# Format A: nested `namespace FFlagList { ... }` block.
_RX_FFLAGLIST_NAMESPACE = re.compile(
    rb'namespace\s+FFlagList\s*\{([\s\S]{0,65536}?)\}', re.MULTILINE
)

# Format B: `namespace FFlagOffsets { uintptr_t FFlagList = ...; uintptr_t ValueGetSet = ...; uintptr_t FlagToValue = ...; }`
# We capture the FFlagOffsets body to find the three sibling vars.
_RX_FFLAGOFFSETS_NAMESPACE = re.compile(
    rb'namespace\s+FFlagOffsets\s*\{([\s\S]{0,65536}?)\}', re.MULTILINE
)

# Format B struct member name -> canonical (Format A) name
_STRUCT_ALIASES = {
    "FFlagList": "Pointer",       # the actual pointer offset
    "ValueGetSet": "ToFlag",       # Format A calls it ToFlag
    "FlagToValue": "ToValue",      # Format A calls it ToValue
}

# Embedded ClientVersion string + header `Roblox Version:` line when present.
_RX_CLIENT_VERSION = re.compile(rb'ClientVersion\s*=\s*"([^"]+)"')
_RX_HEADER_VERSION = re.compile(rb'Roblox Version\s*:\s*(version-[0-9a-fA-F]+)')


# ───────────────────────── module cache ─────────────────────────

_session_cache: Optional[dict] = None
_last_source_id: Optional[str] = None
_last_baseline_stale: bool = False
# Build version the offsets target (e.g. version-xxxx) from the last load —
# the "needed" version shown in the UI version-status bar.
_last_source_build: Optional[str] = None


def reset_cache():
    global _session_cache, _last_source_id, _last_baseline_stale, _last_source_build
    _session_cache = None
    _last_source_id = None
    _last_baseline_stale = False
    _last_source_build = None


def last_source_id() -> Optional[str]:
    """The source ID of the most recent successful load_offsets call."""
    return _last_source_id


def last_source_build() -> Optional[str]:
    """Build version (version-xxxx) the current offsets target, or None."""
    return _last_source_build


def session_layout() -> dict:
    """Snapshot of the offset layout currently in use, for the status panel.

    `generated_at` comes from the disk cache, which is written on every fresh
    load, so for a local scan it is the time of that scan.
    """
    structs = (_session_cache or {}).get("structs") or {}
    flags = (_session_cache or {}).get("flags") or {}
    generated_at = 0
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            generated_at = int(json.load(f).get("generated_at") or 0)
    except Exception:
        pass
    return {
        "pointer": int(structs.get("Pointer") or 0),
        "to_flag": int(structs.get("ToFlag") or 0),
        "to_value": int(structs.get("ToValue") or 0),
        "flag_count": len(flags),
        "generated_at": generated_at,
    }


def cached_status() -> dict:
    """Return metadata from ``offsets_cache.json`` without resolving RVAs."""
    _migrate_legacy_cache_if_needed()
    out = {
        "exists": False,
        "build_version": None,
        "source": None,
        "flag_count": 0,
        "generated_at": 0,
    }
    if not os.path.isfile(CACHE_PATH):
        return out
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        out["exists"] = True
        bv = data.get("source_build_version") or data.get("build_version") or None
        out["build_version"] = bv if isinstance(bv, str) and bv else None
        src = data.get("source") or None
        out["source"] = src if isinstance(src, str) and src else None
        out["flag_count"] = len(data.get("flags") or {})
        out["generated_at"] = int(data.get("generated_at") or 0)
    except Exception:
        pass
    return out


def adopt_discovery(flags: dict, structs: dict, base_addr: int,
                    build_version: str) -> None:
    """Publish a scan's result as the offsets in use, and persist it.

    The Dumper runs its scan on a worker thread so the UI can animate real
    counts; this is how that result re-enters the normal path instead of
    living off to one side.
    """
    global _session_cache, _last_source_id, _last_source_build, _last_baseline_stale
    _session_cache = {"base_addr": base_addr, "flags": flags, "structs": structs}
    _last_source_id = SRC_LIVE_DISCOVERY
    _last_source_build = build_version or None
    _last_baseline_stale = False
    _write_disk_cache(flags, structs, build_version, base_addr,
                      source_build_version=build_version)


def session_flags() -> dict:
    """The live flag dict for the loaded offsets, or {}. Mutable on purpose:
    the value read fills each entry in place."""
    return (_session_cache or {}).get("flags") or {}


EXPORT_FORMATS = ("hpp", "json", "txt")


def export_offsets(fmt: str = "hpp") -> Optional[str]:
    """Render the offsets currently in use as text, or None when nothing is
    loaded. Mirrors the shape of the published dumps so the output drops into
    the same tooling."""
    if fmt not in EXPORT_FORMATS:
        return None
    cache = _session_cache or {}
    flags = cache.get("flags") or {}
    structs = cache.get("structs") or {}
    base_addr = cache.get("base_addr") or 0
    if not flags:
        return None

    rows = sorted(
        ((info.get("full_name") or clean), info["abs_addr"] - base_addr,
         info.get("value"), info.get("type", "unknown"))
        for clean, info in flags.items()
    )
    valued = sum(1 for r in rows if r[2] is not None)
    build = _last_source_build or "unknown"
    source = _last_source_id or "unknown"
    note = (f"Values read from the client: {valued} of {len(rows)}" if valued
            else "Values not read (use Read values on the Dumper tab)")

    if fmt == "json":
        return json.dumps({
            "build_version": build,
            "source": source,
            "generated_at": int(time.time()),
            "values_read": valued,
            "struct_offsets": {k: f"0x{v:x}" for k, v in structs.items()},
            "flags": {
                name: ({"rva": f"0x{rva:x}", "type": ftype, "value": value}
                       if value is not None else
                       {"rva": f"0x{rva:x}", "type": ftype})
                for name, rva, value, ftype in rows
            },
        }, indent=2)

    if fmt == "txt":
        head = [f"# Roblox Version: {build}", f"# Source: {source}",
                f"# {note}", ""]
        head += [f"{k} = 0x{v:x}" for k, v in structs.items()]
        head.append("")
        for name, rva, value, _ftype in rows:
            line = f"{name} = 0x{rva:x}"
            if value is not None:
                line += f"    # = {value!r}"
            head.append(line)
        return "\n".join(head) + "\n"

    lines = [
        "#pragma once",
        "#include <cstdint>",
        "",
        f"// Roblox Version: {build}",
        f"// Source: {source}",
        f"// {note}",
        "",
        "namespace FFlagOffsets {",
        "    namespace FFlagList {",
    ]
    lines += [f"        inline constexpr uintptr_t {k} = 0x{v:x};"
              for k, v in structs.items()]
    lines += ["    }", ""]
    for name, rva, value, _ftype in rows:
        line = f"    inline constexpr uintptr_t {name} = 0x{rva:x};"
        if value is not None:
            # A trailing comment keeps the header compilable while still
            # carrying what the flag held.
            line += f"  // {value!r}"
        lines.append(line)
    lines += ["}", ""]
    return "\n".join(lines)


def is_baseline_stale() -> bool:
    """True when known flag names currently rely on the offline bundled baseline."""
    return _last_baseline_stale or _last_source_id == SRC_BUNDLED


# ───────────────────────── parse ─────────────────────────

def _extract_struct_offsets(body: bytes) -> tuple[dict, bytes]:
    """Pull the FFlagList struct member offsets out of the body and return them
    plus the body with the struct region stripped (so flag parsing doesn't
    double-count them).

    Supports both formats:
      A) nested `namespace FFlagList { ... }`
      B) flat siblings inside `namespace FFlagOffsets { uintptr_t FFlagList = ...; }`

    Returns (struct_offsets, body_without_struct_region). struct_offsets keys
    are normalized to the canonical Format A names (Pointer/ToFlag/ToValue).
    """
    struct_offsets: dict[str, int] = {}

    # Format A: nested FFlagList namespace
    m_a = _RX_FFLAGLIST_NAMESPACE.search(body)
    if m_a:
        block = m_a.group(1)
        for nm_b, hx_b in _RX_UINTPTR.findall(block):
            try:
                nm = nm_b.decode("ascii")
            except UnicodeDecodeError:
                continue
            try:
                off = int(hx_b, 16)
            except ValueError:
                continue
            if STRUCT_OFF_MIN <= off <= STRUCT_OFF_MAX:
                struct_offsets.setdefault(nm, off)
        return struct_offsets, _RX_FFLAGLIST_NAMESPACE.sub(b"", body)

    # Format B: siblings inside FFlagOffsets namespace. Pull only the three
    # known struct members so we don't pollute flag_offsets with them.
    m_b = _RX_FFLAGOFFSETS_NAMESPACE.search(body)
    if not m_b:
        return struct_offsets, body
    region = m_b.group(1)
    for nm_b, hx_b in _RX_UINTPTR.findall(region):
        try:
            nm = nm_b.decode("ascii")
        except UnicodeDecodeError:
            continue
        canonical = _STRUCT_ALIASES.get(nm)
        if not canonical:
            continue
        try:
            off = int(hx_b, 16)
        except ValueError:
            continue
        if STRUCT_OFF_MIN <= off <= STRUCT_OFF_MAX:
            struct_offsets.setdefault(canonical, off)
    # Strip only the FFlagOffsets namespace so we don't re-parse its members as flags.
    stripped = _RX_FFLAGOFFSETS_NAMESPACE.sub(b"", body)
    return struct_offsets, stripped


def _parse_hpp(body: bytes, base_addr: int) -> tuple[dict, dict]:
    """Parse FFlags.hpp body into (flag_offsets, struct_offsets)."""
    struct_offsets, stripped = _extract_struct_offsets(body)
    flag_offsets: dict = {}

    rejected_range = 0
    for nm_b, hx_b in _RX_UINTPTR.findall(stripped):
        try:
            ident = nm_b.decode("ascii")
        except UnicodeDecodeError:
            continue
        try:
            rva = int(hx_b, 16)
        except ValueError:
            continue
        if rva < RVA_MIN or rva > RVA_MAX:
            rejected_range += 1
            continue
        clean = clean_flag_name(ident)
        if clean in flag_offsets:
            continue
        flag_offsets[clean] = {
            "abs_addr": base_addr + rva,
            "full_name": ident,
            "type": infer_type_from_name(ident) or "unknown",
            "source": SRC_LIVE_DISCOVERY,
        }

    if rejected_range:
        log(f"[*] Parser: rejected {rejected_range} entries with out-of-range RVA", (180, 180, 180))
    return flag_offsets, struct_offsets


def _parse_hpp_known_names_only(body: bytes) -> dict[str, str]:
    """Build {stripped_identifier: type} for UI without a process base."""
    _, stripped = _extract_struct_offsets(body)
    out: dict[str, str] = {}
    for nm_b, hx_b in _RX_UINTPTR.findall(stripped):
        try:
            ident = nm_b.decode("ascii")
        except UnicodeDecodeError:
            continue
        try:
            rva = int(hx_b, 16)
        except ValueError:
            continue
        if rva < RVA_MIN or rva > RVA_MAX:
            continue
        out[ident] = infer_type_from_name(ident) or "unknown"
    return out


def _extract_client_version(body: bytes) -> Optional[str]:
    m = _RX_CLIENT_VERSION.search(body)
    if m:
        try:
            return m.group(1).decode("ascii", errors="ignore")
        except Exception:
            return None
    m = _RX_HEADER_VERSION.search(body)
    if m:
        try:
            return m.group(1).decode("ascii", errors="ignore")
        except Exception:
            return None
    return None


def _validate_parsed(flags: dict, structs: dict) -> bool:
    """Reject empty or incomplete discovery/cache payloads."""
    return len(flags) >= MIN_VALID_FLAGS and bool(structs.get("Pointer"))


# ───────────────────────── local discovery ─────────────────────────


def _discovery_enabled() -> bool:
    """Mirrors _dump_keep: tolerate a missing Config."""
    try:
        from src.utils.config import Config
        return bool(Config.load_settings().get("offset_discovery_enabled", True))
    except Exception:
        return True


def _run_live_discovery(reader, base_addr: int) -> tuple[dict, dict]:
    """Scan the attached client for its own offsets. ({}, {}) on any failure —
    the caller falls through to the network chain."""
    if reader is None:
        return {}, {}
    try:
        from src.core.roblox_manager import _mem_lock
        from src.core import offset_discovery
        module_size = int(getattr(reader, "module_size", 0) or 0)
        with _mem_lock:
            return offset_discovery.discover_offsets(reader, base_addr, module_size)
    except Exception as e:
        log(f"[discovery] local scan error: {type(e).__name__}", (255, 200, 100))
        return {}, {}


# ───────────────────────── source chain ─────────────────────────


def _load_chain(base_addr: int, build_version: str, reader=None,
                force_discovery: bool = False) -> tuple[dict, dict, Optional[str], str, bool]:
    """Resolve offsets purely from local dumps and live memory discovery.

    Returns (flags, structs, source_build, source_id, baseline_stale).
    Never calls external offset APIs and never serves stale baseline RVAs.
    """
    if force_discovery:
        d_flags, d_structs = _run_live_discovery(reader, base_addr)
        if _validate_parsed(d_flags, d_structs):
            return d_flags, d_structs, (build_version or None), SRC_LIVE_DISCOVERY, False
        return {}, {}, None, "", False

    # 1. Warm path: disk cache already matches the running build.
    c_flags, c_structs, c_build = _load_from_disk_cache(base_addr, build_version)
    # An unknown running build cannot prove the cache belongs to it, and
    # wrong-build RVAs would write into the wrong memory: rescan instead.
    if c_flags and c_structs.get("Pointer"):
        if build_version and c_build == build_version:
            return c_flags, c_structs, c_build, SRC_DISK_CACHE, False

    # 2. Pointer history rollover: check retained dumps for this build.
    if build_version:
        hist_flags, hist_structs, hist_build = _load_from_history(base_addr, build_version)
        if hist_flags and hist_structs.get("Pointer"):
            return hist_flags, hist_structs, hist_build, SRC_OLDER_DUMP, False

    # 3. Live local discovery directly from the running Roblox client.
    if _discovery_enabled() and reader is not None:
        d_flags, d_structs = _run_live_discovery(reader, base_addr)
        if _validate_parsed(d_flags, d_structs):
            return d_flags, d_structs, (build_version or None), SRC_LIVE_DISCOVERY, False

    return {}, {}, None, "", False


# ───────────────────────── disk cache I/O ─────────────────────────

def _migrate_legacy_cache_if_needed() -> None:
    """One-shot copy of the old in-repo cache to the per-user location."""
    try:
        if os.path.isfile(CACHE_PATH):
            return
        if not os.path.isfile(_LEGACY_CACHE_PATH):
            return
        shutil.copy2(_LEGACY_CACHE_PATH, CACHE_PATH)
        log(f"[*] Migrated legacy cache -> {CACHE_PATH}", (180, 180, 180))
    except Exception as e:
        log(f"[!] Cache migration failed: {type(e).__name__}", (255, 200, 100))


def _history_build(path: str) -> str:
    """The Roblox build a history slot was dumped from, or "" if unreadable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return ""
    return data.get("source_build_version") or data.get("build_version") or ""


def _drop_history_for_build(build: str, count: int) -> None:
    """Delete history slots dumped from `build`, then close the gaps so the
    slots stay contiguous (v1 is always the newest kept dump)."""
    if not build:
        return
    kept = []
    for i in range(1, count):
        path = _history_path(i)
        if not os.path.isfile(path):
            continue
        if _history_build(path) == build:
            try:
                os.remove(path)
                log(f"[+] Replaced the older dump for build {build}", (150, 200, 255))
            except OSError:
                kept.append(path)
            continue
        kept.append(path)
    # Re-pack: whatever survived moves down into v1..vN with no holes.
    for new_i, path in enumerate(kept, start=1):
        dst = _history_path(new_i)
        if os.path.abspath(path) != os.path.abspath(dst):
            try:
                os.replace(path, dst)
            except OSError:
                pass


def _rotate_history_if_needed(new_source_build: str) -> None:
    """Before overwriting CACHE_PATH, if the existing cache is from a DIFFERENT
    Roblox build AND more than one dump is being kept, rotate it into an older
    slot so users on an older build can still find a matching pointer set.
    """
    count = _dump_keep()
    if count <= 1:
        return
    # A rescan replaces, never duplicates: a history slot holding the build we
    # are about to write is stale the moment the new dump lands, so drop it
    # first. Without this, scanning A, then B, then A again leaves the old A in
    # a history slot beside the fresh one.
    _drop_history_for_build(new_source_build, count)
    if not os.path.isfile(CACHE_PATH):
        return
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            current = json.load(f)
    except Exception:
        return
    cur_source = current.get("source_build_version") or current.get("build_version") or ""
    if not cur_source or cur_source == new_source_build:
        return  # same build, no rotation needed
    # Shift _v1 -> _v2, _v2 -> _v3, ..., drop anything past `count`.
    try:
        # Delete the oldest slot first if it exists
        oldest = _history_path(count - 1)
        if os.path.isfile(oldest):
            os.remove(oldest)
        # Now shift each backwards
        for i in range(count - 2, 0, -1):
            src = _history_path(i)
            dst = _history_path(i + 1)
            if os.path.isfile(src):
                os.replace(src, dst)
        # Move CACHE_PATH -> _v1
        os.replace(CACHE_PATH, _history_path(1))
        log(f"[+] Rotated pointer cache (build {cur_source}) into history slot v1", (150, 200, 255))
    except Exception as e:
        log(f"[!] Pointer history rotation failed: {type(e).__name__}", (255, 200, 100))


def _write_disk_cache(merged_flags: dict, struct_offsets: dict, build_version: str,
                      base_addr: int, source_build_version: Optional[str] = None) -> None:
    """Persist RVA map for offline warm start. Atomic via tmp + rename."""
    _rotate_history_if_needed(source_build_version or build_version)
    tmp_path = CACHE_PATH + ".tmp"
    try:
        flags_rva = {}
        for clean, info in merged_flags.items():
            rva = info["abs_addr"] - base_addr
            if rva < RVA_MIN or rva > RVA_MAX:
                continue
            flags_rva[clean] = {
                "rva": f"0x{rva:X}",
                "full_name": info["full_name"],
                "type": info["type"],
                "source": info.get("source", SRC_LIVE_DISCOVERY),
            }
        cache = {
            "schema_version": 1,
            "source": SRC_LIVE_DISCOVERY,
            "build_version": build_version,
            "source_build_version": source_build_version or "",
            "generated_at": int(time.time()),
            "struct_offsets": {k: f"0x{v:X}" for k, v in struct_offsets.items()},
            "flags": flags_rva,
        }
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp_path, CACHE_PATH)
    except Exception as e:
        log(f"[!] Cache write failed: {type(e).__name__}", (255, 200, 100))
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass


def _load_from_disk_cache(base_addr: int, build_version: str) -> tuple[dict, dict, Optional[str]]:
    """Reconstruct offsets from cache. Returns (flags, structs, source_build)."""
    _migrate_legacy_cache_if_needed()
    if not os.path.isfile(CACHE_PATH):
        return {}, {}, None
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log(f"[!] Disk cache read failed: {type(e).__name__}", (255, 200, 100))
        return {}, {}, None

    struct_offsets = {}
    for name, hex_s in data.get("struct_offsets", {}).items():
        if isinstance(hex_s, str) and hex_s.startswith("0x"):
            try:
                struct_offsets[name] = int(hex_s, 16)
            except ValueError:
                pass

    flags = {}
    for clean, info in data.get("flags", {}).items():
        if not isinstance(info, dict):
            continue
        rva_s = info.get("rva", "")
        try:
            rva = int(rva_s, 16) if isinstance(rva_s, str) else int(rva_s)
        except (TypeError, ValueError):
            continue
        if rva < RVA_MIN or rva > RVA_MAX:
            continue
        fn = info.get("full_name", clean)
        flags[clean] = {
            "abs_addr": base_addr + rva,
            "full_name": fn,
            "type": info.get("type", infer_type_from_name(fn) or "unknown"),
            "source": info.get("source", "cache"),
        }

    bv = data.get("build_version", "")
    source_bv = data.get("source_build_version", "")
    if source_bv and build_version and source_bv != build_version:
        log(
            f"[!] CACHE SOURCE VERSION MISMATCH: running '{build_version}' but cached source is '{source_bv}'.",
            (255, 120, 120),
        )
    if bv and build_version and bv != build_version:
        log(
            f"[!] Cache build '{bv}' differs from running '{build_version}' - addresses may be wrong",
            (255, 200, 100),
        )
    elif flags:
        log(f"[+] Loaded {len(flags)} flags from disk cache", (100, 255, 200))
    return flags, struct_offsets, (source_bv or None)


def _load_from_history(base_addr: int, build_version: str) -> tuple[dict, dict, Optional[str]]:
    """Walk through offsets_cache_v1.json, _v2.json, ... and return the first
    one whose source_build_version matches `build_version`. Empty if none match
    or only one dump is kept."""
    count = _dump_keep()
    if count <= 1:
        return {}, {}, None
    # count includes the current dump, so there are count-1 older slots.
    for idx in range(1, count):
        path = _history_path(idx)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        src_bv = data.get("source_build_version") or data.get("build_version") or ""
        if src_bv != build_version:
            continue
        # Match — reconstruct flags/structs from this historical cache.
        struct_offsets = {}
        for name, hex_s in data.get("struct_offsets", {}).items():
            if isinstance(hex_s, str) and hex_s.startswith("0x"):
                try:
                    struct_offsets[name] = int(hex_s, 16)
                except ValueError:
                    pass
        flags = {}
        for clean, info in data.get("flags", {}).items():
            if not isinstance(info, dict):
                continue
            rva_s = info.get("rva", "")
            try:
                rva = int(rva_s, 16) if isinstance(rva_s, str) else int(rva_s)
            except (TypeError, ValueError):
                continue
            if rva < RVA_MIN or rva > RVA_MAX:
                continue
            fn = info.get("full_name", clean)
            flags[clean] = {
                "abs_addr": base_addr + rva,
                "full_name": fn,
                "type": info.get("type", infer_type_from_name(fn) or "unknown"),
                "source": info.get("source", "history"),
            }
        if flags:
            log(f"[+] Loaded {len(flags)} flags from pointer history slot v{idx} (build {src_bv})", (100, 255, 200))
            return flags, struct_offsets, src_bv
    return {}, {}, None


def _known_names_from_disk_cache() -> tuple[dict[str, str], Optional[str]]:
    """UI preset list when offline: derive from cached flags only.

    Returns (names_by_full_ident, source_build_version_or_None). The build
    version comes from the cache header if present, so callers can seed the
    session-level "build the offsets target" marker on a warm start with no
    network.
    """
    _migrate_legacy_cache_if_needed()
    if not os.path.isfile(CACHE_PATH):
        return {}, None
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}, None
    out = {}
    for clean, info in data.get("flags", {}).items():
        if isinstance(info, dict):
            fn = info.get("full_name", clean)
            if isinstance(fn, str):
                out[fn] = info.get("type", infer_type_from_name(fn) or "unknown")
    cache_build = data.get("source_build_version") or data.get("build_version") or None
    if not isinstance(cache_build, str) or not cache_build:
        cache_build = None
    return out, cache_build


# ───────────────────────── public API ─────────────────────────

def load_offsets(base_addr: int, build_version: str,
                 user_flag_clean_names: Optional[set[str]] = None,
                 reader=None, force_discovery: bool = False) -> tuple[dict, dict]:
    """Load offsets via the fallback chain.

    user_flag_clean_names is ignored (kept for API compatibility); always loads
    full source map.

    reader is the attached RobloxManager, threaded through so local discovery
    can read the client's memory. Omit it and the local scan is skipped.
    """
    global _session_cache, _last_source_id, _last_baseline_stale, _last_source_build
    if (not force_discovery and _session_cache is not None
            and _session_cache.get("base_addr") == base_addr):
        return _session_cache["flags"], _session_cache["structs"]

    flags, structs, source_build, source_id, baseline_stale = _load_chain(
        base_addr, build_version, reader=reader, force_discovery=force_discovery)

    _last_source_id = source_id or None
    _last_baseline_stale = baseline_stale
    _last_source_build = source_build or None

    if flags or structs:
        log(
            f"[OK] Offsets source: {source_id or 'none'}, "
            f"build={source_build or 'unknown'}, flags={len(flags)}",
            (100, 255, 200),
        )
    else:
        log("[!] All offset sources failed - FFM cannot apply flags", (255, 100, 100))

    _session_cache = {"base_addr": base_addr, "flags": flags, "structs": structs}

    # Only persist when we got a fresh body. Don't echo cache back to itself
    # and don't persist the bundled baseline as if it were a fresh fetch.
    if (flags or structs) and source_id not in (SRC_DISK_CACHE, SRC_BUNDLED, ""):
        _write_disk_cache(flags, structs, build_version, base_addr, source_build_version=source_build)

    return flags, structs


def load_known_flag_names() -> dict[str, str]:
    """Known-flag list for UI: name+type only, no process base required.

    Reads the user's local self-dump disk cache first, falling back to the
    bundled ``FFlags_baseline.hpp`` strictly for offline name/type discovery
    before the first dump exists. Never calls external offset APIs and never
    treats the bundled baseline's build tag as a live dump build.
    """
    global _last_source_build, _last_source_id, _last_baseline_stale

    local, cache_build = _known_names_from_disk_cache()
    if local:
        log(f"[+] Known names from the local dump: {len(local)}", (100, 255, 100))
        if _last_source_build is None and cache_build:
            _last_source_build = cache_build
        if not _last_source_id:
            _last_source_id = SRC_DISK_CACHE
        return local

    body = offset_sources.read_bundled_baseline()
    if body:
        names = _parse_hpp_known_names_only(body)
        if len(names) >= MIN_VALID_FLAGS:
            log(f"[+] Known names from {SRC_BUNDLED} catalog: {len(names)}", (180, 220, 255))
            if not _last_source_id:
                _last_source_id = SRC_BUNDLED
            _last_baseline_stale = True
            return names
        log(f"[!] {SRC_BUNDLED}: only {len(names)} names", (255, 200, 100))

    log("[!] No local dump or catalog available - run Self-Dumper to populate flags", (255, 180, 100))
    return {}
