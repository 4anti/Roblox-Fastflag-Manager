"""The local-discovery setting: default, persistence, and the round-trip.

The round-trip assertion is the important one. A setter that persists but a
getter that omits the key produces a toggle that silently resets on every app
open, which is a bug this project has shipped before.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.config import Config  # noqa: E402
from src.gui.api import Api  # noqa: E402


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "SETTINGS_FILE", tmp_path / "settings.json")
    a = Api.__new__(Api)
    a.settings = Config.DEFAULT_SETTINGS.copy()
    return a


def test_default_is_on():
    # Assert: Self-Dumper is active by default once external offset APIs are gone.
    assert Config.DEFAULT_SETTINGS["offset_discovery_enabled"] is True
    assert Config.DEFAULT_SETTINGS["auto_self_heal_offsets"] is True
    assert Config.DEFAULT_SETTINGS["offset_dump_values"] is True


def test_get_settings_round_trips_auto_self_heal(api):
    api.set_auto_self_heal_offsets(False)
    assert api.get_settings()["auto_self_heal_offsets"] is False
    api.set_auto_self_heal_offsets(True)
    assert api.get_settings()["auto_self_heal_offsets"] is True


def test_setter_persists(api, tmp_path):
    # Act
    api.set_offset_discovery_enabled(True)

    # Assert
    assert Config.load_settings()["offset_discovery_enabled"] is True


def test_setter_coerces_to_bool(api):
    # Act
    api.set_offset_discovery_enabled("yes")

    # Assert
    assert api.settings["offset_discovery_enabled"] is True


def test_get_settings_round_trips_the_key(api):
    # Arrange
    api.set_offset_discovery_enabled(True)

    # Act
    out = api.get_settings()

    # Assert: present and true, so the checkbox cannot revert on reload.
    assert out["offset_discovery_enabled"] is True


def test_get_settings_round_trips_the_dump_count(api):
    """The same omission previously broke the Pointer Versions card."""
    # Arrange
    api.set_offset_dump_keep(4)

    # Act
    out = api.get_settings()

    # Assert
    assert out["offset_dump_keep"] == 4


def test_dump_count_defaults_to_one(api):
    """A dump is ~2.9 MB, so keeping spares is opt-in."""
    # Assert
    assert Config.DEFAULT_SETTINGS["offset_dump_keep"] == 1
    assert api.get_settings()["offset_dump_keep"] == 1


def test_dump_count_is_clamped(api):
    # Act
    api.set_offset_dump_keep(999)
    high = api.settings["offset_dump_keep"]
    api.set_offset_dump_keep(0)
    low = api.settings["offset_dump_keep"]

    # Assert
    assert (high, low) == (10, 1)


def test_dump_count_ignores_junk(api):
    # Arrange
    api.set_offset_dump_keep(3)

    # Act
    api.set_offset_dump_keep("abc")

    # Assert: a UI glitch must not corrupt the setting.
    assert api.settings["offset_dump_keep"] == 3


# ───────────── Scan now must not report network flags as a local read ─────────────

class _FakeRM:
    is_attached = True
    module_size = 0x4000000

    def get_roblox_base(self):
        return 0x7FF600000000


def _scan_api(api, monkeypatch, source, flag_count=14858):
    from src.core import offset_loader
    api.roblox_manager = _FakeRM()
    flags = {f"F{i}": {"abs_addr": i} for i in range(flag_count)}
    monkeypatch.setattr(offset_loader, "load_offsets",
                        lambda **kw: (flags, {"Pointer": 0x8100E00}))
    monkeypatch.setattr(offset_loader, "last_source_id", lambda: source)
    return api.run_discovery_scan()


def test_scan_reports_success_only_for_a_real_local_read(api, monkeypatch):
    # Act
    out = _scan_api(api, monkeypatch, "live_discovery")

    # Assert
    assert out["success"] is True
    assert "14858" in out["message"]


def test_scan_does_not_claim_non_live_source_came_from_client(api, monkeypatch):
    """If discovery fell short and source != live_discovery, never claim success."""
    # Act
    out = _scan_api(api, monkeypatch, "bundled_baseline")

    # Assert
    assert out["success"] is False
    assert "no usable" in out["message"].lower()
    assert "14858" not in out["message"]


def test_scan_refuses_when_roblox_is_not_running(api):
    # Arrange
    api.roblox_manager = None

    # Act
    out = api.run_discovery_scan()

    # Assert
    assert out["success"] is False
