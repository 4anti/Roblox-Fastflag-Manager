"""Offset discovery against a synthetic flag map. No Roblox needed.

Mirrors the fixture the reference dumper's own test suite uses: a byte buffer
holding a map structure, a getter whose field offset deliberately differs from
the legacy 0x30, and two list nodes. The reader is injected, so the whole
engine is exercised without a process handle.

Value addresses sit above RVA_MIN (0x100000) because the loader rejects
anything below that, so a fixture using the reference test's small offsets
would publish nothing.
"""

import os
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_discovery as od  # noqa: E402


BASE = 0x7FF600000000
MODULE_SIZE = 0x102000
BUF_SIZE = 0x110000

# Structure offsets, following the reference fixture.
MAP_PTR_SLOT = 0x100
MAP = 0x8000
HEAD = 0x9000
NODE_A = 0xA000           # BatchThumbnailMinWaitMs (the probe)
NODE_B = 0xA200           # OtherFlag
GETTER_A = 0xB000
GETTER_B = 0xB400
GETTER_FIELD = 0x50       # not the legacy 0x30 — the point of the search
VALUE_FIELD = 0x28
VALUE_A = 0x101100
VALUE_B = 0x101200
STR_A = 0xC000
STR_B = 0xC100
ALT_MAP_PTR_SLOT = 0x3100
UNREADABLE_PAGE = 0x2000


class FakeReader:
    """Byte-array stand-in for RobloxManager.

    Satisfies the two methods the engine needs. Addresses outside the buffer
    report as free memory, so a whole-address-space region walk terminates.
    """

    def __init__(self, base, size):
        self.base = base
        self.mem = bytearray(size)
        self.unreadable = set()      # page-aligned offsets

    # ─── fixture writers ───

    def put_u64(self, off, value):
        struct.pack_into("<Q", self.mem, off, value)

    def put_i32(self, off, value):
        struct.pack_into("<i", self.mem, off, value)

    def put_string(self, off, text, storage_off):
        """Write the MSVC x64 std::string layout. Short strings go inline with
        capacity 15; longer ones point at heap storage with capacity == len."""
        raw = text.encode("latin-1")
        self.mem[off:off + 32] = b"\x00" * 32
        if len(raw) < 16:
            self.mem[off:off + len(raw) + 1] = raw + b"\x00"
            self.put_u64(off + 0x18, 15)
        else:
            self.mem[storage_off:storage_off + len(raw) + 1] = raw + b"\x00"
            self.put_u64(off, self.base + storage_off)
            self.put_u64(off + 0x18, len(raw))
        self.put_u64(off + 0x10, len(raw))

    def flag_map(self):
        self.mem = bytearray(len(self.mem))
        self.unreadable = set()
        self.put_u64(MAP_PTR_SLOT, self.base + MAP)
        self.put_u64(MAP, od.MAP_MARKER)
        self.put_u64(MAP + 0x8, self.base + HEAD)
        self.put_u64(HEAD, self.base + NODE_A)
        self.put_u64(HEAD + 0x8, self.base + NODE_B)
        self.put_u64(NODE_A, self.base + NODE_B)
        self.put_u64(NODE_A + 0x8, self.base + HEAD)
        self.put_string(NODE_A + 0x10, "BatchThumbnailMinWaitMs", STR_A)
        self.put_u64(NODE_A + GETTER_FIELD, self.base + GETTER_A)
        self.put_u64(NODE_B, self.base + HEAD)
        self.put_u64(NODE_B + 0x8, self.base + NODE_A)
        self.put_string(NODE_B + 0x10, "OtherFlag", STR_B)
        self.put_u64(NODE_B + GETTER_FIELD, self.base + GETTER_B)
        self.put_u64(GETTER_A + VALUE_FIELD, self.base + VALUE_A)
        self.put_u64(GETTER_B + VALUE_FIELD, self.base + VALUE_B)
        self.put_i32(VALUE_A, 15)
        self.put_i32(VALUE_B, 7)

    # ─── reader surface ───

    def _offset(self, addr):
        off = addr - self.base
        if off < 0 or off >= len(self.mem):
            return None
        return off

    def read_memory_external(self, addr, size, allow_partial=False):
        off = self._offset(addr)
        if off is None or size <= 0:
            return None
        out = bytearray()
        remaining = size
        cursor = off
        while remaining > 0:
            if cursor >= len(self.mem):
                break
            page = cursor & ~(od.PAGE - 1)
            if page in self.unreadable:
                break
            span = min(remaining, (page + od.PAGE) - cursor)
            out += self.mem[cursor:cursor + span]
            cursor += span
            remaining -= span
        if not out:
            return None
        if len(out) != size and not allow_partial:
            return None
        return bytes(out)

    def query_region(self, addr):
        if addr < self.base:
            return {"base": addr, "size": self.base - addr, "state": 0x10000,
                    "protect": 0, "type": 0}
        off = addr - self.base
        if off >= len(self.mem):
            return {"base": addr, "size": od.MAX_ADDR - addr, "state": 0x10000,
                    "protect": 0, "type": 0}
        page = off & ~(od.PAGE - 1)
        blocked = page in self.unreadable
        return {
            "base": self.base + page,
            "size": od.PAGE,
            "state": 0x1000,
            "protect": 0x01 if blocked else 0x04,
            "type": 0x1000000,
        }


@pytest.fixture
def reader():
    r = FakeReader(BASE, BUF_SIZE)
    r.flag_map()
    return r


def discover(reader, **kw):
    return od.discover_offsets(reader, BASE, MODULE_SIZE, **kw)


# ───────────────────────── happy path ─────────────────────────

def test_discovers_dynamic_layout_and_both_nodes(reader):
    # Act
    flags, structs = discover(reader)

    # Assert
    assert structs["ToFlag"] == GETTER_FIELD
    assert structs["ToValue"] == VALUE_FIELD
    assert structs["Pointer"] == MAP_PTR_SLOT
    assert flags["OtherFlag"]["abs_addr"] == BASE + VALUE_B
    assert flags["BatchThumbnailMinWaitMs"]["abs_addr"] == BASE + VALUE_A


def test_entry_shape_matches_the_loader_parser(reader):
    # Act
    flags, _ = discover(reader)

    # Assert
    for info in flags.values():
        assert set(info) == {"abs_addr", "full_name", "type", "source"}
        assert info["source"] == "live_discovery"


def test_unreadable_region_is_skipped_not_fatal(reader):
    # Arrange: move the pointer slot past an unreadable page.
    reader.put_u64(MAP_PTR_SLOT, 0)
    reader.put_u64(ALT_MAP_PTR_SLOT, BASE + MAP)
    reader.unreadable.add(UNREADABLE_PAGE)

    # Act
    flags, structs = discover(reader)

    # Assert
    assert structs["Pointer"] == ALT_MAP_PTR_SLOT
    assert flags


# ───────────────────────── negative cases ─────────────────────────

def test_cycle_publishes_nothing(reader):
    # Arrange: NODE_B points back at NODE_A instead of the head.
    reader.put_u64(NODE_B, BASE + NODE_A)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_invalid_sentinel_publishes_nothing(reader):
    # Arrange: the head's back-link no longer names the last node.
    reader.put_u64(HEAD + 0x8, BASE + NODE_A)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_unreadable_getter_skips_only_that_node(reader):
    """One dead getter must not cost the rest of the dump; see the live-client
    tolerance tests below."""
    # Arrange
    reader.put_u64(NODE_B + GETTER_FIELD, 0)

    # Act
    flags, structs = discover(reader)

    # Assert
    assert structs["Pointer"] == MAP_PTR_SLOT
    assert "BatchThumbnailMinWaitMs" in flags
    assert "OtherFlag" not in flags


def test_missing_map_publishes_nothing(reader):
    # Arrange
    reader.put_u64(MAP_PTR_SLOT, 0)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_wrong_marker_publishes_nothing(reader):
    # Arrange
    reader.put_u64(MAP, od.MAP_MARKER + 1)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_cancel_stops_the_scan(reader):
    # Arrange
    cancel = threading.Event()
    cancel.set()

    # Act / Assert
    assert discover(reader, cancel=cancel) == ({}, {})


def test_expired_deadline_stops_the_scan(reader):
    # Act / Assert
    assert discover(reader, deadline=time.monotonic() - 1) == ({}, {})


def test_probe_with_wrong_expected_value_finds_nothing(reader):
    # Act / Assert
    assert discover(reader, probes=[("BatchThumbnailMinWaitMs", 16)]) == ({}, {})


# ───────────────────────── string reader ─────────────────────────

def test_inline_string_requires_capacity_fifteen(reader):
    # Arrange: a short string whose capacity field is wrong.
    reader.put_string(0xE000, "Short", 0xE100)
    reader.put_u64(0xE000 + 0x18, 7)

    # Act / Assert
    assert od._read_std_string(reader, BASE + 0xE000) is None


def test_heap_string_round_trips(reader):
    # Arrange: 23 characters, so the heap branch is used.
    reader.put_string(0xE000, "BatchThumbnailMinWaitMs", 0xE100)

    # Act / Assert
    assert od._read_std_string(reader, BASE + 0xE000) == b"BatchThumbnailMinWaitMs"


def test_length_above_capacity_is_rejected(reader):
    # Arrange
    reader.put_string(0xE000, "BatchThumbnailMinWaitMs", 0xE100)
    reader.put_u64(0xE000 + 0x10, 9999)

    # Act / Assert
    assert od._read_std_string(reader, BASE + 0xE000) is None


def test_heap_string_without_terminator_is_rejected(reader):
    # Arrange
    reader.put_string(0xE000, "BatchThumbnailMinWaitMs", 0xE100)
    reader.mem[0xE100 + 23] = ord("x")

    # Act / Assert
    assert od._read_std_string(reader, BASE + 0xE000) is None


# ───────────────── live-client tolerance (regression) ─────────────────
# The client keeps mutating its flag list while the scan walks it. One node
# that cannot be read must cost that one flag, not the whole dump: the
# original port aborted everything and published nothing.

def test_unreadable_node_name_skips_only_that_node(reader):
    # Arrange: NODE_A's name string points at unmapped memory.
    reader.put_u64(NODE_A + 0x10, 0)
    reader.put_u64(NODE_A + 0x10 + 0x18, 99)

    # Act
    flags, structs = discover(reader, probes=[("OtherFlag", 7)])

    # Assert: the other flag still publishes.
    assert structs["Pointer"] == MAP_PTR_SLOT
    assert flags["OtherFlag"]["abs_addr"] == BASE + VALUE_B
    assert "BatchThumbnailMinWaitMs" not in flags


def test_unreadable_value_pointer_skips_only_that_node(reader):
    # Arrange: OtherFlag's value pointer is junk.
    reader.put_u64(GETTER_B + VALUE_FIELD, 1)

    # Act
    flags, _ = discover(reader)

    # Assert
    assert "BatchThumbnailMinWaitMs" in flags
    assert "OtherFlag" not in flags


def test_broken_back_link_still_aborts(reader):
    """Chain integrity stays strict: a bad prev means the walk is lost."""
    # Arrange
    reader.put_u64(NODE_B + 0x8, BASE + 0xDEAD0)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_duplicate_identifier_keeps_the_first(reader):
    # Arrange: both nodes now carry the same name.
    reader.put_string(NODE_B + 0x10, "BatchThumbnailMinWaitMs", 0xC200)

    # Act
    flags, _ = discover(reader)

    # Assert: first spelling wins, and the walk does not abort.
    assert flags["BatchThumbnailMinWaitMs"]["abs_addr"] == BASE + VALUE_A
    assert len(flags) == 1


def test_inline_boolean_is_not_counted_as_unreadable(reader):
    # Arrange: OtherFlag's getter holds the text "True" where the pointer goes.
    reader.put_string(GETTER_B + VALUE_FIELD, "True", 0xC300)

    # Act
    flags, _ = discover(reader)

    # Assert: skipped from the export, but the walk succeeds.
    assert "BatchThumbnailMinWaitMs" in flags
    assert "OtherFlag" not in flags


def test_every_node_unreadable_publishes_nothing(reader):
    # Arrange: both getters are junk, so nothing resolves.
    reader.put_u64(NODE_A + GETTER_FIELD, 1)
    reader.put_u64(NODE_B + GETTER_FIELD, 1)

    # Act / Assert
    assert discover(reader) == ({}, {})


def test_walk_is_retried_when_the_list_changes(reader, monkeypatch):
    """A concurrent edit breaks the back-link chain legitimately, so the walk
    gets another pass rather than a weaker check."""
    # Arrange: fail the first pass, succeed afterwards.
    real = od._walk_list
    calls = []

    def flaky(*a, **kw):
        calls.append(1)
        if len(calls) == 1:
            return None
        return real(*a, **kw)

    monkeypatch.setattr(od, "_walk_list", flaky)

    # Act
    flags, structs = discover(reader)

    # Assert
    assert len(calls) == 2
    assert structs["Pointer"] == MAP_PTR_SLOT
    assert "OtherFlag" in flags


def test_walk_gives_up_after_the_retry_budget(reader, monkeypatch):
    # Arrange
    calls = []
    monkeypatch.setattr(od, "_walk_list",
                        lambda *a, **kw: calls.append(1) or None)

    # Act
    out = discover(reader)

    # Assert
    assert out == ({}, {})
    assert len(calls) == od.WALK_ATTEMPTS


# ───────────────── reading what the flags actually hold ─────────────────
# Opt-in pass over the already-known addresses. Each type is read exactly the
# way roblox_manager.write_flag_at_address writes it, so a value FFM could
# write is a value FFM can read back.

VAL_BOOL = 0x104000
VAL_INT = 0x104100
VAL_FLOAT = 0x104200
VAL_STR = 0x104300


def _typed_fixture(reader):
    reader.put_u64(VAL_BOOL, 1)
    reader.put_i32(VAL_INT, -4321)
    import struct as _s
    _s.pack_into("<f", reader.mem, VAL_FLOAT, 1.5)
    reader.put_string(VAL_STR, "hello world from roblox", 0x104400)
    return {
        "A": {"abs_addr": BASE + VAL_BOOL, "type": "bool"},
        "B": {"abs_addr": BASE + VAL_INT, "type": "int"},
        "C": {"abs_addr": BASE + VAL_FLOAT, "type": "float"},
        "D": {"abs_addr": BASE + VAL_STR, "type": "string"},
    }


def test_reads_every_supported_type(reader):
    # Arrange
    flags = _typed_fixture(reader)

    # Act
    read = od.read_flag_values(reader, flags)

    # Assert
    assert read == 4
    assert flags["A"]["value"] is True
    assert flags["B"]["value"] == -4321
    assert flags["C"]["value"] == 1.5
    assert flags["D"]["value"] == "hello world from roblox"


def test_unknown_type_yields_no_value(reader):
    """An untyped flag must not get a value invented for it.

    This used to report the four bytes at the address as a signed int, on the
    reasoning that almost no dumped flag had an inferable type. The descriptor
    tag now recovers the type for essentially all of them, so the only flags
    still reaching this path come from a download source -- and for those the
    four bytes are wrong for every type except int: a bool is one byte, so the
    other three belong to whatever sits beside it; a string returns the low
    half of its buffer pointer; a float returns its raw bit pattern. Those
    went into the defaults store as if they were real values.
    """
    # Arrange
    _typed_fixture(reader)
    flags = {"X": {"abs_addr": BASE + VAL_INT, "type": "unknown"}}

    # Act
    read = od.read_flag_values(reader, flags)

    # Assert
    assert read == 0
    assert "value" not in flags["X"]


def test_unreadable_address_is_skipped_not_fatal(reader):
    # Arrange: one good, one pointing outside the buffer.
    _typed_fixture(reader)
    flags = {
        "good": {"abs_addr": BASE + VAL_INT, "type": "int"},
        "bad": {"abs_addr": BASE + 0x900000, "type": "int"},
    }

    # Act
    read = od.read_flag_values(reader, flags)

    # Assert
    assert read == 1
    assert flags["good"]["value"] == -4321
    assert "value" not in flags["bad"]


def test_a_stale_value_is_cleared_on_reread(reader):
    """Re-reading must not leave a value that no longer resolves."""
    # Arrange
    flags = {"bad": {"abs_addr": BASE + 0x900000, "type": "int",
                     "value": 999}}

    # Act
    od.read_flag_values(reader, flags)

    # Assert
    assert "value" not in flags["bad"]


def test_cancel_stops_the_value_read(reader):
    # Arrange
    flags = {f"F{i}": {"abs_addr": BASE + VAL_INT, "type": "int"}
             for i in range(2000)}
    cancel = threading.Event()
    cancel.set()

    # Act
    read = od.read_flag_values(reader, flags, cancel=cancel)

    # Assert: aborts rather than grinding through everything.
    assert read == 0


def test_scan_does_not_read_values_on_its_own(reader):
    """The whole point of the separate pass: a plain scan stays cheap."""
    # Act
    flags, _ = discover(reader)

    # Assert
    assert flags
    assert all("value" not in info for info in flags.values())


# ───────────────── type and prefix recovery from the descriptor ─────────────
# Roblox stores the bare name, so the type is not in it. The descriptor holds
# a packed tag -- high dword the kind, low dword the scope -- and together
# they give both the type and the published prefix.

TAG_OFF = 0xB0


def _tag(kind, scope):
    return (kind << 32) | scope


def test_type_and_prefix_come_from_the_descriptor(reader):
    # Arrange: probe node is a dynamic int, the other a static bool.
    reader.put_u64(GETTER_A + TAG_OFF, _tag(3, 2))
    reader.put_u64(GETTER_B + TAG_OFF, _tag(4, 1))

    # Act
    flags, _ = discover(reader)

    # Assert
    probe = flags["BatchThumbnailMinWaitMs"]
    other = flags["OtherFlag"]
    assert probe["type"] == "int"
    assert probe["full_name"] == "DFIntBatchThumbnailMinWaitMs"
    assert other["type"] == "bool"
    assert other["full_name"] == "FFlagOtherFlag"


def test_every_kind_and_scope_maps(reader):
    # Arrange / Act / Assert
    for kind, word in od.KIND_TO_WORD.items():
        for scope, prefix in od.SCOPE_TO_PREFIX.items():
            reader.flag_map()
            reader.put_u64(GETTER_A + TAG_OFF, _tag(kind, scope))
            reader.put_u64(GETTER_B + TAG_OFF, _tag(kind, scope))
            flags, _ = discover(reader)
            info = flags["OtherFlag"]
            assert info["full_name"] == f"{prefix}{word}OtherFlag"
            assert info["type"] == od.KIND_TO_TYPE[kind]


def test_a_missing_tag_leaves_names_bare(reader):
    """A layout change must degrade to untyped, never to a wrong type."""
    # Act: fixture has no tag written.
    flags, _ = discover(reader)

    # Assert
    assert flags["OtherFlag"]["full_name"] == "OtherFlag"
    assert flags["OtherFlag"]["type"] == "unknown"


def test_typed_flags_read_their_real_values(reader):
    """The whole point: a bool must read back as a bool, not as 4 bytes."""
    # Arrange: OtherFlag is a static bool whose byte is 1.
    reader.put_u64(GETTER_B + TAG_OFF, _tag(4, 1))
    reader.put_u64(GETTER_A + TAG_OFF, _tag(3, 2))
    reader.mem[VALUE_B] = 1

    # Act
    flags, _ = discover(reader)
    od.read_flag_values(reader, flags)

    # Assert
    assert flags["OtherFlag"]["value"] is True
    assert flags["BatchThumbnailMinWaitMs"]["value"] == 15
