"""Read the FFlag offset map out of the running Roblox client's memory.

EDUCATIONAL PURPOSES ONLY.
This module exists for educational and research purposes only. Nothing here is
a recommendation to violate Roblox's Terms of Service.

Credits: the discovery technique originates with
https://github.com/NtReadVirtualMemory/Roblox-FFlag-Dumper and was adapted by
theo (https://imtheo.lol). This is an independent Python implementation of the
described behaviour, not a translation of their code.

How it works. The client keeps its FFlag registry as a doubly-linked list
hanging off a small static structure whose first field is the float 1.0f
(0x3F800000) used as a layout marker. Walking the module image for a pointer to
such a structure finds the list; walking the list finds every flag by name; and
for one flag whose published value is known, a bounded search over the node and
its getter recovers where the value pointer lives. Every other flag's value
address then follows from the same two field offsets.

The public surface is one function. `reader` is any object exposing
`read_memory_external(addr, size, allow_partial=False)` and
`query_region(addr)`, which `RobloxManager` already does.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import struct
import time
from typing import Optional

from src.utils.helpers import clean_flag_name, infer_type_from_name
from src.utils.logger import log
from src.utils.paths import user_data_dir


# ───────────────────────── layout constants ─────────────────────────

# Range check only; a successful read is what proves a page is accessible.
MIN_ADDR = 0x10000
MAX_ADDR = 0x00007FFFFFFFFFFF

MAX_STRING_LEN = 15000
# Runaway guard only; a cycle is caught by the visited set. Generous because
# the list holds every registered flag, not just the ones worth exporting, and
# overrunning it fails the whole walk.
MAX_NODES = 1 << 18

# First field of the map structure: the bit pattern of the float 1.0f. Read as
# a full qword on purpose, so the upper half must be zero too; a 4-byte compare
# here matches far too much data.
MAP_MARKER = 0x3F800000

# List node field offsets.
NODE_NEXT = 0x00
NODE_PREV = 0x08
NODE_NAME = 0x10

# Bounded search windows for the value-pointer layout.
GETTER_OFF_RANGE = range(0x20, 0x100, 8)
VALUE_OFF_RANGE = range(0x000, 0x300, 8)

# The descriptor carries a packed tag: the high dword is the kind of flag and
# the low dword is its scope. Together they give the type AND the published
# prefix, neither of which is in the name -- Roblox stores the bare name, so a
# dump taken without this reads every flag as an untyped integer.
TYPE_TAG_RANGE = range(0x80, 0xC8, 8)
KIND_TO_TYPE = {1: "int", 2: "string", 3: "int", 4: "bool", 5: "float"}
# What a type label may say. A value cannot be read without one of these.
KNOWN_VALUE_TYPES = frozenset({"bool", "int", "float", "string"})
KIND_TO_WORD = {1: "Log", 2: "String", 3: "Int", 4: "Flag", 5: "Float"}
SCOPE_TO_PREFIX = {1: "F", 2: "DF", 4: "SF"}

PAGE = 0x1000
CHUNK = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 60.0

# Passes over the flag list before giving up. A pass costs about a second and
# the common reason one fails is the client editing the list mid-walk.
WALK_ATTEMPTS = 3

# Candidate pointer values already ruled out. Deduplicating saves most of the
# reads, because the same pointer appears many times in image data. Bounded so
# a full-image scan cannot grow it without limit.
MAX_TESTED = 2_000_000

# Fallback module size when the loader could not learn the real one. Matches the
# generous bound find_pattern already uses.
FALLBACK_MODULE_SIZE = 300 * 1024 * 1024

# (flag name, published value). A single match is enough, so more entries just
# means Roblox retuning any one of these values does not blind the scan.
#
# Chosen from the names present in both the published client settings and the
# bundled baseline, preferring structural limits over tunables and distinctive
# values over 0/1 (which match far too much memory in the inner search).
# Refreshable without a new build: drop a probes.json next to the other
# FFM files (see _probes_file) and it is used instead of these.
DEFAULT_PROBES = [
    ("BatchThumbnailMinWaitMs", 15),
    ("VideoCaptureMaxLongSide", 9999999),
    ("MaxClients", 1023),
    ("SendGameServerDataMaxLen", 8092),
    ("MaxPlayers", 700),
    ("MaxParallelSchemaVersions", 100),
    ("LuaAppChatMaxMessageLength", 200),
    ("CacheMinTTLSeconds", 300),
]

_PROBE_NAME_RX = re.compile(r"^[A-Za-z0-9_]{1,128}$")
_INT32_MIN = -(2 ** 31)
_INT32_MAX = 2 ** 31 - 1

# Inline boolean entries store their value as text next to the getter instead of
# pointing into the image. They carry no module-relative address, so the walk
# skips them.
_INLINE_BOOLS = (b"True", b"False")


# How often the walk reports progress. Every node would be wasted work --
# nothing polls faster than this -- while a larger step makes the counter
# visibly stutter.
PROGRESS_EVERY = 64


def _reporter(progress):
    """Wrap a caller's progress callback so a bad one cannot break a scan."""
    if progress is None:
        return lambda **_kw: None

    def report(**kw):
        try:
            progress(kw)
        except Exception:
            pass
    return report


class DiscoveryAborted(Exception):
    """Raised internally when the deadline expires or the caller cancels."""


# ───────────────────────── reads ─────────────────────────

def _read_u64(reader, addr: int) -> Optional[int]:
    if not _is_valid(addr):
        return None
    raw = reader.read_memory_external(addr, 8)
    if raw is None or len(raw) != 8:
        return None
    return struct.unpack("<Q", raw)[0]


def _read_i32(reader, addr: int) -> Optional[int]:
    if not _is_valid(addr):
        return None
    raw = reader.read_memory_external(addr, 4)
    if raw is None or len(raw) != 4:
        return None
    return struct.unpack("<i", raw)[0]


def _is_valid(addr: int) -> bool:
    return MIN_ADDR <= addr <= MAX_ADDR


def _read_typed_value(reader, addr: int, flag_type: Optional[str]):
    """Read a flag's live value, mirroring exactly how FFM writes each type
    (roblox_manager.write_flag_at_address): bool is one byte, int a signed
    32-bit, float a single, string a std::string.

    Returned at dump time, so for a client FFM has not written to yet this is
    the value Roblox itself shipped. None when the type is unknown or the read
    fails; a missing value is never worth failing the flag over.
    """
    try:
        if flag_type == "bool":
            raw = reader.read_memory_external(addr, 1)
            return None if raw is None or len(raw) != 1 else bool(raw[0])
        if flag_type == "int":
            return _read_i32(reader, addr)
        if flag_type == "float":
            raw = reader.read_memory_external(addr, 4)
            if raw is None or len(raw) != 4:
                return None
            return round(struct.unpack("<f", raw)[0], 6)
        if flag_type == "string":
            raw = _read_std_string(reader, addr)
            if raw is None:
                return None
            return raw.decode("utf-8", errors="replace")
        # Unknown type: refuse. Reading four bytes and calling it an int was
        # wrong for every type except int -- a bool is one byte so the other
        # three came from whatever sits next to it, a string returned the low
        # half of its buffer pointer, and a float returned its raw bit
        # pattern. Those landed in the defaults store as if they were real,
        # which is what made Revert to Default write nonsense. Only a flag
        # whose type came off the descriptor gets a value.
        return None
    except Exception:
        return None


def _read_window(reader, addr: int, sizes=(0x300, 0x100, 0x40),
                 allow_partial: bool = True) -> Optional[bytes]:
    """Read the largest accessible contiguous prefix starting at `addr`."""
    if not _is_valid(addr):
        return None
    for size in sizes:
        raw = reader.read_memory_external(addr, size, allow_partial=allow_partial)
        if raw and len(raw) >= 8:
            return raw
    return None


def _decode_std_string_buf(reader, raw: bytes) -> Optional[bytes]:
    """Decode a 32-byte x64 MSVC std::string buffer, reading heap storage if needed."""
    if not raw or len(raw) < 32:
        return None
    length, capacity = struct.unpack_from("<QQ", raw, 0x10)
    if length > MAX_STRING_LEN or length > capacity:
        return None

    if capacity < 16:
        if capacity != 15 or length >= 16 or raw[length] != 0:
            return None
        return raw[:length]

    data_addr = struct.unpack_from("<Q", raw, 0)[0]
    if not _is_valid(data_addr):
        return None
    buf = reader.read_memory_external(data_addr, length + 1)
    if buf is None or len(buf) != length + 1 or buf[-1] != 0:
        return None
    return buf[:length]


def _read_std_string(reader, addr: int) -> Optional[bytes]:
    """Read the x64 MSVC std::string layout: 16 bytes of storage, then an
    8-byte length, then an 8-byte capacity. Capacity, not length, decides
    whether the characters live inline, because a heap string that was resized
    down keeps its heap capacity.

    Returns the raw bytes (never decoded, so a name is never silently
    mangled) or None when the address does not hold a usable string.
    """
    raw = reader.read_memory_external(addr, 32)
    return _decode_std_string_buf(reader, raw)


# ───────────────────────── scan controls ─────────────────────────

def _make_guard(deadline: Optional[float], cancel):
    """Return a no-argument callable that raises DiscoveryAborted once the
    deadline has passed or the cancel event is set."""
    def guard():
        if cancel is not None and cancel.is_set():
            raise DiscoveryAborted("cancelled")
        if deadline is not None and time.monotonic() > deadline:
            raise DiscoveryAborted("timeout")
    return guard


# ───────────────────────── probes ─────────────────────────

def _probes_file() -> str:
    return os.path.join(user_data_dir(), "probes.json")


def _load_probe_file() -> Optional[list]:
    """Read the refreshable probe list written by the add-on. Rejects the whole
    file on any bad entry rather than using part of it."""
    path = _probes_file()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log(f"[discovery] probe list unreadable ({type(e).__name__}), using defaults",
            (255, 200, 100))
        return None
    if not isinstance(data, list) or not data:
        log("[discovery] probe list has the wrong schema, using defaults", (255, 200, 100))
        return None
    out = []
    for entry in data:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            log("[discovery] probe list rejected: bad entry shape", (255, 200, 100))
            return None
        name, value = entry
        if not isinstance(name, str) or not _PROBE_NAME_RX.match(name):
            log("[discovery] probe list rejected: bad flag name", (255, 200, 100))
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            log("[discovery] probe list rejected: value is not an integer", (255, 200, 100))
            return None
        if value < _INT32_MIN or value > _INT32_MAX:
            log("[discovery] probe list rejected: value out of range", (255, 200, 100))
            return None
        out.append((name, value))
    return out


def resolve_probes(probes=None) -> dict:
    """Return {name_bytes: expected_value}. Explicit probes win, then a
    probes.json in the FFM data folder, then the built-in defaults.

    The file is the escape hatch for the one thing that can go stale without a
    code change: Roblox retuning a published value. It needs no downloader --
    writing the file is enough."""
    chosen = probes if probes else (_load_probe_file() or DEFAULT_PROBES)
    return {name.encode("latin-1"): int(value) for name, value in chosen}


# ───────────────────────── region map ─────────────────────────

def _is_readable(region: dict) -> bool:
    """Committed, and neither PAGE_NOACCESS (0x01) nor PAGE_GUARD (0x100)."""
    if region.get("state") != 0x1000:
        return False
    return not ((region.get("protect") or 0) & 0x101)


def _is_writable_image(region: dict) -> bool:
    """MEM_IMAGE with a protection that allows writes. The map pointer slot
    lives in writable image data, so these regions are scanned first."""
    return (region.get("type") == 0x1000000
            and bool((region.get("protect") or 0) & 0xCC))


def _walk_regions(reader, start: int, end: int, guard):
    """Yield every region dict between start and end. Caps the iteration count
    so a zero-size region can never spin forever."""
    cursor = start
    for _ in range(100000):
        if cursor >= end:
            return
        guard()
        region = reader.query_region(cursor)
        if not region:
            return
        base = region.get("base") or cursor
        size = region.get("size") or 0
        nxt = base + size
        if nxt <= cursor:
            nxt = cursor + PAGE
        yield region
        cursor = nxt


def _readable_map(reader, guard) -> list:
    """Sorted [(start, end), ...] of every readable region in the process.

    This is what makes the scan affordable: a candidate pointer harvested from
    the image can be rejected with a binary search instead of a system call,
    and the image holds millions of candidates.
    """
    spans = []
    for region in _walk_regions(reader, MIN_ADDR, MAX_ADDR, guard):
        if not _is_readable(region):
            continue
        base = region.get("base") or 0
        size = region.get("size") or 0
        if size > 0:
            spans.append((base, base + size))
    spans.sort()
    return spans


def _span_contains(spans: list, starts: list, addr: int, size: int) -> bool:
    idx = bisect.bisect_right(starts, addr) - 1
    if idx < 0:
        return False
    start, end = spans[idx]
    return start <= addr and addr + size <= end


# ───────────────────────── map discovery ─────────────────────────

_ORDERED_VALUE_OFFS = (
    [v for v in VALUE_OFF_RANGE if v < 0x40]
    + [v for v in VALUE_OFF_RANGE if v >= 0x40]
)


def _candidate_layout_hits(reader, node: int, expected: int, base_addr: int,
                           module_size: int, guard,
                           node_buf: Optional[bytes] = None) -> list[tuple[int, int]]:
    """Return all matching (getter_off, value_off) pairs for a matched probe node."""
    module_end = base_addr + module_size
    hits: list[tuple[int, int]] = []
    for getter_off in GETTER_OFF_RANGE:
        guard()
        if node_buf is not None and getter_off + 8 <= len(node_buf):
            getter = struct.unpack_from("<Q", node_buf, getter_off)[0]
        else:
            getter = _read_u64(reader, node + getter_off)
        if getter is None or not _is_valid(getter):
            continue
        gbuf = _read_window(reader, getter)
        if gbuf is not None:
            for value_off in _ORDERED_VALUE_OFFS:
                if value_off + 8 > len(gbuf):
                    continue
                value_ptr = struct.unpack_from("<Q", gbuf, value_off)[0]
                if value_ptr < base_addr or value_ptr + 4 > module_end:
                    continue
                if _read_i32(reader, value_ptr) == expected:
                    hits.append((getter_off, value_off))
        else:
            for value_off in _ORDERED_VALUE_OFFS:
                value_ptr = _read_u64(reader, getter + value_off)
                if value_ptr is None:
                    continue
                if value_ptr < base_addr or value_ptr + 4 > module_end:
                    continue
                if _read_i32(reader, value_ptr) == expected:
                    hits.append((getter_off, value_off))
    return hits


def _probe_layout(reader, node: int, expected: int, base_addr: int,
                  module_size: int, guard) -> Optional[tuple]:
    """Given a node whose name matched a probe, search for the two field
    offsets that reach a module-relative value equal to the probe's published
    value. Returns (getter_off, value_off) or None."""
    hits = _candidate_layout_hits(reader, node, expected, base_addr, module_size, guard)
    if not hits:
        return None
    hits.sort(key=lambda h: (h[1] >= 0x40, h[1], h[0]))
    return hits[0]


def _discover_map(reader, map_addr: int, probes: dict, base_addr: int,
                  module_size: int, guard) -> Optional[tuple]:
    """Validate a candidate map structure and recover its layout with multi-probe
    consensus (stopping early as soon as two distinct probes agree).

    Returns (getter_off, value_off, head) or None.
    """
    if _read_u64(reader, map_addr) != MAP_MARKER:
        return None
    head = _read_u64(reader, map_addr + 0x8)
    if head is None or not _is_valid(head):
        return None
    node = _read_u64(reader, head)
    if node is None:
        return None

    visited = set()
    seen_probes: set[bytes] = set()
    matched_probes: set[bytes] = set()
    votes: dict[tuple[int, int], int] = {}
    node_read_size = max(NODE_NAME + 32, max(GETTER_OFF_RANGE) + 8)

    for _ in range(MAX_NODES):
        if node == head:
            break
        guard()
        if not _is_valid(node) or node in visited:
            return None
        visited.add(node)
        nbuf = reader.read_memory_external(node, node_read_size, allow_partial=True)
        if nbuf is not None and len(nbuf) >= NODE_NAME + 32:
            nxt = struct.unpack_from("<Q", nbuf, NODE_NEXT)[0]
            name = _decode_std_string_buf(reader, nbuf[NODE_NAME:NODE_NAME + 32])
        else:
            nbuf = None
            name = _read_std_string(reader, node + NODE_NAME)
            nxt = _read_u64(reader, node + NODE_NEXT)
        expected = probes.get(name) if name else None
        if expected is not None and name not in seen_probes:
            seen_probes.add(name)
            hits = _candidate_layout_hits(
                reader, node, expected, base_addr, module_size, guard, node_buf=nbuf
            )
            if hits:
                matched_probes.add(name)
                for pair in hits:
                    votes[pair] = votes.get(pair, 0) + 1
                if len(matched_probes) >= 2:
                    top_pair, top_votes = max(
                        votes.items(),
                        key=lambda kv: (kv[1], kv[0][1] < 0x40, -kv[0][1], -kv[0][0]),
                    )
                    if top_votes >= 2:
                        return top_pair[0], top_pair[1], head
        if nxt is None:
            return None
        node = nxt

    if not votes:
        return None
    if len(matched_probes) >= 2:
        consensus = {k: v for k, v in votes.items() if v >= 2}
        if consensus:
            votes = consensus
    best = max(
        votes.items(),
        key=lambda kv: (kv[1], kv[0][1] < 0x40, -kv[0][1], -kv[0][0]),
    )[0]
    return best[0], best[1], head


def _scan_region(reader, region: dict, base_addr: int, module_size: int,
                 probes: dict, spans: list, starts: list, tested: set,
                 guard) -> Optional[tuple]:
    """Scan one readable region for a pointer to a valid map structure.

    Returns (pointer_rva, getter_off, value_off, head) or None.
    """
    module_end = base_addr + module_size
    r_base = region.get("base") or 0
    r_size = region.get("size") or 0
    r_end = min(module_end, r_base + r_size)
    if r_end <= r_base:
        return None

    off = 0
    total = r_end - r_base
    while off < total:
        guard()
        want = min(CHUNK, total - off)
        data = reader.read_memory_external(r_base + off, want, allow_partial=True)
        if not data:
            off += PAGE
            continue
        usable = len(data) - (len(data) % 8)
        chunk_addr = r_base + off
        for index, (candidate,) in enumerate(
                struct.iter_unpack("<Q", memoryview(data)[:usable])):
            if candidate < MIN_ADDR or candidate > MAX_ADDR:
                continue
            if candidate in tested:
                continue
            if len(tested) >= MAX_TESTED:
                tested.clear()
            tested.add(candidate)
            if not _span_contains(spans, starts, candidate, 16):
                continue
            layout = _discover_map(reader, candidate, probes, base_addr,
                                   module_size, guard)
            if layout:
                pointer_rva = chunk_addr + index * 8 - base_addr
                return pointer_rva, layout[0], layout[1], layout[2]
        off += len(data)
    return None


# ───────────────────────── list walk ─────────────────────────

def _read_desc_u64(reader, getter: int, off: int,
                   desc_cache: Optional[dict[int, bytes]] = None) -> Optional[int]:
    """Read a qword from a cached descriptor buffer when available."""
    if desc_cache is not None:
        gbuf = desc_cache.get(getter)
        if gbuf is not None and off + 8 <= len(gbuf):
            return struct.unpack_from("<Q", gbuf, off)[0]
    return _read_u64(reader, getter + off)


def _detect_type_tag(reader, getters: list,
                     desc_cache: Optional[dict[int, bytes]] = None) -> Optional[int]:
    """Find which descriptor field holds the (kind, scope) tag.

    Searched rather than hardcoded, for the same reason ToFlag and ToValue
    are: a fixed offset silently produces wrong types the day Roblox moves
    the field, while a search that finds nothing simply leaves flags untyped.
    """
    for off in TYPE_TAG_RANGE:
        good = 0
        for getter in getters:
            tag = _read_desc_u64(reader, getter, off, desc_cache)
            if tag is None:
                continue
            if (tag >> 32) in KIND_TO_TYPE and (tag & 0xFFFFFFFF) in SCOPE_TO_PREFIX:
                good += 1
        if getters and good >= len(getters) * 0.95:
            return off
    return None


# A group's label has to survive one wrong name without collapsing, and one
# right name must not be enough to type thousands of flags.
MAX_REPORTED_GROUPS = 10
MIN_LABEL_VOTES = 2
LABEL_AGREEMENT = 0.8


def _label_from_votes(tally: dict) -> Optional[str]:
    """The type a descriptor group's known flags agree on, or None.

    Requiring every vote to agree does not scale: once a scan remembers 60
    names per group, one stale or corrected entry would un-type all of them.
    Requiring only one vote does not either -- a lone wrong label would type
    thousands of flags, and a wrong type is read back, stored as the default
    and written again on revert, every step "verifying" because each one reads
    the same bytes the same wrong way.
    """
    total = sum(tally.values())
    if not total:
        return None
    ftype, votes = max(tally.items(), key=lambda kv: kv[1])
    if votes < MIN_LABEL_VOTES:
        return None
    if votes < total * LABEL_AGREEMENT:
        return None
    return ftype


def _types_from_vtables(reader, found: list, report=None,
                        desc_cache: Optional[dict[int, bytes]] = None) -> list:
    """Classify flags by the vtable of their descriptor object.

    A bool descriptor, an int descriptor and a string descriptor are different
    C++ classes, so their vtable pointers differ. Grouping by that pointer and
    labelling each group with the handful of flags whose type is already known
    recovers the type of every flag in the group -- including the ones Roblox
    never publishes.

    This is what the Probe flag types diagnostic measures, promoted to a real
    source: on a build where the descriptor tag could not be located it put
    every known bool in one group, every known string in another, with no
    group mixing two types.

    Unlike the tag, a vtable says nothing about scope, so names stay bare.
    A group with no labelled flag in it stays unknown rather than guessed.
    """
    known = sample_known_types()
    vtables: list = []
    votes: dict = {}
    for ident, _rva, getter in found:
        vt = _read_desc_u64(reader, getter, 0, desc_cache)
        vtables.append(vt)
        ftype = known.get(ident)
        if vt is not None and ftype:
            votes.setdefault(vt, {})
            votes[vt][ftype] = votes[vt].get(ftype, 0) + 1

    labels = {}
    for vt, tally in votes.items():
        ftype = _label_from_votes(tally)
        if ftype:
            labels[vt] = ftype
        else:
            log(f"[discovery] vtable 0x{vt:x} not labelled, votes {tally}",
                (255, 200, 100))

    corrections = _load_corrected_types()
    out = []
    typed = 0
    for index, (ident, rva, _getter) in enumerate(found):
        # A correction names one flag, so it settles that flag. Counted as a
        # vote it would be outnumbered by its own group and change nothing,
        # which is not what "teach FFM a flag's type" means.
        ftype = corrections.get(ident) or labels.get(vtables[index]) or "unknown"
        if ftype != "unknown":
            typed += 1
        out.append((ident, rva, ftype, ident))
        if report and index % PROGRESS_EVERY == 0:
            report(stage="types", typed=typed, total=len(found), name=ident)
    log(f"[discovery] typed {typed} of {len(found)} flags from "
        f"{len(labels)} descriptor groups", (100, 255, 200))
    # Name what was missed. A silent "some groups were skipped" reads as
    # "everything is covered"; these names are what has to be added to
    # TYPE_SAMPLE to reach the remaining flags.
    missed: dict = {}
    counts: dict = {}
    for index, vt in enumerate(vtables):
        if vt is None:
            continue
        counts[vt] = counts.get(vt, 0) + 1
        if vt not in labels:
            slot = missed.setdefault(vt, [])
            if len(slot) < 3:
                slot.append(found[index][0])
    # Biggest first and capped. On a build where the descriptor field resolves
    # to something that is not shared, every flag lands in its own group and
    # this would otherwise emit one line per flag through the log lock.
    ranked = sorted(missed.items(), key=lambda kv: counts[kv[0]], reverse=True)
    for vt, names in ranked[:MAX_REPORTED_GROUPS]:
        log(f"[discovery]   vtable 0x{vt:x}: {counts[vt]} flags still untyped, "
            f"no known flag in this group — e.g. {', '.join(names)}",
            (255, 200, 100))
    if len(ranked) > MAX_REPORTED_GROUPS:
        hidden = sum(counts[vt] for vt, _n in ranked[MAX_REPORTED_GROUPS:])
        log(f"[discovery]   and {len(ranked) - MAX_REPORTED_GROUPS} smaller "
            f"groups ({hidden} flags) with no known flag", (255, 200, 100))
    return out


def _tag_disagreements(resolved: list) -> int:
    """How many flags the tag typed differently from what we already know.

    Zero is the only acceptable answer: these are flags whose type is not in
    question, so a single mismatch means the field being read is not the tag.
    """
    # Curated labels only. A harvested one is derived from an earlier scan,
    # so letting it vote here would let a stale guess veto a fresh, more
    # authoritative read -- and reject the tag outright the first time Roblox
    # legitimately changes a flag's type.
    known = dict(_builtin_known_types())
    known.update(_load_corrected_types())
    return sum(1 for ident, _rva, ftype, _full in resolved
               if ftype != "unknown" and known.get(ident, ftype) != ftype)


def _resolve_types(reader, found: list, report=None,
                   desc_cache: Optional[dict[int, bytes]] = None) -> list:
    """Turn [(ident, rva, getter)] into [(ident, rva, type, full_name)].

    The descriptor tag is tried first because it carries the scope as well,
    which is what rebuilds the published prefix. When it cannot be located the
    vtable still separates the types cleanly, so that is used instead of
    giving up -- without it a build that moves the tag loses default values
    for every flag.
    """
    sample = [g for _i, _r, g in found[:400]]
    tag_off = (_detect_type_tag(reader, sample, desc_cache)
               if desc_cache is not None
               else _detect_type_tag(reader, sample))
    if tag_off is None:
        log("[discovery] no type tag found, classifying by descriptor instead",
            (255, 200, 100))
        return _types_from_vtables(reader, found, report, desc_cache=desc_cache)

    log(f"[discovery] type tag at descriptor +0x{tag_off:x}", (100, 255, 200))
    out = []
    typed = 0
    for index, (ident, rva, getter) in enumerate(found):
        tag = _read_desc_u64(reader, getter, tag_off, desc_cache)
        ftype, full = "unknown", ident
        if tag is not None:
            kind, scope = tag >> 32, tag & 0xFFFFFFFF
            word = KIND_TO_WORD.get(kind)
            prefix = SCOPE_TO_PREFIX.get(scope)
            if word and prefix:
                ftype = KIND_TO_TYPE[kind]
                full = f"{prefix}{word}{ident}"
                typed += 1
        out.append((ident, rva, ftype, full))
        if report and index % PROGRESS_EVERY == 0:
            report(stage="types", typed=typed, total=len(found), name=full)
    disputed = _tag_disagreements(out)
    if disputed:
        # The tag search only asks whether a field DECODES as a plausible
        # (kind, scope) pair, so an unrelated field of small paired integers
        # can pass it and type every flag confidently wrong. Checking the
        # answer against the flags whose type is already known is what tells
        # a real tag from a lookalike -- and it matters more now that a scan
        # remembers its types for later runs.
        log(f"[discovery] the field at +0x{tag_off:x} disagrees with "
            f"{disputed} known flag(s); classifying by descriptor instead",
            (255, 200, 100))
        return _types_from_vtables(reader, found, report, desc_cache=desc_cache)
    log(f"[discovery] recovered the type of {typed} of {len(found)} flags",
        (100, 255, 200))
    return out


def _walk_list(reader, head: int, getter_off: int, value_off: int,
               base_addr: int, module_size: int, guard,
               report=None,
               desc_cache: Optional[dict[int, bytes]] = None) -> Optional[list]:
    """Walk the flag list and collect [(identifier, rva, getter), ...].

    Returns None when the list fails a structural check, which is what stops a
    misread layout from reaching the writer as plausible-looking offsets.
    """
    module_end = base_addr + module_size
    current = _read_u64(reader, head)
    if current is None:
        return None

    visited = set()
    found = []
    identifiers = set()
    previous = head
    skipped = 0
    node_read_len = max(NODE_NAME + 32, getter_off + 8)

    for _ in range(MAX_NODES + 1):
        if current == head:
            break
        guard()
        if not _is_valid(current) or current in visited:
            return None
        visited.add(current)

        # Chain consistency is strict. These two reads prove the walk is
        # following a real list and not wandering through unrelated memory, so a
        # failure here aborts rather than skips.
        nbuf = reader.read_memory_external(current, node_read_len, allow_partial=True)
        if nbuf is not None and len(nbuf) >= NODE_PREV + 8:
            nxt, prev = struct.unpack_from("<QQ", nbuf, NODE_NEXT)
        else:
            nbuf = None
            nxt = _read_u64(reader, current + NODE_NEXT)
            prev = _read_u64(reader, current + NODE_PREV)
        if nxt is None or prev is None or prev != previous:
            return None

        # One node's payload is best-effort. The client keeps mutating this list
        # while we walk it, so a name or getter that cannot be read right now
        # costs that one flag, never the other thousands. Skipping can only omit
        # an entry; it can never produce a wrong address for a different flag,
        # because the layout was already proven by the probe match.
        if not _collect_node(reader, current, getter_off, value_off, base_addr,
                             module_end, identifiers, found,
                             node_buf=nbuf, desc_cache=desc_cache):
            skipped += 1
        if report and len(visited) % PROGRESS_EVERY == 0:
            report(stage="walk", walked=len(visited), exported=len(found),
                   name=found[-1][0] if found else "")

        previous = current
        current = nxt
    else:
        return None

    if _read_u64(reader, head + NODE_PREV) != previous:
        return None
    if not found:
        return None
    log(f"[discovery] walked {len(visited)} entries, {len(found)} module-relative, "
        f"{skipped} unreadable", (180, 180, 180))
    return found


def _collect_node(reader, node: int, getter_off: int, value_off: int,
                  base_addr: int, module_end: int, identifiers: set,
                  found: list,
                  node_buf: Optional[bytes] = None,
                  desc_cache: Optional[dict[int, bytes]] = None) -> bool:
    """Read one node's flag name and value address, appending it to `found`
    when it resolves to a module-relative value.

    Returns False only when the node could not be read. A node that reads fine
    but holds an inline boolean, or a value outside the image, is not an error:
    the published dumps do not carry those either.
    """
    if node_buf is not None and NODE_NAME + 32 <= len(node_buf):
        name = _decode_std_string_buf(reader, node_buf[NODE_NAME:NODE_NAME + 32])
    else:
        name = _read_std_string(reader, node + NODE_NAME)
    if not name:
        return False

    if node_buf is not None and getter_off + 8 <= len(node_buf):
        getter = struct.unpack_from("<Q", node_buf, getter_off)[0]
    else:
        getter = _read_u64(reader, node + getter_off)
    if getter is None or not _is_valid(getter):
        return False

    desc_len = max(value_off + 32, TYPE_TAG_RANGE.stop)
    gbuf = _read_window(reader, getter, (desc_len, max(value_off + 8, 0x40)),
                        allow_partial=True)
    if gbuf is not None and len(gbuf) >= value_off + 8:
        value_ptr = struct.unpack_from("<Q", gbuf, value_off)[0]
        if not _is_valid(value_ptr):
            if len(gbuf) >= value_off + 32 and _decode_std_string_buf(
                reader, gbuf[value_off:value_off + 32]
            ) in _INLINE_BOOLS:
                return True
            return False
        if not (base_addr <= value_ptr < module_end):
            return True
    else:
        # Inline booleans store their value as text where the pointer would be, so
        # they have no module-relative address to export.
        if _read_std_string(reader, getter + value_off) in _INLINE_BOOLS:
            return True

        value_ptr = _read_u64(reader, getter + value_off)
        if value_ptr is None or not _is_valid(value_ptr):
            return False
        if not (base_addr <= value_ptr < module_end):
            return True

    ident = _normalise(name)
    if ident is None:
        return False
    # First spelling wins, matching how the text parser dedupes.
    if ident not in identifiers:
        identifiers.add(ident)
        # The descriptor address rides along so the type can be resolved
        # once the tag's offset is known.
        found.append((ident, value_ptr - base_addr, getter))
        if desc_cache is not None and gbuf is not None:
            desc_cache[getter] = gbuf
    return True


def _normalise(name: bytes) -> Optional[str]:
    """Turn a flag name into a C-style identifier the way the published dumps
    spell it: anything not alphanumeric becomes an underscore, and a leading
    digit gets one prepended."""
    try:
        text = name.decode("latin-1")
    except UnicodeDecodeError:
        return None
    ident = "".join(c if c.isalnum() and c.isascii() else "_" for c in text)
    if not ident:
        return None
    if ident[0].isdigit():
        ident = "_" + ident
    return ident


def _snapshot_flag_regions(reader, flag_offsets: dict, guard) -> tuple[list, list]:
    """Snapshot readable memory regions holding flag addresses so values unpack in RAM."""
    if not hasattr(reader, "query_region") or not flag_offsets:
        return [], []
    addrs = sorted({
        int(info["abs_addr"])
        for info in flag_offsets.values()
        if info.get("type") in KNOWN_VALUE_TYPES and _is_valid(int(info.get("abs_addr") or 0))
    })
    if not addrs:
        return [], []

    snaps: list[tuple[int, int, bytes]] = []
    covered_end = 0
    for addr in addrs:
        if addr < covered_end:
            continue
        guard()
        region = reader.query_region(addr)
        if not region or not _is_readable(region):
            continue
        r_base = region.get("base") or 0
        r_size = region.get("size") or 0
        if r_size <= 0 or r_size > 64 * 1024 * 1024:
            continue
        data = reader.read_memory_external(r_base, r_size, allow_partial=True)
        if data:
            end = r_base + len(data)
            snaps.append((r_base, end, data))
            covered_end = end
    return snaps, [s for s, _, _ in snaps]


def _read_typed_from_snapshot(reader, snaps: list, snap_starts: list,
                              addr: int, flag_type: Optional[str]):
    """Unpack a flag value from snapped RAM, falling back to live reads."""
    if snaps:
        idx = bisect.bisect_right(snap_starts, addr) - 1
        if idx >= 0:
            s, e, buf = snaps[idx]
            if s <= addr < e:
                off = addr - s
                if flag_type == "bool" and off + 1 <= len(buf):
                    return buf[off] != 0
                if flag_type == "int" and off + 4 <= len(buf):
                    return struct.unpack_from("<i", buf, off)[0]
                if flag_type == "float" and off + 4 <= len(buf):
                    return round(struct.unpack_from("<f", buf, off)[0], 6)
                if flag_type == "string" and off + 32 <= len(buf):
                    raw = _decode_std_string_buf(reader, buf[off:off + 32])
                    return None if raw is None else raw.decode("utf-8", errors="replace")
    return _read_typed_value(reader, addr, flag_type)


def read_flag_values(reader, flag_offsets: dict, deadline: Optional[float] = None,
                     cancel=None, progress=None) -> int:
    """Fill in each flag's current value, in place. Returns how many were read.

    Separate from the scan on purpose: it costs one extra read per flag and
    most users never want it, so nothing pays for it unless it is asked for.
    No rescan is needed -- the addresses are already known.

    What it reads is whatever the flag holds right now. Run it before FFM
    applies anything and that is the value Roblox shipped; run it afterwards
    and any flag FFM wrote will read back FFM's value, not the default.
    """
    guard = _make_guard(
        deadline if deadline is not None else time.monotonic() + DEFAULT_TIMEOUT,
        cancel)
    read = 0
    report = _reporter(progress)
    total = len(flag_offsets)
    try:
        guard()
        snaps, snap_starts = _snapshot_flag_regions(reader, flag_offsets, guard)
        for index, (_clean, info) in enumerate(flag_offsets.items()):
            if index % 512 == 0:
                guard()
            value = _read_typed_from_snapshot(
                reader, snaps, snap_starts, info["abs_addr"], info.get("type")
            )
            if value is None:
                info.pop("value", None)
                continue
            info["value"] = value
            read += 1
            if index % PROGRESS_EVERY == 0:
                report(stage="values", read=read, total=total,
                       name=info.get("full_name", _clean),
                       value=str(value)[:40])
    except DiscoveryAborted as e:
        log(f"[discovery] value read stopped ({e})", (255, 200, 100))
    log(f"[discovery] read {read} values of {len(flag_offsets)} flags",
        (100, 255, 200))
    return read


# ───────────────────────── public API ─────────────────────────

def discover_offsets(reader, base_addr: int, module_size: int, probes=None,
                     deadline: Optional[float] = None,
                     cancel=None, progress=None) -> tuple[dict, dict]:
    """Read the flag offsets out of the attached client.

    Returns (flag_offsets, struct_offsets) in the shape offset_loader's parser
    produces, or ({}, {}) when the layout could not be found or validated.
    """
    if not base_addr or not _is_valid(base_addr):
        return {}, {}
    if not module_size or module_size <= 0:
        module_size = FALLBACK_MODULE_SIZE
    if deadline is None:
        deadline = time.monotonic() + DEFAULT_TIMEOUT

    guard = _make_guard(deadline, cancel)
    probe_map = resolve_probes(probes)
    report = _reporter(progress)

    try:
        spans = _readable_map(reader, guard)
        if not spans:
            log("[discovery] no readable memory reported, cannot scan", (255, 200, 100))
            return {}, {}
        starts = [s for s, _ in spans]

        module_regions = [r for r in _walk_regions(reader, base_addr,
                                                   base_addr + module_size, guard)
                          if _is_readable(r)]
        # Writable image data first: the pointer slot lives there in practice.
        # The rest still gets scanned, so a layout change is slow, not blind.
        ordered = ([r for r in module_regions if _is_writable_image(r)]
                   + [r for r in module_regions if not _is_writable_image(r)])
        log(f"[discovery] scanning module image, {len(module_regions)} readable regions",
            (180, 180, 180))
        report(stage="regions", regions=len(module_regions))

        tested: set = set()
        hit = None
        for region in ordered:
            hit = _scan_region(reader, region, base_addr, module_size, probe_map,
                               spans, starts, tested, guard)
            if hit:
                break
        if not hit:
            log("[discovery] no probe matched, layout may have changed",
                (255, 200, 100))
            return {}, {}

        pointer_rva, getter_off, value_off, head = hit
        report(stage="map", pointer=pointer_rva, to_flag=getter_off,
               to_value=value_off)
        log(f"[discovery] map found at RVA 0x{pointer_rva:x}", (100, 255, 200))
        log(f"[discovery] layout: ToFlag=0x{getter_off:x}, ToValue=0x{value_off:x}",
            (100, 255, 200))

        # The client can insert into this list while we walk it, which breaks
        # the back-link chain legitimately. That guard has to stay strict, so
        # the answer to a concurrent edit is another pass, not a weaker check.
        found = None
        desc_cache: dict[int, bytes] = {}
        for attempt in range(1, WALK_ATTEMPTS + 1):
            desc_cache.clear()
            found = _walk_list(reader, head, getter_off, value_off, base_addr,
                               module_size, guard, report,
                               desc_cache=desc_cache)
            if found:
                break
            if attempt < WALK_ATTEMPTS:
                log(f"[discovery] list changed while reading, retrying "
                    f"({attempt}/{WALK_ATTEMPTS - 1})", (180, 180, 180))
        if not found:
            log("[discovery] flag list did not validate, nothing published",
                (255, 200, 100))
            return {}, {}
        # Roblox stores the bare name, so the type has to come from the
        # descriptor. Without this every flag reads back as an untyped int.
        found = _resolve_types(reader, found, report, desc_cache=desc_cache)
        harvest_type_samples(found)
    except DiscoveryAborted as e:
        log(f"[discovery] scan stopped ({e})", (255, 200, 100))
        return {}, {}
    except Exception as e:
        log(f"[discovery] scan error: {type(e).__name__}", (255, 200, 100))
        return {}, {}
    return _build_offsets(found, base_addr, pointer_rva, getter_off, value_off)


def _build_offsets(found: list, base_addr: int, pointer_rva: int,
                   getter_off: int, value_off: int) -> tuple[dict, dict]:
    """Shape the walk's result exactly like offset_loader's own parser, so the
    loader's validation and cache paths need no special case.

    """
    from src.core.offset_loader import RVA_MIN, RVA_MAX

    flag_offsets: dict = {}
    for ident, rva, ftype, full_name in found:
        if rva < RVA_MIN or rva > RVA_MAX:
            continue
        clean = clean_flag_name(ident)
        if clean in flag_offsets:
            continue
        flag_offsets[clean] = {
            "abs_addr": base_addr + rva,
            # The prefix is reconstructed from the descriptor, so the exported
            # name matches how the flag is actually written and published.
            "full_name": full_name,
            "type": ftype if ftype != "unknown"
                    else (infer_type_from_name(full_name) or "unknown"),
            "source": "live_discovery",
        }

    struct_offsets = {
        "Pointer": pointer_rva,
        "ToFlag": getter_off,
        "ToValue": value_off,
    }
    log(f"[discovery] exported {len(flag_offsets)} flags", (100, 255, 100))
    return flag_offsets, struct_offsets


# ───────────────────── type discovery (diagnostic) ─────────────────────

# A few flags per type whose published prefix is known, used only to put a
# name on each vtable bucket the probe finds. Small on purpose: a bucket needs
# one labelled member, not a complete type map.
TYPE_SAMPLE = {
    "bool": (
        "ACSDeserializeSkipRobloxSerializable",
        "ACSDeserializeWithUnpublished",
        "ACSGuardEmptyBatchTokenDetails",
        "ACSSerializeWithUnpublished",
        "AEGIS2ActivateEnableChatButtonTelemetry",
        "AESAddCreatorIdToSearch3",
        "AESAvatarSaveV4ValidationField",
        "AESGetItemDetailsBatchingInExperienceOnly",
        "AESSaveClearedEmotes",
        "AESUseSupersetForATCSaveFailures2",
        "AESV4CreateOutfitTypeEnabled",
        "AJUDeathPreservesSubmodelJoints",
        "AJUFixBuildRigFromAttachmentsDoubleScaling",
        "AJUHasNeckCached",
    ),
    "int": (
        "AECRingBufferSizeTenthsMs",
        "AMCDesiredFramesPerSecond",
        "AMPVerifiedTelemetryHundredthsPercentage",
        "APCompressionLowEndRAMinMegaBytesThreshold",
        "APDecompressChunkSize",
        "APMinBytesToMMapUncompressedAssetLowEnd",
        "APMinBytesToMMapUncompressedAssetRegular",
        "AbdmDefaultBaseRetryTimeMs",
        "AbdmDefaultCleanupThreshold",
        "AbdmDefaultMaxBackoffTimeMs",
        "AbuseReport",
        "AbuseReportMaxChatMessages",
        "AbuseReportV2Percentage",
        "AccErrorDrainedThousandth",
    ),
    # Luau's own limits and sizes, and one confirmed from a decompiled read
    # site (FInt::S2PhysicsSenderRate). These label descriptor groups the
    # alphabetical sample above never reaches.
    "int_extra": (
        "LuauRecursionLimit",
        "LuauCodeGenBlockSize",
        "LuauJitInlineTooLongFunSize",
        "S2PhysicsSenderRate",
    ),
    "string": (
        "AccountSwitcherFalsyVariantId",
        "AccountSwitcherTruthyVariantId",
        "ActivityHistoryVersionHistoryTestURL",
        "AdEndpointConnectivityProbeUrl",
        "AdGuiCloseButtonImage",
        "AdGuiHorizontalRobloxFallbackImageAssetId",
        "AdGuiHorizontalStudioWarningImageAssetId",
        "AdGuiPauseButtonImage",
        "AdGuiPlayButtonImage",
        "AdSubdomain",
        "AdUnitDefaultNames",
        "AdditionalBlacklistHeaders",
        "AdsEnterFullscreenImage",
        "AdsEudsaPromptActiveImage",
    ),
}


# Learned labels live beside probes.json and serve two purposes: a scan that
# typed its flags writes back a wide sample so the next one does not depend on
# the built-in list surviving, and the file can be hand-edited to teach FFM a
# flag whose type it got wrong or never knew.
LEARNED_TYPES_SCHEMA = 1
MAX_LEARNED_PER_TYPE = 60
_LEARNED_NAME_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


def _learned_types_file() -> str:
    return os.path.join(user_data_dir(), "type_samples.json")


def _load_learned_types(section: str = "types") -> dict:
    """{bare_name: type} from the learned file.

    "types" is what earlier scans remembered, and labels descriptor groups.
    "corrections" is hand-written and settles one named flag outright.

    A bad entry is dropped on its own rather than failing the file, because
    this one is meant to be edited by hand -- unlike probes.json, where a
    partially-applied list would silently change which map is found.
    """
    path = _learned_types_file()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        log(f"[discovery] learned type list unreadable ({type(e).__name__}), "
            f"using the built-in sample only", (255, 200, 100))
        return {}
    if not isinstance(data, dict):
        log("[discovery] learned type list has the wrong schema, ignoring",
            (255, 200, 100))
        return {}
    version = data.get("schema_version")
    if not isinstance(version, int) or version > LEARNED_TYPES_SCHEMA:
        log(f"[discovery] learned type list is schema {version!r}, which this "
            f"build does not understand; ignoring it", (255, 200, 100))
        return {}
    values = data.get(section)
    if not isinstance(values, dict):
        return {}
    out, dropped = {}, 0
    for name, ftype in values.items():
        if (isinstance(name, str) and _LEARNED_NAME_RX.match(name)
                and ftype in KNOWN_VALUE_TYPES):
            out[name] = ftype
        else:
            dropped += 1
    if dropped:
        log(f"[discovery] learned type list: skipped {dropped} bad entr"
            f"{'y' if dropped == 1 else 'ies'}", (255, 200, 100))
    return out


def _load_corrected_types() -> dict:
    """Hand-written {bare_name: type} that settles those flags outright."""
    return _load_learned_types("corrections")


def _spread_across_alphabet(names: list, limit: int) -> list:
    """Pick `limit` names covering as much of the alphabet as possible.

    The built-in sample was taken off the top of a sorted dump, so 42 of its
    46 names begin with A -- which is why the Luau descriptor group had no
    label at all. Taking one name per initial in rotation keeps a harvested
    sample from inheriting that, so losing one area of the flag list cannot
    take a whole type's labels with it.
    """
    buckets: dict = {}
    for name in sorted(names):
        buckets.setdefault(name[0].upper(), []).append(name)
    picked, order = [], sorted(buckets)
    while order and len(picked) < limit:
        for initial in list(order):
            if not buckets[initial]:
                order.remove(initial)
                continue
            picked.append(buckets[initial].pop(0))
            if len(picked) >= limit:
                break
    return picked


def harvest_type_samples(found: list) -> int:
    """Remember a wide sample of this scan's typed flags. Returns how many.

    Each scan that managed to type its flags makes the next one less dependent
    on a fixed list that Roblox is free to delete from -- one of the 46
    built-in names is already gone. Built-in labels always win on a conflict,
    so a learned label can widen the sample but never overrule ground truth.
    """
    by_type: dict = {}
    for entry in found:
        ident, ftype = entry[0], entry[2]
        if ftype in KNOWN_VALUE_TYPES:
            by_type.setdefault(ftype, []).append(ident)
    if not by_type:
        return 0
    # Merge, never replace. A float label can only ever come from a build
    # where the descriptor tag was found, so a later tag-less scan replacing
    # the file would delete the one thing harvesting exists for, with no way
    # to get it back.
    learned = dict(_load_learned_types())
    for ftype, names in by_type.items():
        for name in _spread_across_alphabet(names, MAX_LEARNED_PER_TYPE):
            learned[name] = ftype
    payload = {
        "schema_version": LEARNED_TYPES_SCHEMA,
        "note": "'types' is remembered from scans. Put a flag in "
                "'corrections' to set its type yourself; that wins outright.",
        "types": learned,
        "corrections": _load_corrected_types(),
    }
    path = _learned_types_file()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except OSError as e:
        log(f"[discovery] could not save learned types ({type(e).__name__})",
            (255, 200, 100))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return 0
    log(f"[discovery] remembered {len(learned)} flag types for future scans",
        (150, 200, 255))
    return len(learned)


def _builtin_known_types() -> dict:
    """{bare_name: type} from the list shipped with FFM. Curated, so this is
    the only source allowed to contradict a fresh read of the type tag."""
    return {name: t.split("_")[0]
            for t, names in TYPE_SAMPLE.items() for name in names}


def sample_known_types() -> dict:
    """{bare_name: type} used to label the descriptor groups.

    The built-in list below, widened by whatever an earlier scan learned. The
    built-in entries are applied last so they win: a learned label is only
    ever an addition, never an override.

    "int_extra" is the same type as "int"; it is a separate block only so the
    names picked to reach a specific descriptor group stay recognisable.
    """
    out = _load_learned_types()
    out.update(_builtin_known_types())
    return out


def probe_value_types(reader, base_addr: int, module_size: int, structs: dict,
                      known_types: dict, limit: int = 0) -> dict:
    """Group flags by the vtable of their descriptor object.

    Roblox stores the flag name WITHOUT its published prefix, so the dump has
    no type and no prefix. Published dumps that do show types get them from
    somewhere, and the likely place is here: `ValueGetSet` points at a
    descriptor, and a bool descriptor, an int descriptor and a string
    descriptor are different C++ classes, so their vtable pointers differ.

    This walks the list and buckets every flag by that pointer, then labels
    each bucket using the flags whose type is already known. A clean result
    (each bucket agreeing on one type) means the type of EVERY flag can be
    recovered, including the ones Roblox never publishes.

    Returns a report dict; it reads nothing it does not already have an
    address for and changes nothing.
    """
    pointer_rva = int(structs.get("Pointer") or 0)
    to_flag = int(structs.get("ToFlag") or 0)
    to_value = int(structs.get("ToValue") or 0)
    if not pointer_rva or not to_flag:
        return {"error": "no layout loaded"}

    map_addr = _read_u64(reader, base_addr + pointer_rva)
    if map_addr is None or not _is_valid(map_addr):
        return {"error": "map pointer unreadable"}
    head = _read_u64(reader, map_addr + 0x8)
    if head is None or not _is_valid(head):
        return {"error": "list head unreadable"}

    buckets: dict = {}
    seen = 0
    node = _read_u64(reader, head)
    previous = head
    visited = set()
    while node is not None and node != head and seen < MAX_NODES:
        if not _is_valid(node) or node in visited:
            break
        visited.add(node)
        nxt = _read_u64(reader, node + NODE_NEXT)
        name = _read_std_string(reader, node + NODE_NAME)
        getter = _read_u64(reader, node + to_flag)
        if name and getter is not None and _is_valid(getter):
            vtable = _read_u64(reader, getter)
            if vtable is not None:
                rel = vtable - base_addr if base_addr <= vtable < base_addr + module_size else vtable
                slot = buckets.setdefault(rel, {"count": 0, "types": {}, "sample": []})
                slot["count"] += 1
                ident = name.decode("latin-1", errors="replace")
                known = known_types.get(ident)
                if known:
                    slot["types"][known] = slot["types"].get(known, 0) + 1
                if len(slot["sample"]) < 3:
                    slot["sample"].append(ident)
            seen += 1
            if limit and seen >= limit:
                break
        previous = node
        node = nxt

    report = {"walked": seen, "buckets": {}}
    for vt, slot in sorted(buckets.items(), key=lambda kv: -kv[1]["count"]):
        report["buckets"][f"0x{vt:x}"] = {
            "count": slot["count"],
            "known_types": slot["types"],
            "sample": slot["sample"],
        }
    return report
