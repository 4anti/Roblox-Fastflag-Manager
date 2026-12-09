"""Tests for zero-click startup update -> dump pipeline and channel tracking."""

import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader  # noqa: E402
from src.core.flag_manager import FlagManager  # noqa: E402
from src.core.roblox_manager import RobloxManager  # noqa: E402
from src.core.version_changer import channel, deployment  # noqa: E402
from src.gui.api import Api  # noqa: E402
from src.utils.config import Config  # noqa: E402


def _make_api(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(Config, "USER_FLAGS_FILE", tmp_path / "user_flags.json")
    monkeypatch.setattr(offset_loader, "CACHE_PATH", str(tmp_path / "offsets_cache.json"))
    monkeypatch.setattr(offset_loader, "_migrate_legacy_cache_if_needed", lambda: None)
    offset_loader.reset_cache()
    deployment._cache_reset()

    a = Api.__new__(Api)
    a.settings = Config.DEFAULT_SETTINGS.copy()
    a.processed_pids = set()
    a._clean_read_pending = False
    a._needs_ui_refresh = False
    a._fix_state = "idle"
    a._fix_progress = 0
    a._fix_message = ""
    a._fix_cancel = False
    a._deferred_update_pending = False
    a._startup_sync_lock = threading.Lock()
    a._self_heal_lock = threading.Lock()
    a._self_heal_attempted = set()
    a._reset_scan_state()
    a._reset_auto_dump_state()
    a._reset_startup_state()

    a.flag_manager = FlagManager.__new__(FlagManager)
    a.flag_manager._lock = threading.Lock()
    a.flag_manager.user_flags = []
    a.flag_manager.official_types = {}
    a.flag_manager.official_prefixes = {}
    a.flag_manager.preset_flags_list = []
    a.flag_manager.offsets_loaded = True
    a.flag_manager.offsets_loading = False
    a.flag_manager.flags_applied = False
    a.flag_manager.load_offsets = lambda *x, **y: None
    a.roblox_manager = None
    return a


def test_channel_normalization_and_endpoint_selection(monkeypatch):
    assert channel.normalize_channel(None) == "production"
    assert channel.normalize_channel("") == "production"
    assert channel.normalize_channel("LIVE") == "production"
    assert channel.normalize_channel("zlive") == "zlive"
    assert channel.normalize_channel("bad/channel") == "production"

    seen_urls = []
    monkeypatch.setattr(
        deployment, "_http_get_json",
        lambda url: seen_urls.append(url) or {"clientVersionUpload": "version-deadbeef12345678"},
    )
    deployment._cache_reset()
    guid = deployment.get_latest_channel_guid("zlive")
    assert guid == "version-deadbeef12345678"
    assert seen_urls == ["https://clientsettingscdn.roblox.com/v2/client-version/WindowsPlayer/channel/zlive"]


def test_startup_installs_missing_roblox_then_extracts_flags(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    steps = []

    monkeypatch.setattr(channel, "pin_configured_channel", lambda ch=None: True)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: "unknown"))
    monkeypatch.setattr(deployment, "get_latest_channel_guid", lambda ch=None: "version-fresh123")

    def fake_upgrade(target, on_progress=None, should_cancel=None):
        steps.append(("upgrade", target, api._startup_state["phase"], api._startup_state["next_step"]))
        if on_progress:
            on_progress(1, 2, "RobloxApp.zip")
        return {"ok": True, "state": "installed"}

    def fake_dump(mode, with_values, installed_build, startup_mirror=False):
        steps.append(("dump", mode, installed_build, startup_mirror, api._startup_state["phase"]))
        api._auto_dump_state.update(state="done", flag_count=14200, build_version=installed_build)

    monkeypatch.setattr(api, "_perform_roblox_upgrade_sync", fake_upgrade)
    monkeypatch.setattr(api, "_run_auto_dump_core", fake_dump)

    st = api._startup_sync_once()
    assert st["state"] == "ready"
    assert st["flag_count"] == 14200
    assert st["roblox_installed"] == "version-fresh123"
    assert len(steps) == 2
    assert steps[0][0] == "upgrade" and steps[0][1] == "version-fresh123"
    assert steps[0][2] == "installing_roblox"
    assert "extract FastFlags" in steps[0][3]
    assert steps[1] == ("dump", "clean_hidden", "version-fresh123", True, "extracting_flags")


def test_startup_updates_outdated_roblox_first_then_dumps(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    events = []

    monkeypatch.setattr(channel, "pin_configured_channel", lambda ch=None: True)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: "version-old111"))
    monkeypatch.setattr(deployment, "get_latest_channel_guid", lambda ch=None: "version-new222")

    def fake_upgrade(target, on_progress=None, should_cancel=None):
        events.append(("updating_roblox", api._startup_state["headline"], api._startup_state["next_step"]))
        return {"ok": True, "state": "installed"}

    def fake_dump(mode, with_values, installed_build, startup_mirror=False):
        events.append(("dumping", mode, installed_build))
        api._auto_dump_state.update(state="done", flag_count=15000, build_version=installed_build)

    monkeypatch.setattr(api, "_perform_roblox_upgrade_sync", fake_upgrade)
    monkeypatch.setattr(api, "_run_auto_dump_core", fake_dump)

    st = api._startup_sync_once()
    assert st["state"] == "ready"
    assert st["offsets_build"] == "version-new222"
    assert events[0][0] == "updating_roblox"
    assert "updating Roblox first" in events[0][1]
    assert "extract FastFlags" in events[0][2]
    assert events[1] == ("dumping", "clean_hidden", "version-new222")


def test_startup_never_kills_running_roblox_and_defers_update(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    killed = []

    class LiveRM:
        is_attached = True

        def find_roblox_process(self):
            return 9001

        def attach(self):
            return True

        def kill_roblox(self):
            killed.append(True)
            return 1

    api.roblox_manager = LiveRM()
    monkeypatch.setattr(channel, "pin_configured_channel", lambda ch=None: True)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: "version-oldrun"))
    monkeypatch.setattr(deployment, "get_latest_channel_guid", lambda ch=None: "version-newchan")
    monkeypatch.setattr(api, "_local_dump_is_serving", lambda b: True)

    st = api._startup_sync_once()
    assert killed == []
    assert st["state"] == "waiting_roblox_close"
    assert st["can_close_and_update"] is True
    assert api._deferred_update_pending is True

    # Clicking Close Roblox & Update closes Roblox and triggers sync.
    triggered = []
    monkeypatch.setattr(api, "trigger_startup_sync", lambda: triggered.append(True) or {"state": "started"})
    api.close_roblox_and_update()
    assert killed == [True]
    assert triggered == [True]
    assert api._deferred_update_pending is False


def test_startup_ready_immediately_when_build_and_dump_already_match(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    monkeypatch.setattr(channel, "pin_configured_channel", lambda ch=None: True)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: "version-cur999"))
    monkeypatch.setattr(deployment, "get_latest_channel_guid", lambda ch=None: "version-cur999")
    monkeypatch.setattr(offset_loader, "last_source_build", lambda: "version-cur999")
    monkeypatch.setattr(offset_loader, "session_flags", lambda: {f"F{i}": {} for i in range(600)})
    monkeypatch.setattr(api, "_run_auto_dump_core", lambda *a, **k: pytest.fail("should not dump"))

    st = api._startup_sync_once()
    assert st["state"] == "ready"
    assert st["flag_count"] == 600


def test_set_roblox_channel_persists_pins_and_syncs(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    pinned = []
    synced = []
    monkeypatch.setattr(channel, "pin_configured_channel", lambda ch=None: pinned.append(ch) or True)
    monkeypatch.setattr(api, "trigger_startup_sync", lambda: synced.append(True) or {"state": "started"})

    res = api.set_roblox_channel("znext")
    assert res == {"success": True, "channel": "znext"}
    assert api.get_settings()["roblox_channel"] == "znext"
    assert Config.load_settings()["roblox_channel"] == "znext"
    assert pinned == ["znext"]
    assert synced == [True]
