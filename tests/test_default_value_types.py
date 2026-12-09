"""A default value is only ever read when the flag's type is known.

The Dumper's captured defaults came back corrupted: every bool, float and
string was stored as a raw 4-byte int, so Revert to Default wrote nonsense.
The cause was a fallback that read four bytes at the address whenever the type
was unknown -- which is every flag, when the offsets came from a download
source rather than a local dump.
"""

import json
import os
import struct
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import flag_defaults, offset_discovery as od  # noqa: E402

# _read_i32 validates the address, so the tests use a plausible one.
ADDR = 0x7FF600001000


class FakeReader:
    """Holds one std::string-ish blob; any read returns a slice of it."""

    def __init__(self, blob=b"\x2a\x00\x00\x00" * 8):
        self.blob = blob
        self.reads = []

    def read_memory_external(self, addr, size, allow_partial=False):
        self.reads.append((addr, size))
        return self.blob[:size]


def test_an_untyped_flag_yields_no_value():
    # Arrange
    reader = FakeReader()

    # Act
    value = od._read_typed_value(reader, ADDR, "unknown")

    # Assert: guessing an int here is what corrupted the store.
    assert value is None


def test_a_flag_with_no_type_at_all_yields_no_value():
    # Act / Assert
    assert od._read_typed_value(FakeReader(), ADDR, None) is None


def test_a_bool_reads_one_byte_not_four():
    # Arrange
    reader = FakeReader(b"\x01\xff\xff\xff")

    # Act
    value = od._read_typed_value(reader, ADDR, "bool")

    # Assert: the three neighbouring bytes must not reach the value.
    assert value is True
    assert reader.reads == [(ADDR, 1)]


def test_an_int_reads_a_signed_32_bit():
    # Arrange
    reader = FakeReader(struct.pack("<i", -7))

    # Act / Assert
    assert od._read_typed_value(reader, ADDR, "int") == -7


def test_a_float_is_not_reported_as_its_bit_pattern():
    # Arrange
    reader = FakeReader(struct.pack("<f", 0.5))

    # Act
    value = od._read_typed_value(reader, ADDR, "float")

    # Assert
    assert value == 0.5


def test_untyped_flags_contribute_nothing_to_a_value_pass():
    # Arrange: exactly the shape a download source produces.
    flags = {f"F{i}": {"abs_addr": ADDR + i, "type": "unknown"}
             for i in range(10)}

    # Act
    read = od.read_flag_values(FakeReader(), flags)

    # Assert: nothing read means nothing is saved, so the store stays clean.
    assert read == 0
    assert all("value" not in info for info in flags.values())


def test_a_store_written_before_types_were_known_is_discarded(tmp_path, monkeypatch):
    # Arrange: a v1 file, i.e. one whose values were read without types.
    path = tmp_path / "flag_defaults.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "build_version": "version-abc",
        "values": {"SomeBoolFlag": 0, "SomeUrlFlag": 37358128},
    }), encoding="utf-8")
    monkeypatch.setattr(flag_defaults, "store_path", lambda: str(path))
    flag_defaults.reset_cache()

    # Act
    loaded = flag_defaults._load()

    # Assert: unrepairable, so it must not be served as if it were real.
    assert loaded["values"] == {}
    assert loaded["build_version"] == ""


def test_a_current_store_is_kept(tmp_path, monkeypatch):
    # Arrange
    path = tmp_path / "flag_defaults.json"
    path.write_text(json.dumps({
        "schema_version": flag_defaults.SCHEMA_VERSION,
        "build_version": "version-abc",
        "values": {"SomeBoolFlag": False, "SomeUrlFlag": "https://example.com"},
    }), encoding="utf-8")
    monkeypatch.setattr(flag_defaults, "store_path", lambda: str(path))
    flag_defaults.reset_cache()

    # Act
    loaded = flag_defaults._load()

    # Assert: the types survive the round trip.
    assert loaded["values"]["SomeBoolFlag"] is False
    assert loaded["values"]["SomeUrlFlag"] == "https://example.com"


def test_reading_values_is_refused_when_the_offsets_are_not_a_local_dump(monkeypatch):
    # Arrange
    from src.core import offset_loader
    from src.gui.api import Api

    api = Api.__new__(Api)
    api.roblox_manager = type("RM", (), {"is_attached": True})()
    monkeypatch.setattr(offset_loader, "session_flags",
                        lambda: {"F": {"abs_addr": 1, "type": "unknown"}})
    monkeypatch.setattr(offset_loader, "last_source_id", lambda: "bundled_baseline")

    # Act
    result = api.read_flag_values()

    # Assert: a clear reason beats silently storing 15000 wrong values.
    assert result["success"] is False
    assert "offline catalog" in result["message"]
