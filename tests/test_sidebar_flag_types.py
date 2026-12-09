"""The flag list's type badge.

A download source cannot supply a type: Roblox stores flag names without
their prefix, so a web dump is a list of bare names and every type reads as
unknown. A local dump reads the real type out of the client, so the badge
appears only when FFM genuinely knows.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.gui.api import Api  # noqa: E402
from src.core import offset_loader  # noqa: E402


class FakeFlagManager:
    def __init__(self, names, official_types, user_flags=()):
        self.preset_flags_list = list(names)
        self.official_types = dict(official_types)
        self.user_flags = list(user_flags)


@pytest.fixture
def api():
    a = Api.__new__(Api)
    a._last_refresh = 0
    return a


def types_for(api):
    return {f["name"]: f["expected_type"] for f in api.get_available_flags()}


def test_local_dump_supplies_real_types(api):
    # Arrange: a dump that recovered types and prefixes from the client.
    api.flag_manager = FakeFlagManager(
        ["DFIntSomeFlag", "FFlagOtherFlag", "FStringThirdFlag"],
        {"DFIntSomeFlag": "int", "FFlagOtherFlag": "bool",
         "FStringThirdFlag": "string"})

    # Act / Assert
    assert types_for(api) == {"DFIntSomeFlag": "int",
                              "FFlagOtherFlag": "bool",
                              "FStringThirdFlag": "string"}


def test_download_source_leaves_the_type_blank(api):
    """Bare names with no prefix: nothing can honestly be said about them."""
    # Arrange
    api.flag_manager = FakeFlagManager(
        ["SomeFlag", "OtherFlag"],
        {"SomeFlag": "unknown", "OtherFlag": "unknown"})

    # Act / Assert
    assert types_for(api) == {"SomeFlag": "unknown", "OtherFlag": "unknown"}


def test_unknown_does_not_hide_a_type_the_user_configured(api):
    """'unknown' is truthy, so it used to short-circuit the fallbacks."""
    # Arrange
    api.flag_manager = FakeFlagManager(
        ["SomeFlag"], {"SomeFlag": "unknown"},
        user_flags=[{"name": "SomeFlag", "type": "int"}])

    # Act / Assert
    assert types_for(api)["SomeFlag"] == "int"


def test_a_prefixed_name_is_typed_even_without_a_dump(api):
    # Arrange
    api.flag_manager = FakeFlagManager(["DFIntSomeFlag"], {})

    # Act / Assert
    assert types_for(api)["DFIntSomeFlag"] == "int"


def test_cache_types_reach_the_flag_list(tmp_path, monkeypatch):
    """The badge's data path: disk dump -> known names -> official_types."""
    # Arrange
    import json
    cache = tmp_path / "offsets_cache.json"
    cache.write_text(json.dumps({
        "source_build_version": "version-abc",
        "flags": {
            "SomeFlag": {"rva": "0x200000", "full_name": "DFIntSomeFlag",
                         "type": "int"},
            "OtherFlag": {"rva": "0x300000", "full_name": "FFlagOtherFlag",
                          "type": "bool"},
        },
    }), encoding="utf-8")
    monkeypatch.setattr(offset_loader, "CACHE_PATH", str(cache))

    # Act
    names, build = offset_loader._known_names_from_disk_cache()

    # Assert
    assert build == "version-abc"
    assert names == {"DFIntSomeFlag": "int", "FFlagOtherFlag": "bool"}
