"""The Dumper's scan runs in the background and publishes real progress.

The animation is driven by these numbers, so they have to be the scan's own
counts rather than a timer pretending to advance.
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_discovery as od  # noqa: E402
from src.gui.api import Api  # noqa: E402


class FakeRM:
    is_attached = True
    module_size = 0x4000000

    def get_roblox_base(self):
        return 0x7FF600000000


@pytest.fixture
def api(monkeypatch, tmp_path):
    from src.utils.config import Config
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "SETTINGS_FILE", tmp_path / "settings.json")
    a = Api.__new__(Api)
    a.settings = Config.DEFAULT_SETTINGS.copy()
    a.roblox_manager = FakeRM()
    a.flag_manager = None
    a._clean_read_pending = False
    a._reset_scan_state()
    return a


def wait_until_settled(api, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = api.get_scan_progress()["state"]
        if state in ("done", "failed"):
            return state
        time.sleep(0.02)
    return api.get_scan_progress()["state"]


def test_progress_starts_idle(api):
    # Assert
    assert api.get_scan_progress()["state"] == "idle"


def test_scan_refuses_without_roblox(api):
    # Arrange
    api.roblox_manager = None

    # Act / Assert
    assert api.start_discovery_scan()["success"] is False


def test_a_successful_scan_publishes_its_counts(api, monkeypatch):
    # Arrange
    flags = {f"F{i}": {"abs_addr": i, "type": "bool"} for i in range(600)}
    monkeypatch.setattr(od, "discover_offsets",
                        lambda *a, **k: (flags, {"Pointer": 0x8100E00}))
    from src.core import offset_loader
    monkeypatch.setattr(offset_loader, "adopt_discovery", lambda *a, **k: None)

    # Act
    assert api.start_discovery_scan(with_values=False)["success"] is True
    state = wait_until_settled(api)

    # Assert
    out = api.get_scan_progress()
    assert state == "done"
    assert out["flag_count"] == 600
    assert out["values_read"] == 0
    assert "600" in out["message"]


def test_a_scan_that_finds_nothing_reports_failure(api, monkeypatch):
    # Arrange
    monkeypatch.setattr(od, "discover_offsets", lambda *a, **k: ({}, {}))

    # Act
    api.start_discovery_scan(with_values=False)

    # Assert
    assert wait_until_settled(api) == "failed"
    assert "FFlagList" in api.get_scan_progress()["message"]


def test_values_are_read_only_when_asked(api, monkeypatch):
    # Arrange
    flags = {f"F{i}": {"abs_addr": i, "type": "bool"} for i in range(600)}
    monkeypatch.setattr(od, "discover_offsets",
                        lambda *a, **k: (flags, {"Pointer": 0x8100E00}))
    from src.core import offset_loader
    monkeypatch.setattr(offset_loader, "adopt_discovery", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(od, "read_flag_values",
                        lambda *a, **k: calls.append(1) or 600)

    # Act
    api.start_discovery_scan(with_values=False)
    wait_until_settled(api)

    # Assert
    assert calls == []

    # Act again, this time asking for them.
    api.start_discovery_scan(with_values=True)
    wait_until_settled(api)

    # Assert
    assert calls == [1]
    assert api.get_scan_progress()["values_read"] == 600


def test_a_crash_mid_scan_is_reported_not_swallowed(api, monkeypatch):
    # Arrange
    def boom(*a, **k):
        raise RuntimeError("exploded")
    monkeypatch.setattr(od, "discover_offsets", boom)

    # Act
    api.start_discovery_scan(with_values=False)

    # Assert: the UI must not spin forever on an exception.
    assert wait_until_settled(api) == "failed"


def test_two_scans_do_not_overlap(api, monkeypatch):
    # Arrange
    import threading
    gate = threading.Event()
    monkeypatch.setattr(od, "discover_offsets",
                        lambda *a, **k: (gate.wait(2), ({}, {}))[1])

    # Act
    first = api.start_discovery_scan(with_values=False)
    second = api.start_discovery_scan(with_values=False)
    gate.set()
    wait_until_settled(api)

    # Assert
    assert first["success"] is True
    assert second["success"] is False
    assert "already running" in second["message"]


def test_the_values_toggle_persists(api):
    # Act
    api.set_offset_dump_values(True)

    # Assert
    assert api.get_settings()["offset_dump_values"] is True


def test_progress_callback_survives_a_bad_consumer():
    """A throwing callback must not take the scan down with it."""
    # Arrange
    report = od._reporter(lambda info: (_ for _ in ()).throw(ValueError("bad")))

    # Act / Assert: does not raise.
    report(stage="walk", walked=1)


def test_every_reported_name_reaches_the_stream(api, monkeypatch):
    """A poll sees every name since the last one, not only the latest, so
    the Dumper can flood them all in."""
    # Arrange
    flags = {"F0": {"abs_addr": 0, "type": "bool"}}

    def fake_discover(*a, progress=None, **k):
        for i in range(3):
            progress({"stage": "walk", "name": f"Flag{i}"})
        progress({"stage": "values", "name": "FFlagX", "value": "True"})
        progress({"stage": "walk", "walked": 9})  # no name: not a stream line
        return flags, {"Pointer": 0x8100E00}

    monkeypatch.setattr(od, "discover_offsets", fake_discover)
    from src.core import offset_loader
    monkeypatch.setattr(offset_loader, "adopt_discovery", lambda *a, **k: None)

    # Act
    api.start_discovery_scan(with_values=False)
    wait_until_settled(api)

    # Assert
    out = api.get_scan_progress()
    assert out["seq"] == 4
    assert out["recent"] == ["Flag0", "Flag1", "Flag2", "FFlagX = True"]
