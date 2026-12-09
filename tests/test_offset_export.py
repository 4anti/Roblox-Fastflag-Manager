"""Exporting the loaded offsets as .hpp / .json / .txt.

The .hpp shape matters: it is meant to drop straight into the same tooling
that consumes the published dumps, so it must round-trip through the loader's
own parser.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader  # noqa: E402


BASE = 0x7FF600000000


@pytest.fixture(autouse=True)
def loaded():
    offset_loader.reset_cache()
    offset_loader._session_cache = {
        "base_addr": BASE,
        "flags": {
            "SomeFlag": {"abs_addr": BASE + 0x200000, "full_name": "FFlagSomeFlag",
                         "type": "bool", "source": "live_discovery"},
            "OtherFlag": {"abs_addr": BASE + 0x300000, "full_name": "FIntOtherFlag",
                          "type": "int", "source": "live_discovery"},
        },
        "structs": {"Pointer": 0x8A927F8, "ToFlag": 0x30, "ToValue": 0xC0},
    }
    offset_loader._last_source_build = "version-abcdef0123456789"
    offset_loader._last_source_id = "live_discovery"
    yield
    offset_loader.reset_cache()


def test_unknown_format_is_refused():
    assert offset_loader.export_offsets("exe") is None


def test_nothing_loaded_exports_nothing():
    # Arrange
    offset_loader.reset_cache()

    # Act / Assert
    assert offset_loader.export_offsets("json") is None


def test_json_carries_flags_and_layout():
    # Act
    data = json.loads(offset_loader.export_offsets("json"))

    # Assert
    assert data["build_version"] == "version-abcdef0123456789"
    assert data["source"] == "live_discovery"
    assert data["flags"]["FFlagSomeFlag"]["rva"] == "0x200000"
    assert data["struct_offsets"]["ToFlag"] == "0x30"


def test_txt_lists_every_flag():
    # Act
    out = offset_loader.export_offsets("txt")

    # Assert
    assert "FFlagSomeFlag = 0x200000" in out
    assert "FIntOtherFlag = 0x300000" in out
    assert "version-abcdef0123456789" in out


def test_hpp_round_trips_through_the_loader_parser():
    """The export is only useful if the project's own parser can read it."""
    # Act
    out = offset_loader.export_offsets("hpp")
    flags, structs = offset_loader._parse_hpp(out.encode("utf-8"), BASE)

    # Assert
    assert structs["Pointer"] == 0x8A927F8
    assert flags["SomeFlag"]["abs_addr"] == BASE + 0x200000
    assert flags["OtherFlag"]["abs_addr"] == BASE + 0x300000


def test_hpp_uses_full_flag_names():
    # Act
    out = offset_loader.export_offsets("hpp")

    # Assert: the prefix is what makes a name usable elsewhere.
    assert "uintptr_t FFlagSomeFlag = 0x200000;" in out
    assert "uintptr_t SomeFlag = " not in out


# ───────────────────── values read from the client ─────────────────────

def _with_values():
    f = offset_loader._session_cache["flags"]
    f["SomeFlag"]["value"] = True
    f["OtherFlag"]["value"] = 42


def test_json_carries_values_when_they_were_read():
    # Arrange
    _with_values()

    # Act
    data = json.loads(offset_loader.export_offsets("json"))

    # Assert
    assert data["values_read"] == 2
    assert data["flags"]["FFlagSomeFlag"]["value"] is True
    assert data["flags"]["FIntOtherFlag"]["value"] == 42


def test_json_omits_value_when_it_was_not_read():
    # Act
    data = json.loads(offset_loader.export_offsets("json"))

    # Assert
    assert data["values_read"] == 0
    assert "value" not in data["flags"]["FFlagSomeFlag"]


def test_txt_appends_the_value_as_a_comment():
    # Arrange
    _with_values()

    # Act
    out = offset_loader.export_offsets("txt")

    # Assert
    assert "FIntOtherFlag = 0x300000    # = 42" in out


def test_hpp_stays_compilable_with_values():
    """Values ride as trailing comments, so the header still parses."""
    # Arrange
    _with_values()

    # Act
    out = offset_loader.export_offsets("hpp")

    # Assert
    assert "uintptr_t FIntOtherFlag = 0x300000;  // 42" in out
    flags, structs = offset_loader._parse_hpp(out.encode("utf-8"), BASE)
    assert structs["Pointer"] == 0x8A927F8
    assert flags["OtherFlag"]["abs_addr"] == BASE + 0x300000


def test_export_says_when_values_are_missing():
    # Act / Assert
    assert "Values not read" in offset_loader.export_offsets("hpp")
