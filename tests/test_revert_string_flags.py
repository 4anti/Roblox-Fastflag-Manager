"""Reverting a string flag must work wherever applying one works.

Applying a string flag already writes live memory: write_flag_at_address
handles the MSVC std::string layout, keeping short values inline (SSO) and
refusing anything over 15 bytes, which would need a foreign-allocator heap
buffer the engine would later try to free. Revert used to refuse every string
up front, so the two disagreed about the same flag through the same writer.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core.flag_manager import FlagManager  # noqa: E402

SSO_CAP = 15


class FakeRM:
    """Mirrors the real writer's contract, including its long-string refusal."""

    def __init__(self, flag_type="string"):
        self.is_attached = True
        self.flag_type = flag_type
        self.writes = []
        self.mem = {}

    def get_live_flag_address(self, name):
        return [{"abs_addr": 0x1000, "type": self.flag_type}]

    def open_process_for_write(self):
        return True

    def scan_live_flags(self, names, force_rescan=False):
        return None

    def write_flag_at_address(self, ftype, addr, value):
        if ftype == "string" and len(str(value).encode("utf-8")) > SSO_CAP:
            return False, ("JSON_ONLY|string too long for a safe live write "
                           f"(>{SSO_CAP} bytes)")
        self.writes.append((ftype, addr, value))
        self.mem[addr] = str(value)
        return True, "OK"

    def read_flag_at_address(self, ftype, addr):
        return self.mem.get(addr)


@pytest.fixture
def fm():
    m = FlagManager()
    m.save_user_flags = lambda *a, **k: True
    m._rm = FakeRM()
    return m


def _settings_on(monkeypatch):
    """Pretend local discovery is on, so the dump store is consulted."""
    from src.utils import config
    monkeypatch.setattr(config.Config, "load_settings",
                        staticmethod(lambda: {"offset_discovery_enabled": True}))


def test_a_short_string_flag_reverts_in_memory(fm):
    # Arrange
    fm.user_flags = [{"name": "DFStringTelemetryV2Url", "value": "changed",
                      "type": "string", "enabled": True,
                      "original_value": "null"}]

    # Act
    res = fm.revert_one_to_original("DFStringTelemetryV2Url")

    # Assert
    assert res["ok"] is True
    assert ("string", 0x1000, "null") in fm._rm.writes


def test_a_reverted_string_is_verified_by_reading_it_back(fm):
    # Arrange
    fm.user_flags = [{"name": "S", "value": "changed", "type": "string",
                      "enabled": True, "original_value": "null"}]

    # Act
    res = fm.revert_one_to_original("S")

    # Assert: a correct write must not report itself unverified.
    assert res["verified"] is True


def test_a_string_default_of_empty_is_a_real_default(fm, monkeypatch):
    """An empty string is what many string flags actually ship with.

    Treating "" as "nothing captured" sent these to the name-prefix guess,
    which returns "" for a string, so the revert reported no_original and
    silently did nothing.
    """
    # Arrange
    _settings_on(monkeypatch)
    from src.core import flag_defaults
    monkeypatch.setattr(flag_defaults, "get", lambda name: "")
    fm.user_flags = [{"name": "FStringTerrainMaterialTable2022",
                      "value": "something", "type": "string", "enabled": True}]

    # Act
    res = fm.revert_one_to_original("FStringTerrainMaterialTable2022")

    # Assert
    assert res["ok"] is True
    assert ("string", 0x1000, "") in fm._rm.writes


def test_an_empty_value_is_still_not_a_default_for_an_int(fm, monkeypatch):
    # Arrange: "" means "nothing captured" for every non-string type.
    _settings_on(monkeypatch)
    from src.core import flag_defaults
    monkeypatch.setattr(flag_defaults, "get", lambda name: "")
    fm._rm = FakeRM(flag_type="int")
    fm.user_flags = [{"name": "SomeCount", "value": "5", "type": "int",
                      "enabled": True}]

    # Act
    res = fm.revert_one_to_original("SomeCount")

    # Assert: falls through to the prefix guess rather than writing "".
    assert ("int", 0x1000, "") not in fm._rm.writes


def test_a_long_string_is_still_refused(fm):
    """The guard that matters: a heap-backed string cannot be written live.

    The engine would later call operator delete on a buffer we allocated, and
    the 32-byte object cannot be written atomically against concurrent reads.
    Both crash. This must stay refused no matter how the gate is rearranged.
    """
    # Arrange
    long_value = "https://telemetry.example.com/v2/endpoint"
    assert len(long_value) > SSO_CAP
    fm.user_flags = [{"name": "S", "value": "x", "type": "string",
                      "enabled": True, "original_value": long_value}]

    # Act
    res = fm.revert_one_to_original("S")

    # Assert
    assert res["ok"] is False
    assert fm._rm.writes == []


def test_a_refused_long_string_says_why(fm):
    # Arrange
    fm.user_flags = [{"name": "S", "value": "x", "type": "string",
                      "enabled": True,
                      "original_value": "https://telemetry.example.com/v2"}]

    # Act
    res = fm.revert_one_to_original("S")

    # Assert: "its memory page may be locked" sent a reader down the wrong
    # path once already; the length is the actual reason.
    assert res["reason"] == "too_long_for_live"


def test_an_untyped_flag_is_still_refused(fm):
    # Arrange
    fm.user_flags = [{"name": "U", "value": "x", "type": "unknown",
                      "enabled": True, "original_value": "1"}]

    # Act
    res = fm.revert_one_to_original("U")

    # Assert
    assert res["ok"] is False
    assert res["reason"] == "not_memory_writable"
