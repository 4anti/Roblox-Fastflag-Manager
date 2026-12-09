"""Tests for Self-Dumper background auto-heal, 1-click Auto-Dump, and batched snapshot reads."""

import json
import os
import struct
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import flag_defaults, offset_discovery as od, offset_loader  # noqa: E402
from src.core.flag_manager import FlagManager  # noqa: E402
from src.core.roblox_manager import RobloxManager  # noqa: E402
from src.gui.api import Api  # noqa: E402
from src.utils.config import Config  # noqa: E402


BUILD = "version-1111222233334444"
BASE = 0x7FF600000000


def _make_api(tmp_path, monkeypatch):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(Config, "USER_FLAGS_FILE", tmp_path / "user_flags.json")
    monkeypatch.setattr(offset_loader, "CACHE_PATH", str(tmp_path / "offsets_cache.json"))
    monkeypatch.setattr(offset_loader, "_migrate_legacy_cache_if_needed", lambda: None)
    monkeypatch.setattr(flag_defaults, "store_path", lambda: str(tmp_path / "flag_defaults.json"))
    flag_defaults.reset_cache()
    offset_loader.reset_cache()

    a = Api.__new__(Api)
    a.settings = Config.DEFAULT_SETTINGS.copy()
    a.processed_pids = set()
    a._clean_read_pending = False
    a._needs_ui_refresh = False
    a._self_heal_lock = threading.Lock()
    a._self_heal_attempted = set()
    a._reset_scan_state()
    a._reset_auto_dump_state()
    a.flag_manager = FlagManager.__new__(FlagManager)
    a.flag_manager._lock = threading.Lock()
    a.flag_manager.user_flags = []
    a.flag_manager.official_types = {}
    a.flag_manager.official_prefixes = {}
    a.flag_manager.preset_flags_list = []
    a.flag_manager.offsets_loaded = True
    a.flag_manager.offsets_loading = False
    a.flag_manager.flags_applied = False
    a.flag_manager._watchdog_paused = False
    a.flag_manager.pause_watchdog = lambda: setattr(a.flag_manager, "_watchdog_paused", True)
    a.flag_manager.resume_watchdog = lambda: setattr(a.flag_manager, "_watchdog_paused", False)
    a.roblox_manager = None
    return a


def _sample_flags(count=550):
    flags = {}
    for i in range(count):
        flags[f"TestFlag{i}"] = {
            "abs_addr": BASE + 0x200000 + i * 8,
            "full_name": f"FFlagTestFlag{i}",
            "type": "bool",
            "source": "live_discovery",
            "value": (i % 2 == 0),
        }
    return flags, {"Pointer": 0x8100E00, "ToFlag": 0x50, "ToValue": 0x28}


def _wait_auto_dump(api, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = api.get_auto_dump_progress()["state"]
        if st in ("done", "failed", "cancelled"):
            return st
        time.sleep(0.02)
    return api.get_auto_dump_progress()["state"]


def test_batched_snapshot_reads_all_types_with_single_region_read():
    arena_base = 0x10000000
    buf = bytearray(0x200)
    buf[0x10] = 1                                      # bool True
    struct.pack_into("<i", buf, 0x20, -42)             # int -42
    struct.pack_into("<f", buf, 0x30, 3.5)             # float 3.5
    # inline std::string ("hello", size=5, cap=15) at 0x40
    buf[0x40:0x45] = b"hello"
    struct.pack_into("<Q", buf, 0x40 + 0x10, 5)
    struct.pack_into("<Q", buf, 0x40 + 0x18, 15)

    class SnapReader:
        def __init__(self):
            self.calls = 0

        def query_region(self, addr):
            if arena_base <= addr < arena_base + len(buf):
                return {"base": arena_base, "size": len(buf), "state": 0x1000, "protect": 0x04}
            return None

        def read_memory_external(self, addr, size, allow_partial=False):
            self.calls += 1
            if addr >= arena_base and addr + size <= arena_base + len(buf):
                off = addr - arena_base
                return bytes(buf[off:off + size])
            return None

    flags = {
        "BoolFlag": {"abs_addr": arena_base + 0x10, "type": "bool"},
        "IntFlag": {"abs_addr": arena_base + 0x20, "type": "int"},
        "FloatFlag": {"abs_addr": arena_base + 0x30, "type": "float"},
        "StrFlag": {"abs_addr": arena_base + 0x40, "type": "string"},
    }
    reader = SnapReader()
    count = od.read_flag_values(reader, flags)

    assert count == 4
    assert flags["BoolFlag"]["value"] is True
    assert flags["IntFlag"]["value"] == -42
    assert flags["FloatFlag"]["value"] == pytest.approx(3.5)
    assert flags["StrFlag"]["value"] == "hello"
    # Snapshot should read the contiguous region once rather than 4+ times.
    assert reader.calls == 1


def test_check_auto_dump_preconditions_detects_dirty_and_clean(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: BUILD))
    monkeypatch.setattr(RobloxManager, "clientapp_json_has_flags", staticmethod(lambda: False))

    pre = api.check_auto_dump_preconditions()
    assert pre["ready"] is True
    assert pre["roblox_running"] is False
    assert pre["is_dirty"] is False
    assert pre["needs_dump"] is True

    class RunningRM:
        def find_roblox_process(self):
            return 4321

    api.roblox_manager = RunningRM()
    pre_clean = api.check_auto_dump_preconditions()
    assert pre_clean["roblox_running"] is True
    assert pre_clean["is_dirty"] is False

    api.flag_manager.flags_applied = True
    pre_dirty = api.check_auto_dump_preconditions()
    assert pre_dirty["is_dirty"] is True


def test_start_auto_dump_prompts_choice_when_running_dirty(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: BUILD))
    monkeypatch.setattr(RobloxManager, "clientapp_json_has_flags", staticmethod(lambda: True))
    api.roblox_manager = type("RM", (), {"find_roblox_process": lambda self: 9999})()

    res = api.start_auto_dump("auto")
    assert res["state"] == "needs_choice"


def test_start_auto_dump_hidden_clean_backs_up_json_and_terminates_temp_pid(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    vdir = tmp_path / "Roblox" / "Versions" / BUILD
    cs_dir = vdir / "ClientSettings"
    cs_dir.mkdir(parents=True)
    json_path = cs_dir / "ClientAppSettings.json"
    original_json = b'{"FFlagUserFlag": true}'
    json_path.write_bytes(original_json)

    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: BUILD))
    monkeypatch.setattr(RobloxManager, "get_writable_version_dirs", staticmethod(lambda: [str(vdir)]))
    monkeypatch.setattr(RobloxManager, "global_clientapp_path", staticmethod(lambda: None))

    live_pids = []
    terminated = []
    hidden_calls = []

    monkeypatch.setattr(RobloxManager, "find_all_roblox_pids",
                        staticmethod(lambda exe="robloxplayerbeta.exe": list(live_pids)))
    monkeypatch.setattr(RobloxManager, "terminate_pids",
                        staticmethod(lambda pids: terminated.extend(pids) or len(pids)))
    monkeypatch.setattr(RobloxManager, "hide_roblox_windows",
                        staticmethod(lambda pids=None: hidden_calls.append(list(pids or [])) or 1))

    saw_cleared_json_during_launch = []

    class FakeLauncher(RobloxManager):
        def __init__(self, pid=None):
            self.pid = pid
            self.is_attached = False
            self.base_address = 0
            self.module_size = 0x4000000

        def find_roblox_process(self):
            return None

        def launch_hidden_for_dump(self, target_build=None):
            saw_cleared_json_during_launch.append(json.loads(json_path.read_text("utf-8")))
            live_pids.append(7777)
            return True, 7777, BUILD

        def attach_pid(self, pid):
            if pid in live_pids:
                self.pid = pid
                self.is_attached = True
                return True
            return False

        def get_roblox_base(self):
            return BASE

        def read_memory_external(self, addr, size, allow_partial=False):
            return b"\x4D\x5A" + b"\x00" * (size - 2)

        def get_running_build_string(self):
            return BUILD

    # Patch module-level RobloxManager constructor used inside _auto_dump_worker
    import src.core.roblox_manager as rm_mod
    monkeypatch.setattr(rm_mod, "RobloxManager", FakeLauncher)
    api.roblox_manager = FakeLauncher()

    flags, structs = _sample_flags(8100)
    monkeypatch.setattr(od, "discover_offsets", lambda *a, **k: (flags, structs))
    monkeypatch.setattr(od, "read_flag_values", lambda *a, **k: 8100)

    res = api.start_auto_dump("auto", with_values=True)
    assert res["state"] == "started"
    assert res["mode"] == "clean_hidden"

    state = _wait_auto_dump(api)
    out = api.get_auto_dump_progress()
    assert state == "done"
    assert out["flag_count"] == 8100
    assert out["values_read"] == 8100
    assert saw_cleared_json_during_launch == [{}]
    assert 7777 in terminated
    assert json_path.read_bytes() == original_json
    assert offset_loader.last_source_build() == BUILD
    assert flag_defaults._load()["build_version"] == BUILD
    assert api.flag_manager._watchdog_paused is False


def test_cancel_auto_dump_cleans_up_temp_pid_and_restores_json(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)
    vdir = tmp_path / "Roblox" / "Versions" / BUILD
    cs_dir = vdir / "ClientSettings"
    cs_dir.mkdir(parents=True)
    json_path = cs_dir / "ClientAppSettings.json"
    json_path.write_text('{"FFlagKeepMe": 123}', encoding="utf-8")

    monkeypatch.setattr(RobloxManager, "get_roblox_version_string", staticmethod(lambda: BUILD))
    monkeypatch.setattr(RobloxManager, "get_writable_version_dirs", staticmethod(lambda: [str(vdir)]))
    monkeypatch.setattr(RobloxManager, "global_clientapp_path", staticmethod(lambda: None))

    live_pids = []
    terminated = []
    monkeypatch.setattr(RobloxManager, "find_all_roblox_pids",
                        staticmethod(lambda exe="robloxplayerbeta.exe": list(live_pids)))
    monkeypatch.setattr(RobloxManager, "terminate_pids",
                        staticmethod(lambda pids: terminated.extend(pids) or len(pids)))
    monkeypatch.setattr(RobloxManager, "hide_roblox_windows", staticmethod(lambda pids=None: 0))

    class SlowLauncher(RobloxManager):
        def __init__(self, pid=None):
            self.pid = pid
            self.is_attached = False
            self.module_size = 0x1000

        def find_roblox_process(self):
            return None

        def launch_hidden_for_dump(self, target_build=None):
            live_pids.append(8888)
            return True, 8888, BUILD

        def attach_pid(self, pid):
            return True

        def get_roblox_base(self):
            return 0  # keeps loop waiting until cancel arrives

    import src.core.roblox_manager as rm_mod
    monkeypatch.setattr(rm_mod, "RobloxManager", SlowLauncher)
    api.roblox_manager = SlowLauncher()

    assert api.start_auto_dump("clean_hidden")["state"] == "started"
    time.sleep(0.15)
    api.cancel_auto_dump()
    assert _wait_auto_dump(api) == "cancelled"
    assert 8888 in terminated
    assert json.loads(json_path.read_text("utf-8")) == {"FFlagKeepMe": 123}


def test_maybe_self_heal_offsets_runs_once_per_pid_and_build(tmp_path, monkeypatch):
    api = _make_api(tmp_path, monkeypatch)

    class AttachedRM:
        pid = 5001
        is_attached = True
        module_size = 0x4000000

        def get_roblox_base(self):
            return BASE

        def get_running_build_string(self):
            return BUILD

    api.roblox_manager = AttachedRM()
    monkeypatch.setattr(RobloxManager, "clientapp_json_has_flags", staticmethod(lambda: False))

    flags, structs = _sample_flags(8100)
    calls = []
    monkeypatch.setattr(od, "discover_offsets", lambda *a, **k: calls.append(1) or (flags, structs))
    monkeypatch.setattr(od, "read_flag_values", lambda *a, **k: 8100)

    # 1st attempt: heals & adopts offsets
    assert api._maybe_self_heal_offsets(5001) is True
    assert len(calls) == 1
    assert offset_loader.last_source_build() == BUILD
    assert "FFlagTestFlag0" in api.flag_manager.official_types

    # 2nd attempt on same pid + build: short-circuits
    assert api._maybe_self_heal_offsets(5001) is False
    assert len(calls) == 1

    # Respects disabled setting
    offset_loader.reset_cache()
    api._self_heal_attempted.clear()
    api.settings["auto_self_heal_offsets"] = False
    assert api._maybe_self_heal_offsets(5001) is False
    assert len(calls) == 1


def test_run_discovery_with_settle_uses_real_discover_and_value_reader_signatures(tmp_path, monkeypatch):
    """Unmocked call through offset_discovery.discover_offsets + read_flag_values
    guards against keyword-argument or cancel-protocol mismatches (TypeError)."""
    api = _make_api(tmp_path, monkeypatch)

    class DeadReader:
        module_size = 0x1000

        def query_region(self, addr):
            return None

        def read_memory_external(self, addr, size, allow_partial=False):
            return None

    events = []
    out = api._run_discovery_with_settle(
        DeadReader(), BASE, BUILD,
        max_wait_s=0.05,
        should_cancel=lambda: False,
        progress=events.append,
    )
    assert out == ({}, {}, 0, False)

    # Also exercise value reader + _CancelFlag path with real read_flag_values
    monkeypatch.setattr(od, "discover_offsets", lambda reader, base, ms, cancel=None, progress=None: _sample_flags(8100))
    cancelled = {"flag": False}
    best_flags, best_structs, val_count, was_cancelled = api._run_discovery_with_settle(
        DeadReader(), BASE, BUILD,
        max_wait_s=0.1,
        with_values=True,
        should_cancel=lambda: cancelled["flag"],
        progress=events.append,
    )
    assert len(best_flags) == 8100
    assert val_count == 0
    assert was_cancelled is False

