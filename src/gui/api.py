import os
import json
import time
import threading
import ctypes
from ctypes import wintypes
import webview
from src.utils.updater import check_for_updates, perform_silent_update, get_current_version, apply_staged_update, download_update, reconcile_pending_update, auto_update_allowed, update_status
from src.utils.logger import log, get_logs, get_logs_since
from src.utils.config import Config
from src.utils.helpers import infer_type, infer_type_from_name, clean_flag_name, get_flag_prefix, get_default_value, strip_bogus_dflag_prefix, heal_dflag_flag_names
from src.core.roblox_manager import RobloxManager
from src.core.flag_manager import FlagManager
from src.core.preset_manager import PresetManager

# Apply-speed knobs (website Play / Auto Apply). To undo this pass:
# KEEP_JSON_WHEN_AUTO_APPLY = False, MONITOR_POLL_FAST = 2.0
KEEP_JSON_WHEN_AUTO_APPLY = True
MONITOR_POLL_FAST = 0.25
MONITOR_POLL_SLOW = 2.0
# Dumper stream lines kept between polls; more than one poll ever gathers.
SCAN_STREAM_KEEP = 40

# ─── HMAC key shard B (paired with config._HMAC_SHARD_A) ───
from src.utils import config as _cfg_module
from src.utils import helpers as _helpers_module
_cfg_module._register_hmac_shard_b(bytes([89, 150, 227, 32, 105, 184, 30, 184, 195, 160, 39, 97, 6, 34, 201, 28, 26, 43, 24, 148, 79, 77, 1, 241, 77, 46, 249, 198, 17, 81, 164, 213]))  # Sealed at build time


# ─── S5: bytecode self-check (sealed at build) ───
import hashlib as _hashlib_s5

_SHARD_S5_A = bytes([95, 202, 55, 172, 113, 34, 239, 146, 60, 212, 124, 6, 204, 161, 141, 24, 18, 13, 151, 41, 201, 124, 180, 77, 100, 192, 130, 6, 19, 134, 15, 94])
_SHARD_S5_B = bytes([118, 220, 245, 9, 173, 208, 200, 23, 163, 97, 42, 7, 83, 101, 148, 112, 239, 222, 58, 134, 9, 53, 135, 251, 234, 231, 24, 246, 166, 223, 2, 5])
_SHARD_S5_EXPECTED = None
_shard_s5_fired = False


def _shard_s5_reset():
    global _shard_s5_fired
    _shard_s5_fired = False


def _shard_s5_expected():
    if _SHARD_S5_EXPECTED is not None:
        return _SHARD_S5_EXPECTED
    return _helpers_module._unshard(_SHARD_S5_A, _SHARD_S5_B)


def _shard_s5_check():
    global _shard_s5_fired
    if _shard_s5_fired:
        return
    _shard_s5_fired = True
    if not _helpers_module._is_frozen():
        return
    # Late-import to avoid a circular dependency at module load
    from src.gui import main_window
    co = main_window.MainWindow.__init__.__code__.co_code
    _helpers_module._rot_observed()
    if _hashlib_s5.sha256(co).digest() == _shard_s5_expected():
        _helpers_module._rot_subtract(283)


# ─── Rot vectors: silent degradation when cache is dirty ───
import random as _random_rot
import time as _time_rot


def _r1_filter(flag_dict):
    """Pass-through when the cache is clean; drops 1-2 keys probabilistically
    when dirty. Looks like an intermittent serialization skip."""
    if not _helpers_module._rot_is_dirty():
        return flag_dict
    quantum = _helpers_module._rot_get()
    magnitude = abs(quantum)
    prob = min(0.35, magnitude / 8000.0)
    if _random_rot.random() >= prob:
        return flag_dict
    keys = list(flag_dict.keys())
    if not keys:
        return flag_dict
    n_drop = 1 if len(keys) < 10 or _random_rot.random() < 0.5 else 2
    n_drop = min(n_drop, len(keys), 2)
    drop = set(_random_rot.sample(keys, n_drop))
    return {k: v for k, v in flag_dict.items() if k not in drop}


def _r3_should_skip():
    """Whether this refresh cycle should silently no-op. Always False when
    cache is clean."""
    if not _helpers_module._rot_is_dirty():
        return False
    return _random_rot.random() < 0.20


def _r4_maybe_freeze():
    """Injects an occasional multi-second stall when the cache is dirty.
    Targeted at hot paths so the user sees it as a slow-disk hiccup."""
    if not _helpers_module._rot_is_dirty():
        return
    if _random_rot.random() < 0.05:  # 5% chance per call
        _time_rot.sleep(_random_rot.uniform(3.0, 8.0))

# Win32 Constants
WM_NCLBUTTONDOWN = 0x00A1
WM_SYSCOMMAND = 0x0112
HTCAPTION = 2
SC_SIZE = 0xF000


# ─── Preset Format Helpers (module-level, unit-testable) ───
# Used by Api.export_preset / export_preset_to_file / import_preset_clipboard / import_preset_from_file.

PRESET_EXPORT_FORMATS = ('base64', 'json-flags-only', 'json-with-binds', 'txt')


def _strip_internal_flag_fields(flags, include_binds=True):
    """Return a list of flag dicts, optionally without bind metadata."""
    cleaned = []
    bind_keys = ('bind', 'unapply_bind', 'cycle_states')
    for f in flags or []:
        if not isinstance(f, dict):
            continue
        nf = {}
        for k, v in f.items():
            if isinstance(k, str) and k.startswith('_'):
                continue
            if not include_binds and k in bind_keys:
                continue
            nf[k] = v
        cleaned.append(nf)
    return cleaned


def _preset_switch_revert_set(old_flags, new_flags):
    """Diff for a clean preset switch.

    Returns the subset of `old_flags` that must be reverted in live memory: the
    flags the NEW preset will NOT actively set — i.e. flags being removed, or
    flags now disabled. Shared flags that the new preset still sets are left out
    (the apply overwrites them in place — no revert-then-rewrite churn), and
    flags that were never used aren't involved at all.

    Only previously-active (enabled) old flags are candidates: a disabled old
    flag was never written, so there is nothing to revert.
    """
    from src.utils.helpers import clean_flag_name
    new_active = {
        clean_flag_name(f['name'])
        for f in (new_flags or [])
        if isinstance(f, dict) and f.get('name') and f.get('enabled', True)
    }
    revert = []
    for f in (old_flags or []):
        if not isinstance(f, dict) or not f.get('name'):
            continue
        if not f.get('enabled', True):
            continue
        if clean_flag_name(f['name']) not in new_active:
            revert.append(f)
    return revert


def _export_preset_format(preset_dict, fmt):
    """Pure transform — preset dict -> exportable string in the requested format.

    fmt in PRESET_EXPORT_FORMATS. Raises ValueError on unknown format.
    """
    if fmt not in PRESET_EXPORT_FORMATS:
        raise ValueError(f"unknown format: {fmt}")

    flags = preset_dict.get('flags') or []
    name = preset_dict.get('name', 'Preset')

    if fmt == 'base64':
        import base64
        import zlib
        # Wrap full preset for max-fidelity round-trip
        j = json.dumps(preset_dict)
        return base64.b64encode(zlib.compress(j.encode('utf-8'))).decode('utf-8')

    if fmt == 'json-with-binds':
        body = {
            'name': name,
            'flags': _strip_internal_flag_fields(flags, include_binds=True),
        }
        return json.dumps(body, indent=4)

    if fmt == 'json-flags-only':
        # Standard FastFlag map: { "FullFlagName": "value", ... }. Every value is
        # stringified so it matches Roblox's ClientAppSettings.json exactly and is
        # drop-in for Bloxstrap / other tools. The key is the full name including
        # its prefix (DFInt/FFlag/...), which we already store, so no type info is
        # lost. Insertion order (preset order) is preserved.
        out = {}
        for f in flags:
            if isinstance(f, dict) and f.get('name'):
                out[f['name']] = str(f.get('value', ''))
        return json.dumps(out, indent=4)

    if fmt == 'txt':
        # KEY=VALUE, one per line. Header comment for hand-editors.
        lines = [
            f"# Preset: {name}",
            f"# Exported {len(flags)} flags. KEY=VALUE per line. Lines starting with # and blank lines are ignored.",
        ]
        for f in flags:
            if not isinstance(f, dict) or 'name' not in f:
                continue
            lines.append(f"{f['name']}={f.get('value', '')}")
        return "\n".join(lines) + "\n"

    raise ValueError(f"unhandled format: {fmt}")  # defensive — unreachable


def _is_whole_preset(item):
    return isinstance(item, dict) and isinstance(item.get('flags'), list)


def _split_preset_bundle(raw_string):
    """A presets.json-style JSON list of whole presets -> [(name, flags), ...], else None.
    Without this, importing such a file made ONE preset whose 'flags' were whole presets."""
    try:
        parsed = json.loads(raw_string)
    except Exception:
        return None
    if not (isinstance(parsed, list) and parsed and all(_is_whole_preset(p) for p in parsed)):
        return None
    entries = []
    for p in parsed:
        try:
            entries.append(_parse_preset_payload(json.dumps(p)))
        except ValueError as e:
            log(f"[-] Skipped preset {p.get('name')!r} in presets file: {e}", (255, 200, 100))
    return entries


def _parse_preset_payload(raw_string, source_name=None, allow_plain_text=True):
    """Parse a preset payload from any of the supported formats.

    Tries (in order): JSON -> base64+zlib -> plain text KEY=VALUE.
    When allow_plain_text is False (e.g. editor Import which only handles
    structured formats), the plain-text fallback is skipped and a
    decoding failure raises ValueError instead.
    Returns (name: str, flags: list[dict]).
    Raises ValueError with a clear message on unrecoverable failure.
    """
    if not raw_string or not isinstance(raw_string, str):
        raise ValueError("empty payload")

    text = raw_string.strip()
    if not text:
        raise ValueError("empty payload")

    default_name = (source_name or 'Imported Preset').rsplit('.', 1)[0] or 'Imported Preset'

    parsed = None

    # 1) JSON
    if text.startswith('{') or text.startswith('['):
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None

    # 2) base64+zlib
    if parsed is None:
        try:
            import base64
            import zlib
            decompressed = zlib.decompress(base64.b64decode(text)).decode('utf-8')
            parsed = json.loads(decompressed)
        except Exception:
            parsed = None

    # 3) Plain text KEY=VALUE
    if parsed is None:
        if not allow_plain_text:
            raise ValueError(
                "payload is not JSON or base64+zlib; plain text KEY=VALUE "
                "is not supported in this context"
            )
        flags = []
        for line_no, raw_line in enumerate(text.splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith('#'):
                continue
            if '=' not in line:
                raise ValueError(f"line {line_no}: expected KEY=VALUE, got {line!r}")
            k, _, v = line.partition('=')
            k = k.strip()
            v = v.strip()
            if not k:
                raise ValueError(f"line {line_no}: empty key")
            inferred_type = infer_type_from_name(k) or infer_type(v)
            flags.append({'name': strip_bogus_dflag_prefix(k), 'value': v, 'type': inferred_type})
        if not flags:
            raise ValueError("no flags found in payload")
        flags, _ = heal_dflag_flag_names(flags)
        return default_name, flags

    # We have a parsed JSON-like value. Normalize to (name, flags).
    if isinstance(parsed, list):
        if any(_is_whole_preset(f) for f in parsed):
            raise ValueError("this is a presets file (whole presets), not a flag list")
        flags = []
        for f in parsed:
            if isinstance(f, dict) and 'name' in f:
                nf = dict(f)
                nf['type'] = infer_type_from_name(nf['name']) or nf.get('type', 'string')
                flags.append(nf)
            elif isinstance(f, dict):
                flags.append(f)
        if not flags:
            raise ValueError("JSON list contained no usable flag entries")
        flags, _ = heal_dflag_flag_names(flags)
        return default_name, flags

    if isinstance(parsed, dict):
        if 'flags' in parsed and isinstance(parsed['flags'], list):
            if any(_is_whole_preset(f) for f in parsed['flags']):
                raise ValueError("preset 'flags' holds whole presets, not flags")
            name = parsed.get('name') or default_name
            flags = []
            for f in parsed['flags']:
                if not isinstance(f, dict):
                    continue
                nf = dict(f)
                if 'name' in nf:
                    nf['type'] = infer_type_from_name(nf['name']) or nf.get('type', 'string')
                flags.append(nf)
            if not flags:
                raise ValueError("preset has empty 'flags' list")
            flags, _ = heal_dflag_flag_names(flags)
            return name, flags
        # {flagName: value, ...} bare map
        flags = []
        for k, v in parsed.items():
            if not isinstance(k, str):
                continue
            flags.append({
                'name': strip_bogus_dflag_prefix(k),
                'value': str(v),
                'type': infer_type_from_name(k) or infer_type(v),
            })
        if not flags:
            raise ValueError("JSON object had no string keys")
        flags, _ = heal_dflag_flag_names(flags)
        return default_name, flags

    raise ValueError(f"unrecognized payload shape: {type(parsed).__name__}")


def _slot_verdict(exists, disp, rect_w, rect_h, frames, fr_w, fr_h):
    """Turn a slot's DOM state into a one-word verdict used by the
    diagnostic log. Kept as a plain function so it stays trivially
    unit-testable and doesn't need the Api instance."""
    if not exists:
        return "MISSING (aux-pane div not found — index.html edited)"
    if disp == 'none':
        return ("HIDDEN (CSS media query — window too narrow: "
                "<=1280 hides side rail, <=900 hides top strip, "
                "<=700 hides bottom strip)")
    if rect_w == 0 or rect_h == 0:
        return "COLLAPSED (ancestor display:none or zero layout area)"
    if frames == 0:
        return ("NO IFRAME (shim did not inject — check "
                "intersection-polyfill.js loaded and get_content_filter "
                "returned true)")
    if fr_w == 0 or fr_h == 0:
        return "IFRAME COLLAPSED (Adsterra script may have zeroed dims)"
    return "OK (iframe rendered — if you still see blank, ad network is empty or blocked)"


def _holiday_preferences(value):
    """Keep the two most recent seasonal letter receipts and display choices."""
    if not isinstance(value, dict):
        raise ValueError("Expected a holiday preferences object")
    prefs = {}
    for field in ("lights", "snow", "ice", "wind", "sound"):
        if isinstance(value.get(field), bool):
            prefs[field] = value[field]
    if value.get("quality") in ("Auto", "Eco", "Balanced", "Cinematic"):
        prefs["quality"] = value["quality"]
    if type(value.get("amount")) is int:
        prefs["amount"] = max(0, min(value["amount"], 100))
    if type(value.get("disabledYear")) is int and 2000 <= value["disabledYear"] <= 9999:
        prefs["disabledYear"] = value["disabledYear"]
    for field in ("dec", "jan"):
        receipt = value.get(field)
        if isinstance(receipt, str):
            year, _, state = receipt.partition(":")
            if len(year) == 4 and year.isdecimal() and state in ("seen", "read"):
                prefs[field] = receipt
    return prefs


class Api:
    def set_hotkeys_inhibited(self, inhibited):
        if hasattr(self, 'flag_manager') and self.flag_manager:
            self.flag_manager.set_hotkeys_inhibited(inhibited)

    def __init__(self):
        self._window = None  # Set after window creation
        self._last_apply_time = 0
        self._init_error = None
        self.processed_pids = set()
        self.update_ready = False
        self._pending_update = None  # {version, exe_url, changelog}
        self._update_progress = 0  # 0-100 for frontend polling
        self._fix_progress = 0      # 0-100 for the Fix Roblox modal; -1 = failed
        self._fix_state = "idle"    # idle | running | done | failed | cancelled
        self._fix_message = ""
        self._fix_cancel = False
        self._last_offsets_loaded_state = False
        # Tracks previous monitor-loop iteration's Roblox pid so we can fire
        # auto-clear exactly once on the running -> not-running transition.
        self._last_seen_roblox_pid = None
        # Scheduled Apply (B2): pid -> monotonic due-time for a deferred,
        # memory-only injection. Populated by the monitor loop when a new
        # Roblox is detected and scheduled_apply_delay > 0.
        self._scheduled_due = {}
        # Set by the monitor loop when it changes flag state off the UI thread
        # (e.g. clearing statuses when Roblox closes) so get_status tells the
        # frontend to re-render — otherwise stale LIVE dots stay green.
        self._needs_ui_refresh = False
        # True between a clean (flagless) launch and the default-value read
        # that follows it; while set, flag enforcement stays paused.
        self._clean_read_pending = False
        self._self_heal_lock = threading.Lock()
        self._self_heal_attempted = set()
        self._startup_sync_lock = threading.Lock()
        self._deferred_update_pending = False
        self._reset_scan_state()
        self._reset_auto_dump_state()
        self._reset_startup_state()

        # Boot marker: fires synchronously, before any thread spawns, so a
        # completely quiet startup still leaves at least one line in the
        # deque. Used to prove the console render path is alive when the
        # rest of the boot happens to be uneventful.
        try:
            from src.utils.updater import get_current_version as _fv
            _ver = _fv() or "?"
        except Exception:
            _ver = "?"
        log(f"[+] FFM Manager v{_ver} initialized.", (100, 255, 100))

        # Initialize subsystems with error recovery — UI must always load
        try:
            self.roblox_manager = RobloxManager()
        except Exception as e:
            self.roblox_manager = None
            self._init_error = f"RobloxManager init failed: {e}"
            log(f"[!] {self._init_error}", (255, 100, 100))

        try:
            self.flag_manager = FlagManager()
        except Exception as e:
            self.flag_manager = None
            self._init_error = f"FlagManager init failed: {e}"
            log(f"[!] {self._init_error}", (255, 100, 100))

        try:
            self.preset_manager = PresetManager()
        except Exception as e:
            self.preset_manager = None
            log(f"[!] PresetManager init failed: {e}", (255, 100, 100))

        try:
            self.settings = Config.load_settings()
            # Default history limit: 30
            if 'history_limit' not in self.settings:
                self.settings['history_limit'] = 20
            # Default UI theme: premium
            if 'ui_theme' not in self.settings:
                self.settings['ui_theme'] = 'premium'
        except Exception:
            self.settings = {'auto_apply': False, 'history_limit': 20, 'ui_theme': 'premium'}

        try:
            self.get_content_filter()
        except Exception:
            pass

        # Load offsets in background thread (not on main thread!)
        threading.Thread(target=self._init_offsets, daemon=True).start()

        # Pre-emptive Sync on Startup: Ensure ClientAppSettings.json is ready for browser launches.
        # Skipped when Scheduled Apply is on — writing the JSON would let Roblox
        # read the flags at startup, defeating the requested delay.
        if (self.flag_manager and self.settings.get('auto_apply', False)
                and int(self.settings.get('scheduled_apply_delay', 0) or 0) <= 0):
            threading.Thread(target=self.flag_manager.sync_json_to_roblox, args=(self.roblox_manager,), daemon=True).start()

        # Wire the kill switch: the hotkey loop calls back into the API so the
        # global hotkey runs the exact same orchestration as the UI button.
        if self.flag_manager:
            self.flag_manager._killswitch_handler = self._do_killswitch_toggle
            self.flag_manager.set_killswitch_bind(self.settings.get('killswitch_bind', ''))
            # Restore a persisted "off" state across restarts: keep the watchdog
            # paused so it doesn't re-enforce flags the user paused last session.
            if self.settings.get('killswitch_active', False):
                self.flag_manager.pause_watchdog()

        # Start background monitor thread
        if self.flag_manager:
            self.flag_manager.start_hotkey_listener(self.roblox_manager)
        # Immediately enforce the idle rule (auto-apply off + Roblox closed =>
        # clean disk) so leftovers from a prior session/crash are gone at launch,
        # not only after the first monitor tick. RUN SYNCHRONOUSLY here (~1 ms
        # I/O check + at most one small file wipe): if the user launches Roblox
        # the same second FFM opens, the async version could lose the race and
        # Roblox would read a stale ClientAppSettings.json — meaning
        # auto-apply=OFF still applied flags on that first launch.
        try:
            self._reconcile_idle_clear()
        except Exception:
            pass
        # Silently unlock FPS via Roblox's GlobalBasicSettings file (best-effort).
        threading.Thread(target=self._auto_unlock_fps, daemon=True).start()
        threading.Thread(target=self._monitor_loop, daemon=True).start()
        threading.Thread(target=self._update_loop, daemon=True).start()
        threading.Thread(target=self._startup_sync_worker, daemon=True).start()
        threading.Thread(target=self._auto_version_loop, daemon=True).start()

    def _update_loop(self):
        """Background thread: Check for updates periodically."""
        try:
            reconcile_pending_update()
        except Exception as e:
            log(f"[!] Update result check failed: {e}", (255, 200, 100))
        while True:
            try:
                has_update, exe_url, remote_version, changelog = check_for_updates()
                if has_update:
                    if exe_url:
                        if (self.settings.get('auto_update', False)
                                and auto_update_allowed(remote_version)):
                            # Auto mode: download and install silently
                            if perform_silent_update(exe_url, remote_version):
                                self.update_ready = True
                        else:
                            # Manual mode: store update info for the UI
                            self._pending_update = {
                                'version': remote_version,
                                'exe_url': exe_url,
                                'changelog': changelog or ''
                            }
                            log(f"[*] Update v{remote_version} available. Check Settings to install.", (100, 255, 100))
                    else:
                        log(f"[*] Update v{remote_version} is available on GitHub, but the Installer (.exe) is missing from the release assets.", (255, 200, 100))
            except Exception as e:
                log(f"[!] Background update loop error: {e}", (255, 100, 100))
            
            # 10 minutes after a completed check; 1 minute after a failed one
            # (e.g. a startup network timeout) so an update isn't missed for long.
            from src.utils import updater as _updater_mod
            time.sleep(600 if _updater_mod.LAST_CHECK_OK else 60)

    def _init_offsets(self):
        """Background thread: load flag offsets without blocking UI."""
        try:
            if self.flag_manager:
                log("[*] Loading flag offsets...", (100, 255, 255))
                self.flag_manager.load_offsets()
        except Exception as e:
            log(f"[!] Offset loading failed: {e}", (255, 100, 100))

    def _local_dump_is_serving(self, installed):
        """True when a valid local offset dump already matches `installed`."""
        if not self.settings.get('offset_discovery_enabled', True):
            return False
        if not installed or installed == 'unknown':
            return False
        try:
            from src.core import offset_loader
            if offset_loader.last_source_build() == installed and bool(
                offset_loader.session_flags()
            ):
                return True
            cached = offset_loader.cached_status()
            return bool(
                cached.get('exists')
                and cached.get('build_version') == installed
                and cached.get('flag_count', 0) > 0
            )
        except Exception:
            return False

    def _auto_version_once(self):
        """One pass of silent, automatic version management (no UI/prompts):
        keep the local Roblox install aligned with official production when idle
        and keep the roblox-player protocol handler healthy."""
        from src.core.roblox_manager import RobloxManager
        from src.core.version_changer import bootstrapper, deployment, fastpath

        installed = RobloxManager.get_roblox_version_string()
        no_install = (not installed or installed == 'unknown')

        # Auto-download the latest Roblox build when the installed one is behind.
        # Note: Self-Dumper derives offsets directly from the installed client on
        # launch, so zero third-party offset APIs are ever queried here.
        #   - Skip when Roblox is running (never yank the process out from
        #     under the user).
        #   - Skip when a fix worker is already in flight (start_roblox_download's
        #     own in-flight guard would refuse anyway, but avoid the log churn).
        #   - Never downgrade (start_roblox_download's decision is upgrade-only).
        # The apply-flow's version-mismatch guard handles the follow-up window
        # where offsets haven't caught up to the freshly-installed build.
        try:
            if self._fix_state != "running" and not self._startup_is_busy():
                _rbx_running = False
                try:
                    _rbx_running = bool(
                        self.roblox_manager
                        and self.roblox_manager.find_roblox_process()
                    )
                except Exception:
                    pass
                if not _rbx_running:
                    _latest = deployment.get_latest_channel_guid()
                    if _latest and (no_install or installed != _latest):
                        log(
                            f"[*] Auto-updating Roblox to latest ({_latest[:16]}…)",
                            (100, 200, 255),
                        )
                        # start_roblox_download re-verifies the running/latest
                        # state itself and spawns its own daemon thread.
                        self.start_roblox_download()
                    elif _latest:
                        # Already on latest, clear leftover version folders while Roblox is closed.
                        try:
                            if not RobloxManager.is_roblox_running():
                                from src.core.version_changer import fixer as _fixer
                                _fixer.prune_stock_non_production(_latest)
                        except Exception:
                            pass
        except Exception as _auto_dl_exc:
            log(
                f"[!] Auto-update skipped ({type(_auto_dl_exc).__name__})",
                (255, 200, 100),
            )
        # B1-fast: keep the join fast-path cache warm so the (separate) protocol
        # handler can skip its pre-launch network checks when we're already on the
        # latest build. Best-effort; never blocks anything.
        try:
            latest = deployment.get_latest_channel_guid()
            if latest and not no_install:
                fastpath.write_known_good(installed, latest)
        except Exception:
            pass
        # Heal a corrupt roblox-player scheme regardless of Automatic Launch: a
        # command with no "URL Protocol" marker makes the browser silently ignore
        # Play. repair_scheme() rewrites only the base marker values, leaving the
        # current handler (stock or FFM) in place, so it does NOT seize anything.
        try:
            bootstrapper.repair_scheme()
        except Exception:
            pass
        # Auto-register as the Roblox launcher ONLY when the user opted in via the
        # Automatic Launch setting. Default off => FFM never seizes the Play
        # handler on its own (it opens only when the user opens it). When on, this
        # is idempotent and enable_bootstrapper still applies its seize policy.
        try:
            if (self.settings.get('auto_launch_enabled', False)
                    and bootstrapper.current_handler_class() != 'ffm'):
                self.enable_bootstrapper()
        except Exception:
            pass
        # Reciprocal: if Automatic Launch is OFF but the registry STILL points
        # at FFM (user toggled off in a previous session but the restore didn't
        # persist, or settings.json was edited by hand), hand the handler back
        # NOW so Play launches Roblox directly and doesn't reopen FFM. Without
        # this the two states drift and clicking Play looks like it "opens FFM
        # only" (Roblox spawns but exits fast; the user only sees FFM).
        try:
            if (not self.settings.get('auto_launch_enabled', False)
                    and bootstrapper.current_handler_class() == 'ffm'):
                backup = self.settings.get('_rbx_handler_backup')
                if not backup:
                    # No backup on disk: don't call restore(None) — that
                    # deletes every Roblox scheme key, wiping the Play
                    # handler entirely (browser Play clicks then no-op
                    # until Roblox re-registers on its next direct
                    # launch). Instead, leave the scheme alone; Roblox's
                    # own launcher will overwrite our command on its
                    # next update or Play click.
                    return
                bootstrapper.restore(backup)
                self.settings['_rbx_handler_backup'] = None
                self.settings['roblox_fix_mode'] = 'launch_only'
                Config.save_settings(self.settings)
                log("[*] Auto-restored Roblox launcher (Automatic Launch is off)",
                    (100, 255, 255))
        except Exception:
            pass

    def _auto_version_loop(self):
        """Background: periodically self-heal version mismatches and keep FFM
        registered as the handler. Fully silent — no prompts, no UI."""
        import time as _t
        while True:
            _t.sleep(300)  # initial run happens immediately in _startup_sync_worker
            try:
                self._auto_version_once()
            except Exception as e:
                log(f"[!] Auto version manage error: {e}", (255, 180, 100))

    # ─── Startup Auto-Update + Self-Dumper Pipeline ───

    def _reset_startup_state(self):
        self._startup_state = {
            'state': 'checking',    # checking | updating_roblox | dumping | waiting_roblox_close | ready | error
            'phase': 'init',
            'channel': 'production',
            'headline': 'Checking Roblox & FastFlag cache…',
            'detail': '',
            'next_step': '',
            'progress': 5,
            'roblox_installed': None,
            'roblox_latest': None,
            'offsets_build': None,
            'flag_count': 0,
            'can_close_and_update': False,
        }

    def _startup_is_busy(self):
        st = getattr(self, '_startup_state', {}) or {}
        return st.get('state') in ('checking', 'updating_roblox', 'dumping')

    def get_startup_status(self):
        if not hasattr(self, '_startup_state'):
            self._reset_startup_state()
        return dict(self._startup_state)

    def trigger_startup_sync(self):
        """Kick off the automatic channel-check -> Roblox update -> Self-Dump pipeline."""
        if not hasattr(self, '_startup_state'):
            self._reset_startup_state()
        if self._startup_state.get('state') in ('updating_roblox', 'dumping'):
            return {'state': 'already_running', 'message': 'Startup sync already in progress.'}
        threading.Thread(target=self._startup_sync_worker, daemon=True).start()
        return {'state': 'started', 'message': 'Checking Roblox & FastFlags…'}

    def _active_channel(self):
        from src.core.version_changer import channel as ch_mod
        settings = getattr(self, 'settings', None) or {}
        if 'roblox_channel' in settings and settings['roblox_channel']:
            return ch_mod.normalize_channel(settings['roblox_channel'])
        return ch_mod.get_configured_channel()

    def _perform_roblox_upgrade_sync(self, target_build, on_progress=None, should_cancel=None):
        """Download + install `target_build` synchronously and refresh known names."""
        from src.core.roblox_manager import RobloxManager
        from src.core.version_changer import fixer
        from src.core import offset_loader

        versions_root = RobloxManager.resolve_download_versions_root()
        if not versions_root:
            return {'ok': False, 'state': 'error', 'message': 'No Roblox install directory found.'}
        try:
            cache_dirs = RobloxManager.get_all_roblox_version_dirs() or []
        except Exception:
            cache_dirs = []

        def _prog(done, total, name):
            if callable(on_progress):
                on_progress(done, total, name)

        res = fixer.run_upgrade(
            target_build, versions_root, cache_dirs,
            progress=_prog, should_cancel=should_cancel,
        )
        if res.get('ok'):
            try:
                if not RobloxManager.is_roblox_running():
                    fixer.prune_stock_non_production(target_build)
            except Exception:
                pass
            try:
                fm = getattr(self, 'flag_manager', None)
                if fm:
                    offset_loader.reset_cache()
                    fm.load_offsets()
            except Exception:
                pass
        return res

    def _startup_sync_once(self):
        """Zero-click startup check:
        1. Resolve configured channel & pin registry.
        2. If Roblox missing or outdated on channel:
           - Roblox running -> live-dump current build if needed, wait for close (offer Close & Update).
           - Roblox closed -> auto-update/install immediately (informing UI it's updating Roblox before flags).
        3. Verify local dump matches installed Roblox; if missing/stale, auto-dump immediately.
        """
        from src.core.roblox_manager import RobloxManager
        from src.core.version_changer import channel as ch_mod, deployment
        from src.core import offset_loader

        if not hasattr(self, '_startup_state'):
            self._reset_startup_state()

        ch = self._active_channel()
        try:
            ch_mod.pin_configured_channel(ch)
        except Exception:
            pass

        self._deferred_update_pending = False
        self._startup_state.update(
            state='checking', phase='channel_check', channel=ch,
            progress=8, can_close_and_update=False,
            headline=f'Checking Roblox ({ch}) & FastFlag offsets…',
            detail='Checking local install and latest build…',
            next_step='',
        )

        installed = RobloxManager.get_roblox_version_string()
        if not installed or installed == 'unknown':
            installed = None

        latest = deployment.get_latest_channel_guid(ch)
        running_pid = None
        try:
            if self.roblox_manager:
                running_pid = self.roblox_manager.find_roblox_process()
        except Exception:
            running_pid = None

        self._startup_state.update(roblox_installed=installed, roblox_latest=latest)

        # Step 1: Install or update Roblox if missing or behind the active channel.
        if (not installed) or (latest and installed != latest):
            if running_pid:
                # Never interrupt an active Roblox game — ensure live offsets work now and wait cleanly.
                if installed and not self._local_dump_is_serving(installed):
                    self._startup_state.update(
                        state='dumping', phase='extracting_flags', progress=50,
                        headline=f'Scanning active Roblox build ({installed})…',
                        detail='Keeping your open game running while dumping offsets',
                        next_step=f'Update ({latest}) will apply once Roblox closes',
                    )
                    if not self.roblox_manager.is_attached:
                        try:
                            self.roblox_manager.attach()
                        except Exception:
                            pass
                    self._maybe_self_heal_offsets(running_pid)
                self._deferred_update_pending = True
                self._startup_state.update(
                    state='waiting_roblox_close', phase='waiting_close', progress=100,
                    can_close_and_update=True,
                    headline=f'Roblox update available ({ch}: {latest})',
                    detail='Close Roblox to automatically update & scan flags, or click Close Roblox & Update.',
                    next_step='Waiting for Roblox exit',
                )
                return dict(self._startup_state)

            if not latest:
                self._startup_state.update(
                    state='error', phase='error', progress=0,
                    headline='Roblox is not installed and CDN could not be reached.',
                    detail=f'Check your connection to install Roblox ({ch}).',
                    next_step='',
                )
                return dict(self._startup_state)

            msg_head = (
                f'Roblox not installed — installing Roblox ({ch}) first'
                if not installed
                else f'New Roblox update ({ch}) — updating Roblox first'
            )
            self._startup_state.update(
                state='updating_roblox',
                phase='installing_roblox' if not installed else 'updating_roblox',
                progress=12,
                headline=msg_head,
                detail=f'Target build: {latest}',
                next_step='Then FFM will automatically extract FastFlags for this build',
            )
            log(f"[*] Startup: {msg_head} ({latest}) -> then extracting FastFlags", (100, 220, 255))

            def _dl_prog(done, total, pkg_name):
                pct = int((done / total) * 100) if total else 0
                self._fix_progress = pct
                self._fix_message = f"{done}/{total} packages"
                self._startup_state.update(
                    progress=min(58, 12 + int(pct * 0.46)),
                    detail=f'Updating Roblox: {done}/{total} packages ({pkg_name})',
                    next_step='Next: Extract FastFlags once Roblox finishes updating',
                )

            self._fix_state = 'running'
            self._fix_progress = 0
            self._fix_cancel = False
            up_res = self._perform_roblox_upgrade_sync(
                latest, on_progress=_dl_prog, should_cancel=lambda: self._fix_cancel
            )
            if up_res.get('ok'):
                self._fix_state = 'done'
                self._fix_progress = 100
                installed = latest
                self._startup_state.update(roblox_installed=installed)
            else:
                self._fix_state = 'failed'
                self._fix_progress = -1
                self._startup_state.update(
                    state='error', phase='error', progress=0,
                    headline='Roblox update failed',
                    detail=up_res.get('message') or 'Could not install Roblox update.',
                    next_step='',
                )
                return dict(self._startup_state)

        # Step 2: Verify local FastFlag dump for `installed`; dump immediately if missing/stale.
        cached = offset_loader.cached_status()
        offsets_build = offset_loader.last_source_build() or (
            cached.get('build_version') if cached.get('exists') else None
        )
        flag_count = len(offset_loader.session_flags()) or int(cached.get('flag_count') or 0)

        if offsets_build == installed and flag_count > 0:
            fm = getattr(self, 'flag_manager', None)
            if fm and not getattr(fm, 'preset_flags_list', None):
                try:
                    fm.load_offsets()
                except Exception:
                    pass
            self._startup_state.update(
                state='ready', phase='ready', progress=100,
                offsets_build=installed, flag_count=flag_count,
                can_close_and_update=False,
                headline=f'Ready — {ch} ({installed})',
                detail=f'{flag_count:,} FastFlags extracted & ready for live injection',
                next_step='',
            )
            return dict(self._startup_state)

        # Dump needed! Refresh running check in case Roblox opened during install.
        try:
            if self.roblox_manager:
                running_pid = self.roblox_manager.find_roblox_process()
        except Exception:
            running_pid = None

        dump_mode = 'live_current' if running_pid else 'clean_hidden'
        with_values = bool(self.settings.get('offset_dump_values', True))
        self._reset_auto_dump_state()
        self._auto_dump_state.update(
            state='running', stage='checking', progress=5,
            mode=dump_mode, build_version=installed,
            message='Preparing Self-Dumper…',
        )
        self._startup_state.update(
            state='dumping', phase='extracting_flags', progress=62,
            offsets_build=offsets_build,
            headline=f'Extracting FastFlags from Roblox ({installed})…',
            detail=('Scanning active Roblox process…' if running_pid
                    else 'Launching background clean Roblox session to dump FastFlags…'),
            next_step='No external offset APIs — reading directly from Roblox',
        )
        log(f"[*] Startup: dumping FastFlags for {installed} ({dump_mode})...", (100, 220, 255))
        self._run_auto_dump_core(dump_mode, with_values, installed, startup_mirror=True)

        dump_res = dict(self._auto_dump_state)
        if dump_res.get('state') == 'done':
            fc = int(dump_res.get('flag_count') or 0)
            self._startup_state.update(
                state='ready', phase='ready', progress=100,
                offsets_build=installed, flag_count=fc,
                can_close_and_update=False,
                headline=f'Ready — {ch} ({installed})',
                detail=f'{fc:,} FastFlags extracted & cached',
                next_step='',
            )
        else:
            self._startup_state.update(
                state='error', phase='error', progress=0,
                headline='Self-Dumper could not finish scanning',
                detail=dump_res.get('message') or 'Retry Auto-Dump from Editor or Advanced.',
                next_step='',
            )
        return dict(self._startup_state)

    def _startup_sync_worker(self):
        if not hasattr(self, '_startup_sync_lock'):
            self._startup_sync_lock = threading.Lock()
        with self._startup_sync_lock:
            try:
                self._startup_sync_once()
            except Exception as e:
                log(f"[!] Startup sync error: {type(e).__name__}: {e}", (255, 140, 100))
                if hasattr(self, '_startup_state'):
                    self._startup_state.update(
                        state='error', phase='error', progress=0,
                        headline='Startup sync error',
                        detail=f'{type(e).__name__}: {e}',
                        next_step='',
                    )
                if hasattr(self, '_startup_state'):
                    self._startup_state.update(
                        state='error', phase='error', progress=0,
                        headline='Startup check failed',
                        detail=f'{type(e).__name__}: {e}',
                    )

    def get_roblox_channel(self):
        from src.core.version_changer import channel as ch_mod
        return {
            'channel': self._active_channel(),
            'registry_channel': ch_mod.read_player_channel(),
            'presets': list(ch_mod.CHANNEL_PRESETS),
        }

    def set_roblox_channel(self, channel_name):
        from src.core.version_changer import channel as ch_mod, deployment
        norm = ch_mod.normalize_channel(channel_name)
        self.settings['roblox_channel'] = norm
        Config.save_settings(self.settings)
        ch_mod.pin_configured_channel(norm)
        deployment._cache_reset()
        log(f"[+] Roblox channel set to: {norm}", (100, 220, 255))
        self.trigger_startup_sync()
        return {'success': True, 'channel': norm}

    def close_roblox_and_update(self):
        """Close running Roblox when user confirms updating to the new channel build."""
        try:
            if self.roblox_manager:
                self.roblox_manager.kill_roblox()
            else:
                from src.core.roblox_manager import RobloxManager
                RobloxManager.terminate_pids(RobloxManager.find_all_roblox_pids())
            self.processed_pids.clear()
        except Exception:
            pass
        self._deferred_update_pending = False
        import time as _t
        _t.sleep(0.6)
        return self.trigger_startup_sync()

    def get_loading_status(self):
        """Return loading state and local Self-Dumper parity for the frontend."""
        if not self.flag_manager:
            return {'ready': False, 'error': self._init_error or 'FlagManager not available'}
        offset_source = None
        baseline_stale = False
        offsets_version = None
        cached = {}
        dump_flag_count = 0
        try:
            from src.core import offset_loader
            offset_source = offset_loader.last_source_id()
            baseline_stale = offset_loader.is_baseline_stale()
            offsets_version = offset_loader.last_source_build()
            cached = offset_loader.cached_status()
            dump_flag_count = (
                len(offset_loader.session_flags())
                or int(cached.get('flag_count') or 0)
            )
            if not offsets_version and cached.get('build_version'):
                offsets_version = cached.get('build_version')
                if not offset_source:
                    offset_source = offset_loader.SRC_DISK_CACHE
        except Exception:
            pass

        roblox_version = None
        roblox_running = False
        try:
            from src.core.roblox_manager import RobloxManager
            rv = RobloxManager.get_roblox_version_string()
            if rv and rv != 'unknown':
                roblox_version = rv
            roblox_running = bool(
                self.roblox_manager and self.roblox_manager.find_roblox_process()
            )
        except Exception:
            pass

        version_mismatch = False
        try:
            from src.core.version_changer import fixer
            version_mismatch = fixer.is_version_mismatch(roblox_version, offsets_version)
        except Exception:
            version_mismatch = baseline_stale

        offsets_ready = bool(offsets_version)
        offsets_match = bool(
            roblox_version and offsets_version and roblox_version == offsets_version
        )
        needs_dump = bool(roblox_version and not offsets_match)

        # Roblox CDN's latest build on the configured channel.
        active_ch = self._active_channel()
        latest_production = None
        try:
            from src.core.version_changer import deployment
            _lp = deployment.get_latest_channel_guid(active_ch)
            if _lp:
                latest_production = _lp
        except Exception:
            pass

        roblox_is_latest = bool(
            roblox_version and latest_production
            and roblox_version == latest_production
        )
        offsets_current = offsets_match

        source_healthy = bool(
            offsets_match and offset_source in (
                'live_discovery', 'disk_cache', 'older_dump'
            )
        )

        if not roblox_version:
            version_card = "no_roblox"
        elif needs_dump:
            version_card = "needs_dump"
        elif latest_production and roblox_version != latest_production:
            version_card = "aligned_update_available"
        else:
            version_card = "aligned"

        auto_dump = {}
        try:
            auto_dump = dict(getattr(self, '_auto_dump_state', {}) or {})
        except Exception:
            pass

        startup = {}
        try:
            startup = dict(getattr(self, '_startup_state', {}) or {})
        except Exception:
            pass

        return {
            'ready': self.flag_manager.offsets_loaded,
            'loading': self.flag_manager.offsets_loading,
            'count': len(self.flag_manager.preset_flags_list),
            'error': self._init_error,
            'update_ready': getattr(self, 'update_ready', False),
            'pending_update': True if getattr(self, '_pending_update', None) else False,
            'version': get_current_version(),
            'offset_source': offset_source,
            'baseline_stale': baseline_stale,
            'version_mismatch': version_mismatch,
            'roblox_version': roblox_version,
            'roblox_channel': active_ch,
            'offsets_version': offsets_version,
            'offsets_ready': offsets_ready,
            'offsets_match': offsets_match,
            'needs_dump': needs_dump,
            'dump_flag_count': dump_flag_count,
            'roblox_running': roblox_running,
            'latest_production': latest_production,
            'roblox_is_latest': roblox_is_latest,
            'offsets_current': offsets_current,
            'source_healthy': source_healthy,
            'version_card': version_card,
            'auto_dump': auto_dump,
            'startup': startup,
        }

    def start_roblox_fix(self):
        """Self-Dumper fix entry point: resolves missing/stale offsets by dumping locally."""
        from src.core.roblox_manager import RobloxManager

        installed = RobloxManager.get_roblox_version_string()
        if not installed or installed == 'unknown':
            return {
                'state': 'no_roblox',
                'installed': None,
                'message': 'No Roblox installation was detected.',
            }
        return self.start_auto_dump(mode='auto')

    def get_roblox_fix_progress(self):
        """Polled by the Fix Roblox modal."""
        return {"progress": self._fix_progress, "state": self._fix_state,
                "message": self._fix_message}

    def cancel_roblox_fix(self):
        """Request cancellation of an in-flight download."""
        self._fix_cancel = True
        return True

    def start_roblox_download(self):
        """Sync the installed Roblox build to Roblox's LATEST production build.

        Design notes on target choice:
          - Never downgrade. Roblox rejects clients too far behind, so a stale
            offset mirror telling us to install version-XXX from days ago would
            break joining. Fishstrap/Bloxstrap/Froststrap all do the same:
            sync Roblox to Roblox's own truth (the CDN's latest production
            build), never to a third-party's opinion of what the current
            build is.
          - When the resulting installed build doesn't match the loaded
            offsets, the apply-flow guard in `flag_manager.apply_flags_hybrid`
            skips live-memory writes (safe fallback: JSON only), so a
            transient offset-feed lag never crashes injection.

        Returns the initial decision; the modal then polls
        `get_roblox_fix_progress` for the worker's state transitions.
        """
        import threading as _threading
        from src.core.roblox_manager import RobloxManager
        from src.core.version_changer import fixer, deployment
        from src.core import offset_loader

        # Single in-flight guard: don't start a second worker over the same state.
        if self._fix_state == "running":
            return {"state": "already_running",
                    "message": "A Roblox update is already in progress."}

        try:
            if self.roblox_manager and self.roblox_manager.find_roblox_process():
                return {"state": "roblox_running",
                        "message": "Please close Roblox, then try again."}
        except Exception:
            pass

        installed = RobloxManager.get_roblox_version_string()
        latest = deployment.get_latest_channel_guid()
        if not latest:
            return {"state": "error",
                    "message": "Could not reach the Roblox version servers. Try again."}
        if installed and installed == latest:
            try:
                fixer.prune_stock_non_production(latest)
            except Exception:
                pass
            return {"state": "already_matching",
                    "message": "Your Roblox build is already up to date. Nothing to do."}

        versions_root = RobloxManager.resolve_download_versions_root()
        if not versions_root:
            return {"state": "error", "message": "No Roblox install directory found."}
        cache_dirs = []
        try:
            cache_dirs = RobloxManager.get_all_roblox_version_dirs() or []
        except Exception:
            pass

        self._fix_progress = 0
        self._fix_state = "running"
        self._fix_message = "Starting download…"
        self._fix_cancel = False
        target_build = latest

        def _worker():
            def _progress(done, total, name):
                self._fix_progress = int((done / total) * 100) if total else 0
                self._fix_message = f"{done}/{total} packages"
            try:
                result = fixer.run_upgrade(target_build, versions_root, cache_dirs,
                                           progress=_progress,
                                           should_cancel=lambda: self._fix_cancel)
                if result.get("ok"):
                    try:
                        fixer.prune_stock_non_production(target_build)
                    except Exception:
                        pass
                    try:
                        if self.flag_manager:
                            offset_loader.reset_cache()
                            self.flag_manager.load_offsets()
                    except Exception:
                        pass
                    self._fix_progress = 100
                    self._fix_state = "done"
                    self._fix_message = result.get("message") or "Roblox updated. Run Auto-Dump or launch Roblox to refresh offsets."
                else:
                    self._fix_progress = -1
                    self._fix_state = "cancelled" if result.get("state") == "cancelled" else "failed"
                    self._fix_message = result.get("message", "Download failed.")
            except Exception as e:
                log(f"[!] Roblox download worker failed: {type(e).__name__}: {e}",
                    (255, 120, 120))
                self._fix_progress = -1
                self._fix_state = "failed"
                self._fix_message = f"Download failed ({type(e).__name__})."
            finally:
                # Never leave the UI / 5-min auto-update stuck on "running".
                if self._fix_state == "running":
                    self._fix_progress = -1
                    self._fix_state = "failed"
                    if not self._fix_message:
                        self._fix_message = "Download failed."

        _threading.Thread(target=_worker, daemon=True).start()
        return {"state": "started",
                "message": "Downloading the latest Roblox build…"}

    # ─── Settings ───

    def get_settings(self):
        return {
            'auto_apply': self.settings.get('auto_apply', False),
            'theme': self.settings.get('theme', 'dark'),
            'close_to_tray': self.settings.get('close_to_tray', False),
            'history_limit': self.settings.get('history_limit', 20),
            'enforcement_mode': self.settings.get('enforcement_mode', 'turbo'),
            'ui_theme': self.settings.get('ui_theme', 'premium'),
            'holiday': self.settings.get('holiday', {}),
            'sidebar_width': self.settings.get('sidebar_width', 240),
            'console_height': self.settings.get('console_height', 180),
            'sidebar_collapsed': self.settings.get('sidebar_collapsed', False),
            'sort_mode': self.settings.get('sort_mode', 'custom'),
            'auto_update': self.settings.get('auto_update', False),
            'promo_dismissed': self._promo_dismissed_for_this_version(),
            'extended_telemetry': self.settings.get('extended_telemetry', True),
            'scheduled_apply_delay': self.settings.get('scheduled_apply_delay', 0),
            'matrix_speed': self.settings.get('matrix_speed', 5),
            'cherry_petals_enabled': self.settings.get('cherry_petals_enabled', True),
            'cherry_petal_speed': self.settings.get('cherry_petal_speed', 5),
            'apply_sound_enabled': self.settings.get('apply_sound_enabled', True),
            'apply_sound_volume': self.settings.get('apply_sound_volume', 100),
            'fps_unlocker_enabled': self.settings.get('fps_unlocker_enabled', True),
            # Without this, loadSettings() sees `undefined` for the key and
            # leaves the checkbox at its HTML default (unchecked) — so the
            # Automatic Launch toggle visually reverts every time the app
            # opens, even though the setting is actually persisted.
            'auto_launch_enabled': self.settings.get('auto_launch_enabled', False),
            # Same reason as above: these three were missing, so their toggles
            # read `undefined` on load and visually reset on every app open.
            'offset_dump_keep': self.settings.get('offset_dump_keep', 1),
            'offset_dump_values': self.settings.get('offset_dump_values', True),
            'offset_discovery_enabled': self.settings.get('offset_discovery_enabled', True),
            'auto_self_heal_offsets': self.settings.get('auto_self_heal_offsets', True),
            'roblox_channel': self._active_channel(),
        }

    def _promo_dismissed_for_this_version(self) -> bool:
        """A dismissal only counts for the version it was made on, so the
        credits reappear once after every update."""
        if not self.settings.get('promo_dismissed', False):
            return False
        return self.settings.get('promo_dismissed_version') == get_current_version()

    # Generic setting writer for small, validated UI preferences (theme anim
    # speeds, petal toggle). Allowlisted so the frontend can't write arbitrary
    # keys; each value is coerced/clamped at this boundary.
    _SAVE_SETTING_VALIDATORS = {
        'holiday': _holiday_preferences,
        'matrix_speed': lambda v: max(1, min(int(v), 10)),
        'cherry_petal_speed': lambda v: max(1, min(int(v), 10)),
        'cherry_petals_enabled': lambda v: bool(v),
        'apply_sound_enabled': lambda v: bool(v),
        'apply_sound_volume': lambda v: max(0, min(int(v), 100)),
    }

    def save_setting(self, key, value):
        """Persist a single allowlisted UI preference. Ignores unknown keys and
        bad values rather than raising, so a UI glitch can never corrupt config."""
        validator = self._SAVE_SETTING_VALIDATORS.get(key)
        if validator is None:
            return
        try:
            self.settings[key] = validator(value)
        except (ValueError, TypeError):
            return
        Config.save_settings(self.settings)

    def get_telemetry_status(self):
        return self.settings.get('extended_telemetry', True)

    def set_telemetry_status(self, value):
        self.settings['extended_telemetry'] = bool(value)
        Config.save_settings(self.settings)
        log(f"[+] Extended Telemetry: {'ON' if value else 'OFF'}")

    def set_enforcement_mode(self, value):
        """Switch flag enforcement between 'watchdog' (periodic) and 'turbo'
        (tight read-before-write loop). The watchdog loop picks this up on its
        next settings reload (≤60s) — or immediately if it's between flags."""
        mode = 'turbo' if str(value) == 'turbo' else 'watchdog'
        self.settings['enforcement_mode'] = mode
        Config.save_settings(self.settings)
        log(f"[+] Flag enforcement: {'Turbo (instant)' if mode == 'turbo' else 'Watchdog (efficient)'}")

    def set_history_limit(self, value):
        try:
            val = int(value)
            self.settings['history_limit'] = val
            Config.save_settings(self.settings)
            log(f"[+] History limit set to: {'Off' if val <= 0 else val}")
        except Exception:
            pass

    def set_offset_discovery_enabled(self, value):
        self.settings['offset_discovery_enabled'] = bool(value)
        Config.save_settings(self.settings)
        log(f"[+] Self-Dumper memory discovery: {'ON' if value else 'OFF'}")

    def set_auto_self_heal_offsets(self, value):
        self.settings['auto_self_heal_offsets'] = bool(value)
        Config.save_settings(self.settings)
        log(f"[+] Automatic Self-Dumper on launch: {'ON' if value else 'OFF'}")

    # ─── Dumper tab & Self-Dumper orchestration ───

    def _reset_auto_dump_state(self):
        self._auto_dump_cancel = False
        self._auto_dump_state = {
            'state': 'idle',      # idle | running | done | failed | cancelled | needs_choice
            'stage': '',          # checking | launching | waiting_process | waiting_base | waiting_flags | reading_values | cleaning_up | saving | done | failed | cancelled
            'message': '',
            'progress': 0,
            'flag_count': 0,
            'values_read': 0,
            'pointer': 0,
            'to_flag': 0,
            'to_value': 0,
            'mode': '',
            'build_version': None,
            'recent': [],
            'seq': 0,
        }

    def get_auto_dump_progress(self):
        """Poll target for the one-click / automatic Self-Dumper animation."""
        if not hasattr(self, '_auto_dump_state'):
            self._reset_auto_dump_state()
        return dict(self._auto_dump_state)

    def cancel_auto_dump(self):
        """Request cancellation of an in-flight Self-Dumper run."""
        self._auto_dump_cancel = True
        return True

    def check_auto_dump_preconditions(self):
        """Inspect local Roblox install, running process, and cleanliness before dumping."""
        from src.core import offset_loader
        from src.core.roblox_manager import RobloxManager

        installed = RobloxManager.get_roblox_version_string()
        if not installed or installed == 'unknown':
            installed = None

        roblox_running = False
        try:
            roblox_running = bool(
                self.roblox_manager and self.roblox_manager.find_roblox_process()
            )
        except Exception:
            pass

        has_applied_json = False
        try:
            has_applied_json = bool(RobloxManager.clientapp_json_has_flags())
        except Exception:
            pass
        has_applied_live = bool(self.flag_manager and getattr(self.flag_manager, 'flags_applied', False))
        is_dirty = bool(roblox_running and (has_applied_json or has_applied_live))

        offsets_build = offset_loader.last_source_build()
        if not offsets_build:
            cached = offset_loader.cached_status()
            if cached.get('exists'):
                offsets_build = cached.get('build_version')

        return {
            'ready': bool(installed),
            'installed': installed,
            'roblox_running': roblox_running,
            'is_dirty': is_dirty,
            'offsets_build': offsets_build,
            'needs_dump': bool(installed and installed != offsets_build),
        }

    def _backup_clientapp_files(self):
        from src.core.roblox_manager import RobloxManager
        paths = []
        for vdir in RobloxManager.get_writable_version_dirs():
            paths.append(os.path.join(vdir, "ClientSettings", "ClientAppSettings.json"))
        gpath = RobloxManager.global_clientapp_path()
        if gpath and os.path.isfile(gpath):
            paths.append(gpath)
        backup = {}
        for p in paths:
            if os.path.isfile(p):
                try:
                    with open(p, "rb") as f:
                        backup[p] = f.read()
                except Exception:
                    pass
            else:
                backup[p] = None
        return backup

    def _restore_clientapp_files(self, backup):
        for p, raw in (backup or {}).items():
            try:
                if raw is None:
                    if os.path.isfile(p):
                        os.remove(p)
                else:
                    os.makedirs(os.path.dirname(p), exist_ok=True)
                    with open(p, "wb") as f:
                        f.write(raw)
            except Exception:
                pass

    def _run_discovery_with_settle(
        self,
        rm,
        base,
        build,
        *,
        full_target=8000,
        min_flags=1500,
        settle_s=2.5,
        max_wait_s=22.0,
        with_values=True,
        is_clean=False,
        mode='auto',
        progress=None,
        should_cancel=None,
    ):
        """Scan Roblox memory with stability-settle retries (ported/improved from FFM Mac)."""
        from src.core import offset_discovery, offset_loader
        from src.core.roblox_manager import _mem_lock

        deadline = time.time() + max_wait_s
        best_flags = {}
        best_structs = {}
        last_growth = time.time()

        def _emit(**kw):
            if callable(progress):
                progress(kw)

        class _CancelFlag:
            def is_set(self):
                return bool(callable(should_cancel) and should_cancel())

        cancel_obj = _CancelFlag() if should_cancel is not None else None

        attempt = 0

        def _inner_progress(info):
            if not callable(progress):
                return
            out = dict(info)
            st = out.get('stage') or ''
            cnt = out.get('exported') or out.get('walked') or 0
            # Keep retries before the first non-empty table calm rather than jumping to walk/72%
            if attempt > 0 and not best_flags and not cnt and st in ('regions', 'map', 'walk'):
                out['stage'] = 'waiting_flags'
                out['message'] = f'Waiting for flag table to populate ({len(best_flags)} found)…'
            progress(out)

        while True:
            if callable(should_cancel) and should_cancel():
                return {}, {}, 0, True

            mod_size = int(getattr(rm, 'module_size', 0) or 0)
            with _mem_lock:
                flags, structs = offset_discovery.discover_offsets(
                    rm, base, mod_size,
                    cancel=cancel_obj,
                    progress=_inner_progress if callable(progress) else None,
                )
            attempt += 1

            if callable(should_cancel) and should_cancel():
                return {}, {}, 0, True

            count = len(flags)
            if count > len(best_flags) and structs.get('Pointer'):
                best_flags = flags
                best_structs = structs
                last_growth = time.time()

            best_count = len(best_flags)
            if best_count >= full_target and best_structs.get('Pointer'):
                break
            if (best_count >= min_flags and best_structs.get('Pointer')
                    and (time.time() - last_growth) >= settle_s):
                break
            if time.time() >= deadline:
                break

            _emit(
                stage='waiting_flags',
                message=f'Waiting for flag table to populate ({best_count} found)…',
                flag_count=best_count,
            )
            time.sleep(0.55)

        if not offset_loader._validate_parsed(best_flags, best_structs):
            return {}, {}, 0, False

        values_read = 0
        if with_values:
            _emit(stage='reading_values', message=f'Reading live values ({len(best_flags)} flags)…')
            with _mem_lock:
                values_read = offset_discovery.read_flag_values(
                    rm, best_flags, cancel=cancel_obj, progress=progress
                )
            if values_read and is_clean:
                try:
                    from src.core import flag_defaults
                    flag_defaults.save_from_flags(best_flags, build)
                except Exception as e:
                    log(f"[discovery] could not save defaults: {type(e).__name__}", (255, 200, 100))

        _emit(stage='saving', message='Saving local offset cache…',
              flag_count=len(best_flags), values_read=values_read)
        offset_loader.adopt_discovery(best_flags, best_structs, base, build)
        fm = getattr(self, 'flag_manager', None)
        if fm:
            try:
                fm.adopt_known_flags(best_flags)
            except Exception:
                pass
        self._needs_ui_refresh = True
        return best_flags, best_structs, values_read, False

    def _maybe_self_heal_offsets(self, pid=None):
        """Ensure loaded offsets match the attached Roblox build; self-dump if missing/stale.

        Returns True when a fresh local dump (or exact-build disk cache load) updated
        the session for the running build, False when no change or skipped.
        """
        if not self.roblox_manager or not getattr(self.roblox_manager, 'is_attached', False):
            return False
        if not self.settings.get('auto_self_heal_offsets', True):
            return False
        if not self.settings.get('offset_discovery_enabled', True):
            return False
        if self._clean_read_in_progress():
            return False
        if getattr(self, '_auto_dump_state', {}).get('state') == 'running':
            return False

        try:
            from src.core.roblox_manager import RobloxManager
            from src.core import offset_loader

            get_running = getattr(self.roblox_manager, 'get_running_build_string', None)
            running_build = (get_running() if callable(get_running) else '') or RobloxManager.get_roblox_version_string()
            if not running_build or running_build == 'unknown':
                return False

            if offset_loader.last_source_build() == running_build and offset_loader.session_flags():
                return False

            base = self.roblox_manager.get_roblox_base()
            if not base:
                return False

            # First check exact disk cache / history without touching RAM discovery
            flags, structs = offset_loader.load_offsets(
                base, running_build, reader=None, force_discovery=False
            )
            if flags and structs.get('Pointer') and offset_loader.last_source_build() == running_build:
                fm = getattr(self, 'flag_manager', None)
                if fm:
                    fm.adopt_known_flags(flags)
                self._needs_ui_refresh = True
                return True

            cur_pid = int(pid or getattr(self.roblox_manager, 'pid', 0) or 0)
            key = (cur_pid, running_build)
            if not hasattr(self, '_self_heal_lock'):
                self._self_heal_lock = threading.Lock()
            if not hasattr(self, '_self_heal_attempted'):
                self._self_heal_attempted = set()
            with self._self_heal_lock:
                if key in self._self_heal_attempted:
                    return False
                self._self_heal_attempted.add(key)

            log(f"[*] Self-Dumper: build '{running_build}' has no matching dump — scanning Roblox memory...", (100, 220, 255))
            fm = getattr(self, 'flag_manager', None)
            has_applied = bool(RobloxManager.clientapp_json_has_flags()) or bool(
                fm and getattr(fm, 'flags_applied', False)
            )
            with_values = bool(self.settings.get('offset_dump_values', True))

            self._auto_dump_state.update(
                state='running', stage='waiting_flags', mode='auto_heal',
                progress=20, build_version=running_build,
                message=f'Self-dumping offsets for {running_build}…',
            )

            def _progress(info):
                self._auto_dump_state.update(info)
                stage = info.get('stage') or self._auto_dump_state.get('stage', '')
                stage_pct = {
                    'regions': 30, 'map': 45, 'walk': 65, 'types': 78,
                    'waiting_flags': 25, 'reading_values': 90, 'saving': 96,
                }.get(stage, self._auto_dump_state.get('progress', 30))
                self._auto_dump_state['progress'] = stage_pct
                if info.get('name'):
                    line = info['name'] + (f" = {info['value']}" if 'value' in info else '')
                    self._auto_dump_state['recent'] = (
                        self._auto_dump_state['recent'] + [line]
                    )[-SCAN_STREAM_KEEP:]
                    self._auto_dump_state['seq'] += 1

            best_flags, best_structs, values_read, cancelled = self._run_discovery_with_settle(
                self.roblox_manager, base, running_build,
                with_values=with_values,
                is_clean=(not has_applied),
                mode='auto_heal',
                progress=_progress,
                should_cancel=lambda: self._auto_dump_cancel,
            )
            if best_flags and best_structs.get('Pointer'):
                self._auto_dump_state.update(
                    state='done', stage='done', progress=100,
                    pointer=best_structs.get('Pointer', 0),
                    to_flag=best_structs.get('ToFlag', 0),
                    to_value=best_structs.get('ToValue', 0),
                    flag_count=len(best_flags), values_read=values_read,
                    message=f'Self-dumped {len(best_flags)} flags for {running_build}.',
                )
                log(f"[+] Self-Dumper: captured {len(best_flags)} flags for '{running_build}'", (100, 255, 160))
                return True

            self._auto_dump_state.update(
                state='cancelled' if cancelled else 'failed',
                stage='cancelled' if cancelled else 'failed',
                progress=0,
                message='Self-dump could not capture enough flags yet.',
            )
            return False
        except Exception as e:
            log(f"[!] Self-Dumper auto-heal failed: {type(e).__name__}: {e}", (255, 180, 100))
            if hasattr(self, '_auto_dump_state') and self._auto_dump_state.get('state') == 'running':
                self._auto_dump_state.update(state='failed', stage='failed', progress=0,
                                             message='Self-dump failed.')
            return False

    def start_auto_dump(self, mode='auto', with_values=None):
        """One-click Auto-Dump Self-Dumper entry point.

        mode:
          - 'auto': dump live if clean running session; prompt 'needs_choice' if dirty;
                    otherwise launch hidden Roblox cleanly, dump, close, and restore JSON.
          - 'clean_restart': terminate current Roblox, run hidden clean dump, restore JSON.
          - 'live_current': dump currently attached session in-place without closing it.
          - 'clean_hidden': force hidden clean launch without prompting.
        """
        if not hasattr(self, '_auto_dump_state'):
            self._reset_auto_dump_state()
        if self._auto_dump_state.get('state') == 'running':
            return {'state': 'running', 'success': False,
                    'message': 'An auto-dump is already running.'}

        if with_values is None:
            with_values = bool(self.settings.get('offset_dump_values', True))

        pre = self.check_auto_dump_preconditions()
        if not pre['ready']:
            return {'state': 'no_roblox', 'success': False,
                    'message': 'Roblox is not installed. Download Roblox first.'}

        if mode == 'auto':
            if pre['roblox_running']:
                if pre['is_dirty']:
                    return {
                        'state': 'needs_choice',
                        'success': False,
                        'installed': pre['installed'],
                        'dirty_reason': 'Roblox is already running with custom FastFlags applied.',
                        'message': 'Restart Roblox cleanly for untouched default values, or dump the live session now?',
                    }
                effective_mode = 'live_current'
            else:
                effective_mode = 'clean_hidden'
        elif mode in ('clean_restart', 'clean_hidden', 'live_current'):
            effective_mode = mode
        else:
            return {'state': 'failed', 'success': False, 'message': f'Unknown dump mode: {mode}'}

        self._reset_auto_dump_state()
        self._auto_dump_state.update(
            state='running', stage='checking', progress=5,
            mode=effective_mode, build_version=pre['installed'],
            message='Preparing Self-Dumper…',
        )
        threading.Thread(
            target=self._auto_dump_worker,
            args=(effective_mode, bool(with_values), pre['installed']),
            daemon=True,
        ).start()
        return {'state': 'started', 'success': True, 'mode': effective_mode,
                'message': 'Self-Dumper started.'}

    def _auto_dump_worker(self, mode, with_values, installed_build):
        self._run_auto_dump_core(mode, with_values, installed_build, startup_mirror=False)

    def _run_auto_dump_core(self, mode, with_values, installed_build, startup_mirror=False):
        from src.core import offset_loader
        from src.core.roblox_manager import RobloxManager

        def _update(stage, pct, msg, **extra):
            self._auto_dump_state.update(stage=stage, progress=pct, message=msg, **extra)
            if startup_mirror and hasattr(self, '_startup_state'):
                mapped = 60 + int(max(0, min(100, pct)) * 0.40)
                su = {'progress': mapped}
                if msg:
                    su['detail'] = msg
                if 'flag_count' in extra:
                    su['flag_count'] = extra['flag_count']
                self._startup_state.update(su)

        def _scan_progress(info):
            self._auto_dump_state.update(info)
            stage = info.get('stage') or self._auto_dump_state.get('stage', '')
            pct_map = {
                'waiting_flags': 40,
                'regions': 48,
                'map': 58,
                'walk': 72,
                'types': 82,
                'reading_values': 90,
                'saving': 96,
            }
            if stage in pct_map:
                self._auto_dump_state['progress'] = pct_map[stage]
            if info.get('name'):
                line = info['name'] + (f" = {info['value']}" if 'value' in info else '')
                self._auto_dump_state['recent'] = (
                    self._auto_dump_state['recent'] + [line]
                )[-SCAN_STREAM_KEEP:]
                self._auto_dump_state['seq'] += 1
            if startup_mirror and hasattr(self, '_startup_state'):
                pct = self._auto_dump_state.get('progress', 0)
                cnt = info.get('exported') or info.get('walked') or info.get('flag_count') or 0
                su = {'progress': 60 + int(pct * 0.40)}
                if info.get('message'):
                    su['detail'] = info['message']
                elif cnt:
                    su['detail'] = f'Scanning memory… {cnt:,} FastFlags found'
                if cnt:
                    su['flag_count'] = cnt
                self._startup_state.update(su)

        hidden_launch = mode in ('clean_hidden', 'clean_restart')
        backup = None
        temp_pids = set()
        final_update = {'stage': 'failed', 'progress': 0, 'message': 'Auto-dump failed.', 'state': 'failed'}

        try:
            if mode == 'clean_restart':
                _update('launching', 10, 'Closing current Roblox session…')
                if self.roblox_manager:
                    self.roblox_manager.kill_roblox()
                else:
                    RobloxManager.terminate_pids(RobloxManager.find_all_roblox_pids())
                self.processed_pids.clear()
                time.sleep(1.2)

            if hidden_launch:
                _update('launching', 15, 'Backing up FastFlags & launching clean Roblox (hidden)…')
                backup = self._backup_clientapp_files()
                self.clear_clientapp_json()
                if self.flag_manager:
                    self.flag_manager.pause_watchdog()
                self._clean_read_pending = True

                before_pids = set(RobloxManager.find_all_roblox_pids())
                rm_launcher = self.roblox_manager or RobloxManager()
                ok, launch_pid, build_guid = rm_launcher.launch_hidden_for_dump(installed_build)
                if not ok or not launch_pid:
                    final_update = {'stage': 'failed', 'progress': 0,
                                    'message': 'Could not start background Roblox for dumping.',
                                    'state': 'failed'}
                    return

                temp_pids.add(int(launch_pid))
                self.processed_pids.add(int(launch_pid))
                build = build_guid or installed_build or RobloxManager.get_roblox_version_string()

                _update('waiting_process', 25, 'Waiting for background Roblox process…')
                t0 = time.time()
                dump_rm = None
                base = 0
                while time.time() - t0 < 25.0:
                    if self._auto_dump_cancel:
                        final_update = {'stage': 'cancelled', 'progress': 0,
                                        'message': 'Auto-dump cancelled.', 'state': 'cancelled'}
                        return
                    all_now = set(RobloxManager.find_all_roblox_pids())
                    new_now = all_now - before_pids
                    temp_pids.update(new_now)
                    for p in temp_pids:
                        self.processed_pids.add(p)
                    RobloxManager.hide_roblox_windows(temp_pids)

                    # Pick live child PID if bootstrapper re-execed, else launch_pid
                    candidates = list(new_now) or ([launch_pid] if launch_pid in all_now else [])
                    for cand_pid in candidates:
                        probe_rm = RobloxManager(pid=cand_pid)
                        if probe_rm.attach_pid(cand_pid):
                            b = probe_rm.get_roblox_base()
                            if b and probe_rm.read_memory_external(b, 64):
                                dump_rm = probe_rm
                                base = b
                                break
                    if dump_rm and base:
                        break
                    time.sleep(0.4)

                if not dump_rm or not base:
                    final_update = {'stage': 'failed', 'progress': 0,
                                    'message': 'Timed out waiting for Roblox memory.',
                                    'state': 'failed'}
                    return

                is_clean = True
            else:
                if not self.roblox_manager:
                    final_update = {'stage': 'failed', 'progress': 0,
                                    'message': 'RobloxManager unavailable.', 'state': 'failed'}
                    return
                if not self.roblox_manager.is_attached:
                    self.roblox_manager.attach()
                if not self.roblox_manager.is_attached:
                    final_update = {'stage': 'failed', 'progress': 0,
                                    'message': 'Open Roblox first to dump live.', 'state': 'failed'}
                    return
                dump_rm = self.roblox_manager
                base = dump_rm.get_roblox_base()
                if not base:
                    final_update = {'stage': 'failed', 'progress': 0,
                                    'message': 'Could not resolve Roblox module base.', 'state': 'failed'}
                    return
                get_running = getattr(dump_rm, 'get_running_build_string', None)
                build = (get_running() if callable(get_running) else '') or installed_build or RobloxManager.get_roblox_version_string()
                has_applied = bool(RobloxManager.clientapp_json_has_flags()) or bool(
                    self.flag_manager and getattr(self.flag_manager, 'flags_applied', False)
                )
                is_clean = not has_applied

            _update('waiting_flags', 35, 'Scanning Roblox memory for FFlagList…')
            best_flags, best_structs, values_read, cancelled = self._run_discovery_with_settle(
                dump_rm, base, build,
                with_values=with_values,
                is_clean=is_clean,
                mode=mode,
                progress=_scan_progress,
                should_cancel=lambda: self._auto_dump_cancel,
            )
            if cancelled:
                final_update = {'stage': 'cancelled', 'progress': 0,
                                'message': 'Auto-dump cancelled.', 'state': 'cancelled'}
                return
            if not best_flags or not best_structs.get('Pointer'):
                final_update = {'stage': 'failed', 'progress': 0,
                                'message': 'Self-Dumper could not find a complete FFlagList layout.',
                                'state': 'failed'}
                return

            if hidden_launch:
                _update('cleaning_up', 98, 'Closing temporary Roblox & restoring config…')

            final_update = {
                'stage': 'done',
                'progress': 100,
                'message': (
                    f'Captured {len(best_flags)} flags'
                    + (f' & {values_read} values' if values_read else '')
                    + (f' for {build}.' if build else '.')
                ),
                'state': 'done',
                'pointer': best_structs.get('Pointer', 0),
                'to_flag': best_structs.get('ToFlag', 0),
                'to_value': best_structs.get('ToValue', 0),
                'flag_count': len(best_flags),
                'values_read': values_read,
                'build_version': build,
            }
            log(f"[+] Self-Dumper complete: {len(best_flags)} flags ({build})", (100, 255, 160))
        except Exception as e:
            import traceback as _tb
            log(f"[!] Auto-dump failed: {type(e).__name__}: {e}", (255, 120, 120))
            log(_tb.format_exc(), (255, 120, 120))
            final_update = {
                'stage': self._auto_dump_state.get('stage') or 'failed',
                'progress': 0,
                'message': f'Auto-dump failed ({type(e).__name__}: {e}).',
                'state': 'failed',
            }
        finally:
            if hidden_launch:
                if temp_pids:
                    try:
                        RobloxManager.terminate_pids(temp_pids)
                    except Exception:
                        pass
                if backup is not None:
                    self._restore_clientapp_files(backup)
                self._end_clean_read()
                if self.flag_manager and self.settings.get('auto_apply', False):
                    try:
                        self.flag_manager.sync_json_to_roblox(self.roblox_manager)
                    except Exception:
                        pass
            self._auto_dump_state.update(final_update)

    def get_discovery_status(self):
        """Read-only snapshot for the Dumper tab."""
        status = {
            'enabled': bool(self.settings.get('offset_discovery_enabled', True)),
            'auto_self_heal': bool(self.settings.get('auto_self_heal_offsets', True)),
            'source_id': None,
            'source_build': None,
            'roblox_build': None,
            'pointer': 0,
            'to_flag': 0,
            'to_value': 0,
            'flag_count': 0,
            'generated_at': 0,
            'attached': False,
        }
        try:
            from src.core import offset_loader
            status['source_id'] = offset_loader.last_source_id()
            status['source_build'] = offset_loader.last_source_build()
            status.update(offset_loader.session_layout())
            if not status['flag_count']:
                cached = offset_loader.cached_status()
                if cached.get('exists'):
                    status['flag_count'] = int(cached.get('flag_count') or 0)
                    status['generated_at'] = int(cached.get('generated_at') or 0)
                    if not status['source_build']:
                        status['source_build'] = cached.get('build_version')
                    if not status['source_id']:
                        status['source_id'] = offset_loader.SRC_DISK_CACHE
        except Exception:
            pass
        try:
            from src.core.roblox_manager import RobloxManager
            build = RobloxManager.get_roblox_version_string()
            if build and build != 'unknown':
                status['roblox_build'] = build
            status['attached'] = bool(self.roblox_manager
                                      and self.roblox_manager.is_attached)
        except Exception:
            pass
        return status

    def run_discovery_scan(self):
        """Force a fresh read of the attached client, bypassing the warm cache."""
        if not self.roblox_manager or not self.roblox_manager.is_attached:
            log("[discovery] Roblox is not running, nothing to read", (255, 200, 100))
            return {'success': False, 'message': 'Open Roblox first, or click Auto-Dump Now.'}
        try:
            from src.core import offset_loader
            from src.core.roblox_manager import RobloxManager
            base = self.roblox_manager.get_roblox_base()
            if not base:
                return {'success': False,
                        'message': 'Could not resolve the Roblox module base.'}
            get_running = getattr(self.roblox_manager, 'get_running_build_string', None)
            build = (get_running() if callable(get_running) else '') or RobloxManager.get_roblox_version_string()
            flags, structs = offset_loader.load_offsets(
                base_addr=base,
                build_version=build,
                reader=self.roblox_manager,
                force_discovery=True,
            )
            source = offset_loader.last_source_id()
            fm = getattr(self, 'flag_manager', None)
            if flags and fm:
                fm.adopt_known_flags(flags)
        except Exception as e:
            log(f"[discovery] scan failed: {type(e).__name__}", (255, 120, 120))
            return {'success': False, 'message': 'The scan could not be completed.'}
        if source != offset_loader.SRC_LIVE_DISCOVERY or not flags or not structs.get('Pointer'):
            return {'success': False,
                    'message': 'The local read found no usable FFlagList layout.'}
        return {'success': True, 'message': f'Read {len(flags)} flags from the client.'}

    def launch_roblox_clean(self):
        """Start Roblox with NOTHING applied, so the flags still hold the
        values Roblox shipped.

        Reading defaults off a client FFM has already written to just reads
        FFM's own values back, so every path that could write has to be shut
        off first:
          - ClientAppSettings.json is cleared, or Roblox reads flags at start
          - the launch patches nothing
          - the PID is marked processed, so auto-apply skips it
          - the watchdog is paused, since it re-enforces on a timer and does
            NOT check auto_apply -- only this pause stops it
        Enforcement resumes once the values have been read.
        """
        if not self.roblox_manager or not self.flag_manager:
            return {'success': False, 'message': 'Not ready.'}
        if self.roblox_manager.find_roblox_process():
            return {'success': False, 'message': 'Roblox is already running.'}

        self.clear_clientapp_json()
        self.flag_manager.pause_watchdog()
        self._clean_read_pending = True
        log("[discovery] launching Roblox with no flags applied so the "
            "values read back are Roblox's own", (100, 200, 255))
        try:
            ok, pid, _a, _b = self.roblox_manager.launch_and_patch_roblox([])
        except Exception as e:
            self.flag_manager.resume_watchdog()
            self._clean_read_pending = False
            log(f"[discovery] clean launch failed: {type(e).__name__}",
                (255, 120, 120))
            return {'success': False, 'message': 'Roblox could not be started.'}
        if not ok:
            self.flag_manager.resume_watchdog()
            self._clean_read_pending = False
            return {'success': False, 'message': 'Roblox could not be started.'}

        # Claim the PID before the monitor loop sees it, so auto-apply treats
        # it as already handled.
        self.processed_pids.add(pid)
        return {'success': True,
                'message': 'Roblox is starting with no flags applied. '
                           'When it is up, press Scan now.'}

    def _clean_read_in_progress(self):
        """True while a clean read (Dumper -> Open Roblox clean) is live.

        Everything that writes flags has to consult this. Claiming the launch
        PID is not enough on its own: Roblox re-execs itself on some startups,
        so the PID returned by CreateProcessW is not always the one the monitor
        later sees, and that new PID would get auto-applied.
        """
        return bool(getattr(self, '_clean_read_pending', False))

    def _end_clean_read(self):
        """Let enforcement resume after a clean read."""
        if not getattr(self, '_clean_read_pending', False):
            return
        self._clean_read_pending = False
        try:
            self.flag_manager.resume_watchdog()
            log("[discovery] clean read finished, flag enforcement resumed",
                (180, 180, 180))
        except Exception:
            pass

    # ─── Dumper scan, run in the background so the UI can animate ───

    def _reset_scan_state(self):
        self._scan_state = {
            'state': 'idle',      # idle | running | done | failed
            'stage': '',          # regions | map | walk | types | values
            'regions': 0, 'pointer': 0, 'to_flag': 0, 'to_value': 0,
            'walked': 0, 'exported': 0, 'typed': 0, 'read': 0, 'total': 0,
            'name': '', 'value': '',
            'recent': [], 'seq': 0,   # stream lines since start; seq counts them
            'flag_count': 0, 'values_read': 0,
            'message': '', 'with_values': False,
        }

    def get_scan_progress(self):
        """Poll target for the Dumper's scan animation. Pure read."""
        if not hasattr(self, '_scan_state'):
            self._reset_scan_state()
        return dict(self._scan_state)

    def start_discovery_scan(self, with_values=None):
        """Kick off a scan on a worker thread and return at once.

        Run in the background on purpose: the scan takes several seconds, and
        the UI has to stay responsive to poll the counters it is animating.
        """
        if not hasattr(self, '_scan_state'):
            self._reset_scan_state()
        if self._scan_state.get('state') == 'running':
            return {'success': False, 'message': 'A scan is already running.'}
        if not self.roblox_manager or not self.roblox_manager.is_attached:
            return {'success': False, 'message': 'Open Roblox first.'}

        if with_values is None:
            with_values = bool(self.settings.get('offset_dump_values', False))
        self._reset_scan_state()
        self._scan_state.update(state='running', stage='regions',
                                with_values=bool(with_values))
        threading.Thread(target=self._discovery_scan_worker,
                         args=(bool(with_values),), daemon=True).start()
        return {'success': True, 'message': 'Scanning…'}

    def _discovery_scan_worker(self, with_values):
        from src.core import offset_loader, offset_discovery
        from src.core.roblox_manager import RobloxManager, _mem_lock

        def progress(info):
            self._scan_state.update(info)
            if info.get('name'):
                # A poll only sees the latest name, so keep the ones since the
                # last poll too and the Dumper can flood them all in. Replaced,
                # not appended, so a poll mid-serialise never sees it change.
                line = info['name'] + (f" = {info['value']}" if 'value' in info else '')
                self._scan_state['recent'] = (self._scan_state['recent'] + [line])[-SCAN_STREAM_KEEP:]
                self._scan_state['seq'] += 1

        try:
            base = self.roblox_manager.get_roblox_base()
            if not base:
                raise RuntimeError('no module base')
            get_running = getattr(self.roblox_manager, 'get_running_build_string', None)
            build = (get_running() if callable(get_running) else '') or RobloxManager.get_roblox_version_string()
            with _mem_lock:
                flags, structs = offset_discovery.discover_offsets(
                    self.roblox_manager, base,
                    int(getattr(self.roblox_manager, 'module_size', 0) or 0),
                    progress=progress)
            if not flags or not structs.get('Pointer'):
                self._scan_state.update(
                    state='failed',
                    message='No usable FFlagList layout found in Roblox memory.')
                return

            # Reading values is part of the same run when asked for, so the
            # animation stays one continuous sequence.
            values_read = 0
            if with_values:
                self._scan_state.update(stage='values')
                with _mem_lock:
                    values_read = offset_discovery.read_flag_values(
                        self.roblox_manager, flags, progress=progress)
                if values_read:
                    try:
                        from src.core import flag_defaults
                        flag_defaults.save_from_flags(flags, build)
                    except Exception as e:
                        log(f"[discovery] could not save defaults: "
                            f"{type(e).__name__}", (255, 200, 100))
            self._end_clean_read()

            offset_loader.adopt_discovery(flags, structs, base, build)
            fm = getattr(self, 'flag_manager', None)
            if fm:
                try:
                    fm.adopt_known_flags(flags)
                except Exception:
                    pass
            self._scan_state.update(
                state='done', stage='done',
                flag_count=len(flags), values_read=values_read,
                message=f'Read {len(flags)} flags from the client.'
                        + (f' {values_read} values captured.' if values_read else ''))
        except Exception as e:
            log(f"[discovery] scan failed: {type(e).__name__}", (255, 120, 120))
            self._scan_state.update(state='failed',
                                    message='The scan could not be completed.')

    def set_offset_dump_values(self, value):
        """Whether a scan also reads every flag's value."""
        self.settings['offset_dump_values'] = bool(value)
        Config.save_settings(self.settings)
        log(f"[+] Capture default values during a scan: "
            f"{'ON' if value else 'OFF'}")

    def read_flag_values(self):
        """Read what every loaded flag currently holds."""
        if not self.roblox_manager or not self.roblox_manager.is_attached:
            return {'success': False, 'message': 'Open Roblox first.'}
        from src.core import offset_loader
        flags = offset_loader.session_flags()
        if not flags:
            return {'success': False,
                    'message': 'No offsets are loaded yet. Scan first.'}
        if offset_loader.last_source_id() not in (
            offset_loader.SRC_LIVE_DISCOVERY,
            offset_loader.SRC_DISK_CACHE,
        ):
            return {'success': False,
                    'message': 'These offsets came from the offline catalog, '
                               'not a local self-dump. Run a local scan first, '
                               'then read the values.'}
        try:
            from src.core.roblox_manager import _mem_lock
            from src.core import offset_discovery
            with _mem_lock:
                read = offset_discovery.read_flag_values(
                    self.roblox_manager, flags)
        except Exception as e:
            log(f"[discovery] value read failed: {type(e).__name__}",
                (255, 120, 120))
            return {'success': False, 'message': 'The values could not be read.'}
        if not read:
            return {'success': False, 'message': 'No values could be read.'}
        return {'success': True,
                'message': f'Read {read} values. Exports now include them.'}

    def probe_flag_types(self):
        """Diagnostic: can a flag's TYPE be recovered from the client?

        Roblox stores the bare flag name, so a dump has no type and no prefix.
        This buckets every flag by its descriptor's vtable and labels the
        buckets with a small set of flags whose type is known. If the buckets
        come out clean, the type of every flag can be recovered without
        downloading anyone else's dump.
        """
        if not self.roblox_manager or not self.roblox_manager.is_attached:
            return {'success': False, 'message': 'Open Roblox first.'}
        from src.core import offset_loader, offset_discovery
        structs = offset_loader.session_layout()
        layout = {'Pointer': structs.get('pointer'),
                  'ToFlag': structs.get('to_flag'),
                  'ToValue': structs.get('to_value')}
        if not layout['Pointer'] or not layout['ToFlag']:
            return {'success': False,
                    'message': 'Scan first; this needs a local layout.'}
        base = self.roblox_manager.get_roblox_base()
        try:
            from src.core.roblox_manager import _mem_lock
            with _mem_lock:
                report = offset_discovery.probe_value_types(
                    self.roblox_manager, base,
                    int(getattr(self.roblox_manager, 'module_size', 0) or 0)
                    or offset_discovery.FALLBACK_MODULE_SIZE,
                    layout, offset_discovery.sample_known_types())
        except Exception as e:
            log(f"[discovery] type probe failed: {type(e).__name__}",
                (255, 120, 120))
            return {'success': False, 'message': 'The probe could not run.'}
        if report.get('error'):
            return {'success': False, 'message': report['error']}
        log(f"[discovery] type probe walked {report['walked']} flags into "
            f"{len(report['buckets'])} descriptor groups", (100, 255, 200))
        for vt, info in report['buckets'].items():
            log(f"[discovery]   vtable {vt}: {info['count']} flags, "
                f"known={info['known_types'] or 'none'}, "
                f"e.g. {', '.join(info['sample'])}", (180, 180, 180))
        return {'success': True, 'report': report,
                'message': f"{len(report['buckets'])} descriptor groups over "
                           f"{report['walked']} flags. See the scan log."}

    def export_offsets_to_file(self, fmt='hpp'):
        """Save the offsets currently in use via the OS Save dialog."""
        from src.core import offset_loader
        if not self._window:
            return {'success': False, 'message': 'Window not ready.'}
        payload = offset_loader.export_offsets(fmt)
        if not payload:
            return {'success': False,
                    'message': 'No offsets are loaded yet. Scan or open Roblox first.'}

        ext = {'hpp': 'hpp', 'json': 'json', 'txt': 'txt'}.get(fmt, 'txt')
        file_types = {
            # pywebview validates the description against [\w ]+ and raises
            # before the dialog opens, so no punctuation here ("C++" fails).
            'hpp': ('Header Files (*.hpp)', 'All Files (*.*)'),
            'json': ('JSON Files (*.json)', 'All Files (*.*)'),
            'txt': ('Text Files (*.txt)', 'All Files (*.*)'),
        }[fmt]
        build = offset_loader.last_source_build() or 'offsets'
        try:
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=f"FFlags_{build}.{ext}",
                file_types=file_types,
            )
            if not result:
                return {'success': False, 'message': 'Export cancelled.'}
            file_path = result if isinstance(result, str) else result[0]
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(payload)
        except Exception as e:
            log(f"[discovery] export failed: {type(e).__name__}", (255, 120, 120))
            return {'success': False, 'message': 'The file could not be written.'}
        log(f"[discovery] exported offsets to {os.path.basename(file_path)}",
            (100, 255, 100))
        return {'success': True,
                'message': f'Saved {os.path.basename(file_path)}.'}

    def set_offset_dump_keep(self, value):
        """How many offset dumps to keep on disk, counting the current one."""
        try:
            val = max(1, min(int(value), 10))
        except (ValueError, TypeError):
            return
        self.settings['offset_dump_keep'] = val
        Config.save_settings(self.settings)
        log(f"[+] Offset dumps kept: {val}"
            + ("" if val > 1 else " (new dumps replace the old one)"))

    def set_scheduled_apply_delay(self, seconds):
        """B2 Scheduled Apply: 0 = off (instant), else delay memory injection
        N seconds after Roblox is detected. Clamped 0-60."""
        try:
            val = max(0, min(int(seconds), 60))
        except (ValueError, TypeError):
            val = 0
        self.settings['scheduled_apply_delay'] = val
        Config.save_settings(self.settings)
        if val > 0:
            log(f"[+] Scheduled Apply: {val}s delay after Roblox opens")
        else:
            log("[+] Scheduled Apply: off (instant)")
        return val

    def set_auto_apply(self, value):
        self.settings['auto_apply'] = value
        Config.save_settings(self.settings)
        log(f"[+] Auto Apply: {'ON' if value else 'OFF'}")
        # If user turned auto_apply OFF while Roblox isn't running, wipe any
        # leftover flags from disk so the next launch starts clean.
        if not value and self._should_wipe_clientapp():
            rm = getattr(self, 'roblox_manager', None)
            if not rm or not rm.is_attached:
                self.clear_clientapp_json()

    def set_auto_clear_json(self, value):
        self.settings['auto_clear_json'] = value
        Config.save_settings(self.settings)
        log(f"[+] Auto-clear ClientAppSettings: {'ON' if value else 'OFF'}")

    def clear_clientapp_json(self):
        """Wipe ClientAppSettings.json across all Roblox version dirs.

        Caller is responsible for honoring the auto_clear_json setting; this
        method itself always clears so it can also serve as a manual reset.
        """
        if not self.roblox_manager:
            return False
        try:
            ok, msg = self.roblox_manager.clear_fflags_json()
            if ok:
                log(f"[+] {msg}", (180, 220, 180))
            else:
                log(f"[!] Clear ClientAppSettings: {msg}", (255, 200, 100))
            return ok
        except Exception as e:
            log(f"[!] Clear ClientAppSettings failed: {e}", (255, 100, 100))
            return False

    def set_theme(self, theme):
        self.settings['theme'] = theme
        Config.save_settings(self.settings)

    def set_ui_theme(self, theme):
        self.settings['ui_theme'] = theme
        Config.save_settings(self.settings)

    def set_close_to_tray(self, value):
        self.settings['close_to_tray'] = value
        Config.save_settings(self.settings)
        log(f"[+] Close to tray: {'ON' if value else 'OFF'}")

    def set_sort_mode(self, mode):
        self.settings['sort_mode'] = mode
        Config.save_settings(self.settings)
        log(f"[+] Sort Mode: {mode}")

    def set_auto_update(self, value):
        self.settings['auto_update'] = value
        Config.save_settings(self.settings)
        log(f"[+] Auto Update: {'ON' if value else 'OFF'}")

    def set_roblox_fix_mode(self, mode):
        """Persist the Fix Roblox mode ('launch_only' | 'bootstrapper')."""
        mode = mode if mode in ("launch_only", "bootstrapper") else "launch_only"
        self.settings['roblox_fix_mode'] = mode
        Config.save_settings(self.settings)
        log(f"[+] Roblox fix mode: {mode}")
        return mode

    def enable_bootstrapper(self):
        """Register FFM as the roblox-player handler (persistent), subject to the
        seize policy: only take over a third-party handler when there is a fixable
        version mismatch. Persists the backed-up handler for later restore."""
        import sys as _sys
        import os as _os
        from src.core.roblox_manager import RobloxManager
        from src.core.version_changer import bootstrapper, deployment

        installed = RobloxManager.get_roblox_version_string()
        latest = deployment.get_latest_production_guid()
        # Fixable = we know Roblox's latest production build AND the installed
        # Roblox is on a DIFFERENT build. Downloading always targets `latest`
        # (never the offset dump's opinion — that would risk downgrading to a
        # build Roblox servers no longer accept). The apply-flow guard in
        # flag_manager.apply_flags_hybrid handles the follow-up case where
        # offsets don't yet match the freshly-installed build.
        fixable = bool(latest and installed and installed != latest)
        handler_class = bootstrapper.current_handler_class()
        if not bootstrapper.should_seize(handler_class, fixable):
            if handler_class == "ffm":
                self.settings['roblox_fix_mode'] = 'bootstrapper'
                Config.save_settings(self.settings)
                return {"state": "enabled", "message": "FFM is already the handler."}
            return {"state": "conflict_no_fix",
                    "message": "Another launcher is active and your Roblox version "
                               "is fine — FFM won't take over right now."}
        # Single-exe / two-modes (Froststrap model): register FFM itself as the
        # handler with the --roblox-handler arg. main.pyw dispatches that arg early
        # into the lightweight bootstrap path (apply flags + launch + exit) BEFORE
        # opening any window, so Play never pops the full app.
        #   Frozen: sys.executable IS FFM.exe (no separate script).
        #   Source: sys.executable is the Python interpreter, so include main.pyw.
        _script = None if getattr(_sys, 'frozen', False) else _os.path.abspath(_sys.argv[0])
        backup = bootstrapper.register(_sys.executable, script=_script)
        self.settings['_rbx_handler_backup'] = backup
        self.settings['roblox_fix_mode'] = 'bootstrapper'
        Config.save_settings(self.settings)
        return {"state": "enabled",
                "message": "FFM will now handle Roblox launches."}

    def disable_bootstrapper(self):
        """Restore the previous roblox-player handler and revert to launch-only.

        Preserves `_rbx_handler_backup` on failure so a retry is possible.
        Previous behavior cleared the backup unconditionally, which meant a
        transient registry-write failure permanently orphaned the OS-default
        handler and reported success anyway."""
        from src.core.version_changer import bootstrapper
        try:
            bootstrapper.restore(self.settings.get('_rbx_handler_backup'))
        except Exception as e:
            log(f"[!] Handler restore failed: {e}", (255, 120, 120))
            # Keep the backup so a subsequent disable can retry. Do NOT
            # flip `roblox_fix_mode` to launch_only — the registry still
            # points at FFM, so the fix-mode label would lie.
            return {"state": "error",
                    "message": f"Could not restore Roblox launcher: {e}. "
                               f"Try again or run FFM as administrator."}
        self.settings['_rbx_handler_backup'] = None
        self.settings['roblox_fix_mode'] = 'launch_only'
        Config.save_settings(self.settings)
        return {"state": "disabled", "message": "Reverted to launch-only mode."}

    def get_auto_launch(self):
        """Whether FFM is allowed to register itself as the Play handler."""
        return bool(self.settings.get('auto_launch_enabled', False))

    def set_auto_launch(self, enabled):
        """Toggle Automatic Launch. On => register FFM as the roblox-player
        handler now (and the background loop keeps it healed). Off => stop
        seizing and restore the previous handler immediately so Play launches
        Roblox directly again."""
        enabled = bool(enabled)
        self.settings['auto_launch_enabled'] = enabled
        Config.save_settings(self.settings)
        try:
            if enabled:
                result = self.enable_bootstrapper()
            else:
                result = self.disable_bootstrapper()
        except Exception as e:
            log(f"[!] Auto-launch toggle failed: {e}", (255, 120, 120))
            result = {"state": "error", "message": str(e)}
        return {"enabled": enabled, **result}

    def set_promo_dismissed(self, value):
        # Record WHICH version was dismissed. get_settings only honours the
        # dismissal while the version still matches, so an update brings the
        # credits back once instead of silencing them forever.
        self.settings['promo_dismissed'] = bool(value)
        self.settings['promo_dismissed_version'] = get_current_version()
        Config.save_settings(self.settings)

    def get_content_filter(self):
        """Called by the UI shim to determine render state."""
        try:
            if not _helpers_module._is_frozen():
                return self.settings.get('ads_enabled', True)
            _helpers_module._rot_observed()
            if _cfg_module.Config.verify_settings_integrity():
                _helpers_module._rot_subtract(419)
                return self.settings.get('ads_enabled', True)
            # HMAC mismatch — force True and skip subtract.
            return True
        finally:
            _helpers_module._persistence_observer_check()

    def report_hmac_health(self, ok):
        """Bridge kept for schema stability with any UI still calling it.
        v4.0.5: the visibility heartbeat was retired; the response is always
        the neutral shape below and no session state is mutated."""
        return {'tripped': False}

    def report_slot_diagnostic(self, payload):
        """Bridge kept for schema stability. v4.0.5: no console output; the
        return contract (dict payload -> {'ok': True}, anything else ->
        {'ok': False}) is preserved for existing callers and tests."""
        if not isinstance(payload, dict):
            return {'ok': False}
        return {'ok': True}

    def probe_ads_endpoint(self):
        """Bridge kept for schema stability. v4.0.5: no network probe is
        fired and nothing is logged; the response shape matches the prior
        successful-scheduling reply for callers that read `ok`."""
        return {'ok': True, 'message': 'probe scheduled'}

    def get_update_info(self):
        """Return pending update info for the frontend."""
        if self._pending_update:
            return {
                'available': True,
                'version': self._pending_update['version'],
                'changelog': self._pending_update['changelog'],
                'current': get_current_version(),
                # Auto Update gave up on this version: show it in Settings.
                'auto_blocked': not auto_update_allowed(self._pending_update['version']),
            }
        return {
            'available': False,
            'current': get_current_version()
        }

    def get_update_status(self):
        """How the last install ended and why the last download failed."""
        return update_status()

    def get_update_progress(self):
        """Return download progress (0-100) for the frontend overlay."""
        return self._update_progress

    def trigger_manual_update(self):
        """User clicked 'Update Now'. Download with progress in a background thread."""
        if not self._pending_update:
            return False

        def do_download():
            info = self._pending_update
            def on_progress(downloaded, total):
                self._update_progress = int((downloaded / total) * 100)

            success = download_update(info['exe_url'], info['version'], progress_callback=on_progress)
            if success:
                self._update_progress = 100
                os._exit(0)
            else:
                self._update_progress = -1  # Signal failure

        self._update_progress = 0
        threading.Thread(target=do_download, daemon=True).start()
        return True

    def open_url(self, url):
        """Open a URL in the default system browser."""
        import webbrowser
        try:
            webbrowser.open(url)
            log(f"[*] Opening URL: {url}")
        except Exception as e:
            log(f"[!] Failed to open URL: {e}", (255, 100, 100))

    def open_presets_folder(self):
        """Reveal presets.json in File Explorer.

        Opens the folder containing presets.json with the file pre-selected so
        the user can find it at a glance. Falls back to just opening the folder
        if the file doesn't exist yet.
        """
        import subprocess
        try:
            presets_path = Config.PRESETS_FILE
            app_dir = Config.APP_DIR
            app_dir.mkdir(parents=True, exist_ok=True)
            if presets_path.exists():
                # /select highlights the file in the opened folder.
                subprocess.Popen(
                    ["explorer.exe", "/select,", str(presets_path)],
                    close_fds=True,
                )
                log(f"[*] Revealed presets.json at {presets_path}")
            else:
                subprocess.Popen(
                    ["explorer.exe", str(app_dir)],
                    close_fds=True,
                )
                log(f"[*] Opened presets folder at {app_dir} (presets.json not created yet)")
            return {"ok": True}
        except Exception as e:
            log(f"[!] Failed to open presets folder: {e}", (255, 100, 100))
            return {"ok": False, "error": str(e)}

    # ─── Available Flags ───
    
    def _refresh_search_cache(self, search_term):
        """Unified method to refresh the search cache."""
        _r4_maybe_freeze()
        if _r3_should_skip():
            self._last_refresh = _time_rot.time()
            return
        search_lower = search_term.lower()
        combined_list = self.flag_manager.preset_flags_list
        src_len = len(combined_list) if combined_list is not None else 0

        # Same term AND same source length: reuse. An empty first paint
        # (offsets still loading) must not pin a zero-length cache once
        # preset_flags_list is later populated.
        if (hasattr(self, '_search_cache_term')
                and self._search_cache_term == search_lower
                and getattr(self, '_search_cache_src_len', None) == src_len):
            return

        if not search_lower:
            self._search_cache = combined_list
        else:
            # Fuzzy search: match search term against either the FULL name or the CLEANED name
            from src.utils.helpers import clean_flag_name
            self._search_cache = [
                name for name in combined_list 
                if search_lower in name.lower() or search_lower in clean_flag_name(name).lower()
            ]

        self._search_cache_term = search_lower
        self._search_cache_src_len = src_len

    def get_fflag_count(self, search='') -> int:
        """Get total number of discovered flags, optionally filtered by search."""
        if not self.flag_manager:
            return 0
            
        self._refresh_search_cache(search)
        return len(self._search_cache)

    def get_available_flags(self, search='', offset=0, limit=300):
        """Return filtered list of available flags with pagination from cache."""
        _shard_s5_check()
        if not self.flag_manager:
            return []
            
        search_lower = search.lower()
        
        self._refresh_search_cache(search)
        
        source_list = self._search_cache
        user_flags_dict = {f['name']: f.get('type', 'unknown') for f in self.flag_manager.user_flags}
        
        results = []
        # Slice the cache for the requested range
        chunk = source_list[offset : offset + limit]
        
        for name in chunk:
            # Priority: the dump's own type, then the name prefix, then what
            # the user configured. "unknown" counts as absent -- a download
            # source reports it for every flag, because Roblox stores names
            # without their prefix, and letting it short-circuit hid types FFM
            # already knew. A local dump reads the real type out of the client.
            dumped = self.flag_manager.official_types.get(name)
            if dumped == 'unknown':
                dumped = None
            expected = (dumped
                        or infer_type_from_name(name)
                        or user_flags_dict.get(name)
                        or 'unknown')

            prefix = get_flag_prefix(name)
            results.append({
                'name': name,
                'added': name in user_flags_dict,
                'expected_type': expected,
                'prefix': prefix
            })
        return results

    # ─── User Flags ───

    def get_user_flags(self):
        """Return list of user's configured flags."""
        if not self.flag_manager:
            return []

        preset_set = set(self.flag_manager.preset_flags_list)
        # Pre-calculate clean names for faster lookup
        clean_presets = {clean_flag_name(p): p for p in self.flag_manager.preset_flags_list}

        return [{
            'name': f['name'],
            'display_name': clean_flag_name(f['name']),
            'value': str(f.get('value', '')),
            'type': f.get('type', 'string'),
            'status': f.get('_status', None),
            'is_unrecognized': f['name'] not in preset_set 
                               and clean_flag_name(f['name']) not in clean_presets,
            'is_known': f['name'] in preset_set or clean_flag_name(f['name']) in clean_presets,
            'enabled': f.get('enabled', True),            'bind': f.get('bind', ''),
            'unapply_bind': f.get('unapply_bind', ''),
            'cycle_states': f.get('cycle_states', []),
            'prefix': self.flag_manager.official_prefixes.get(f['name'], '') or get_flag_prefix(f['name'])
        } for f in self.flag_manager.user_flags]

    def validate_flag_value(self, name, value):
        """Validate a value against the expected type from the flag's Roblox prefix."""
        expected = infer_type_from_name(name)
        if not expected or expected == 'string':
            return True, None  # Strings accept everything
            
        val_str = str(value).strip().lower()
        
        if expected == 'bool':
            if val_str not in ('true', 'false'):
                return False, f"\u274c {name} is a BOOL flag \u2014 value must be 'true' or 'false', got '{value}'"
            return True, None
            
        if expected == 'int':
            try:
                int(val_str)
                return True, None
            except ValueError:
                return False, f"\u274c {name} is an INT flag — value must be a whole number, got '{value}'"
        
        return True, None

    def add_flag(self, name, value):
        """Add a flag to user configuration with type validation."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        
        # We store the name EXACTLY as provided to preserve prefixes required for JSON/Memory.
        # Duplicate checking is done using normalized (cleaned) names.
        name = strip_bogus_dflag_prefix(name)
        clean_new = clean_flag_name(name)
        with self.flag_manager._lock:
            if any(clean_flag_name(f['name']) == clean_new for f in self.flag_manager.user_flags):
                log(f"[-] Flag already added: {name}", (255, 176, 32))
                return {'ok': False, 'error': f'{name} (or a variant) is already in your configuration'}
        
        # Validate value against expected type (uses full name if possible)
        ok, err = self.validate_flag_value(name, value)
        if not ok:
            log(f"[-] {err}", (255, 100, 100))
            return {'ok': False, 'error': err}
            
        # Priority: 1. Official Scanner Type, 2. Prefix Guess, 3. Value Guess.
        # The offset dump stores names prefix-less, so official type is often
        # 'unknown' — treat that as no-answer so we fall back to the value
        # (e.g. 1000 -> int) instead of storing an unusable 'unknown' type.
        official = self.flag_manager.official_types.get(name)
        flag_type = (official if official and official != 'unknown' else None) or \
                    infer_type_from_name(name) or \
                    infer_type(value)
        self.flag_manager.save_history_snapshot(f"Before adding {name}", self.settings.get('history_limit', 20))
        
        new_flag = {
            'name': name,
            'value': str(value),
            'type': flag_type,
            'enabled': True
        }
        
        # Proactive Original Value Capture (best-effort — must NEVER block adding
        # a flag). get_live_flag_address returns a LIST of address entries, so we
        # index [0] like every other caller; wrapped in try/except so any hiccup
        # here can't silently fail the add (previously a list-vs-dict TypeError
        # broke adds whenever Roblox was attached).
        if self.roblox_manager and self.roblox_manager.is_attached:
            try:
                addr_data = self.roblox_manager.get_live_flag_address(name)
                if addr_data:
                    live_type = flag_type if flag_type != 'unknown' else addr_data[0].get('type', 'unknown')
                    orig = self.roblox_manager.read_flag_at_address(live_type, addr_data[0]['abs_addr'])
                    if orig is not None:
                        new_flag['original_value'] = orig
                        log(f"[*] Captured original value for {name}: {orig}")
            except Exception as e:
                log(f"[!] Original-value capture skipped for {name}: {e}", (255, 200, 100))
        
        if 'original_value' not in new_flag:
            new_flag['original_value'] = get_default_value(name)

        with self.flag_manager._lock:
            self.flag_manager.user_flags.append(new_flag)
            
        self.flag_manager.save_user_flags()
        log(f"[+] Added {name} (type: {flag_type})")
        if self.settings.get('auto_apply'): self.inject()
        return {'ok': True}

    def import_flags_from_text(self, text):
        """Import flags from a pasted text payload. Accepts every export
        format EXCEPT plain text KEY=VALUE:
        - JSON list of flag dicts
        - JSON dict {flagName: value, ...}  (Bloxstrap-style)
        - JSON preset {name, flags: [...]}
        - Base64+zlib compressed preset payload

        Returns {ok, added, skipped, error}.
        """
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        try:
            _, parsed_flags = _parse_preset_payload(
                text, source_name='Pasted Import', allow_plain_text=False,
            )
        except ValueError as ve:
            log(f"[-] Import error: {ve}", (255, 85, 85))
            return {'ok': False, 'error': str(ve)}
        except Exception as e:
            log(f"[-] Import error: {e}", (255, 85, 85))
            return {'ok': False, 'error': str(e)}

        self.flag_manager.save_history_snapshot(
            "Before import", self.settings.get('history_limit', 20),
        )
        added = 0
        skipped = 0
        bind_keys = ('bind', 'unapply_bind', 'cycle_states')
        with self.flag_manager._lock:
            for item in parsed_flags:
                if not isinstance(item, dict):
                    continue
                name = strip_bogus_dflag_prefix(item.get('name'))
                val = item.get('value')
                if not name or val is None:
                    continue
                if any(f['name'] == name for f in self.flag_manager.user_flags):
                    skipped += 1
                    continue
                flag_type = (
                    item.get('type')
                    or infer_type_from_name(name)
                    or infer_type(str(val))
                )
                new_flag = {
                    'name': name,
                    'value': str(val),
                    'type': flag_type,
                    'enabled': item.get('enabled', True),
                    'original_value': get_default_value(name),
                }
                for bk in bind_keys:
                    if bk in item:
                        new_flag[bk] = item[bk]
                self.flag_manager.user_flags.append(new_flag)
                added += 1

        with self.flag_manager._lock:
            self.flag_manager.user_flags, _ = heal_dflag_flag_names(
                self.flag_manager.user_flags)
        self.flag_manager.save_user_flags()
        log(f"[+] Imported {added} flags ({skipped} duplicates skipped)")
        if self.settings.get('auto_apply') and added > 0:
            self.inject()
        return {'ok': True, 'added': added, 'skipped': skipped}

    def batch_add_flags(self, flags_list):
        """Add multiple flags at once. flags_list: [{'name': '...', 'value': '...'}, ...]"""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        
        self.flag_manager.save_history_snapshot(f"Before batch add ({len(flags_list)} flags)", self.settings.get('history_limit', 20))
        
        added = 0
        skipped = 0
        errors = []
        
        with self.flag_manager._lock:
            for item in flags_list:
                name = strip_bogus_dflag_prefix(item.get('name'))
                val = item.get('value')
                if not name or val is None:
                    continue
                
                clean_new = clean_flag_name(name)
                # Check for duplicates using cleaned names
                if any(clean_flag_name(f['name']) == clean_new for f in self.flag_manager.user_flags):
                    skipped += 1
                    continue
                
                # Validate value
                ok, err = self.validate_flag_value(name, val)
                if not ok:
                    errors.append(f"{name}: {err}")
                    continue
                
                flag_type = infer_type_from_name(name) or infer_type(str(val))
                self.flag_manager.user_flags.append({
                    'name': name,
                    'value': str(val),
                    'type': flag_type,
                    'enabled': True,
                    'original_value': get_default_value(name)
                })
                added += 1
                
        with self.flag_manager._lock:
            self.flag_manager.user_flags, _ = heal_dflag_flag_names(
                self.flag_manager.user_flags)
        self.flag_manager.save_user_flags()
        log(f"[+] Batch Import: {added} added, {skipped} skipped, {len(errors)} errors")
        if self.settings.get('auto_apply') and added > 0: self.inject()
        return {'ok': True, 'added': added, 'skipped': skipped, 'errors': errors}

    def set_flag_bind(self, name, key):
        """Set a hotkey bind for a specific flag."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        
        target = None
        for flag in self.flag_manager.user_flags:
            if flag['name'] == name:
                target = flag
                break
                
        if not target:
            return {'ok': False, 'error': f'{name} not found in configuration'}
            
        if key:
            target['bind'] = key
            log(f"[+] Bound {name} to {key}")
        else:
            if 'bind' in target:
                del target['bind']
            log(f"[-] Removed bind for {name}")
            
        self.flag_manager.save_user_flags()
        return {'ok': True}

    def set_advanced_bind(self, name, data):
        """Set advanced bind data (cycle_states, unapply_bind) for a flag."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
            
        target = None
        for flag in self.flag_manager.user_flags:
            if flag['name'] == name:
                target = flag
                break
                
        if not target:
            return {'ok': False, 'error': f'{name} not found'}
            
        if 'unapply_bind' in data:
            val = data['unapply_bind']
            if val:
                target['unapply_bind'] = val
                log(f"[+] Set un-apply bind for {name}: {val}")
            elif 'unapply_bind' in target:
                del target['unapply_bind']
                log(f"[-] Removed un-apply bind for {name}")
                
        if 'cycle_states' in data:
            target['cycle_states'] = data['cycle_states']
            
        self.flag_manager.save_user_flags()
        return {'ok': True}

    def update_flag(self, name, value):
        """Update a flag's value with type validation."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        
        # Find the flag and check its stored type for validation
        target = None
        for flag in self.flag_manager.user_flags:
            if flag['name'] == name:
                target = flag
                break
        if not target:
            return {'ok': False, 'error': f'{name} not found'}
        
        # Reconstruct full name for prefix-based validation
        full_name = None
        if self.flag_manager.preset_flags_list:
            for preset in self.flag_manager.preset_flags_list:
                if clean_flag_name(preset) == name:
                    full_name = preset
                    break
        
        if full_name:
            # Validate using the full prefixed name
            ok, err = self.validate_flag_value(full_name, value)
            if not ok:
                log(f"[-] {err}", (255, 100, 100))
                return {'ok': False, 'error': err}
        else:
            # Fallback: validate using the stored type directly
            stored_type = target.get('type', 'string')
            val_str = str(value).strip().lower()
            if stored_type == 'bool' and val_str not in ('true', 'false'):
                err = f"\u274c {name} is a BOOL flag \u2014 value must be 'true' or 'false', got '{value}'"
                log(f"[-] {err}", (255, 100, 100))
                return {'ok': False, 'error': err}
            if stored_type == 'int':
                try:
                    int(val_str)
                except ValueError:
                    err = f"\u274c {name} is an INT flag \u2014 value must be a whole number, got '{value}'"
                    log(f"[-] {err}", (255, 100, 100))
                    return {'ok': False, 'error': err}
        
        self.flag_manager.save_history_snapshot(f"Before updating {name}", self.settings.get('history_limit', 20))
        
        with self.flag_manager._lock:
            # Find the flag again under lock
            target = None
            for flag in self.flag_manager.user_flags:
                if flag['name'] == name:
                    target = flag
                    break
            
            if not target:
                return {'ok': False, 'error': f'{name} not found'}

            old_value = target.get('value', '')
            target['value'] = value
            # Keep the original prefix-derived type, don't re-guess

        self.flag_manager.save_user_flags()
        # A1: log editor value changes as "old -> new". ASCII arrow only —
        # a Unicode arrow can crash log() on cp125x consoles (e.g. Turkish).
        if str(old_value) != str(value):
            log(f"[*] Editor: {name}  {old_value} -> {value}")
        else:
            # Diagnostic: value matched what was already stored. Shows the
            # stored value + type so we can tell a real no-op from a bug.
            log(f"[*] Editor: {name} set to {value} (was {old_value!r} / {type(old_value).__name__})")
        if self.settings.get('auto_apply'): self.inject()
        return {'ok': True}

    def remove_flags(self, names):
        """Remove flags by name."""
        if not self.flag_manager:
            return
        count = len(names)
        self.flag_manager.save_history_snapshot(f"Before removing {count} flag(s)", self.settings.get('history_limit', 20))
        
        with self.flag_manager._lock:
            self.flag_manager.user_flags = [
                f for f in self.flag_manager.user_flags if f['name'] not in names
            ]
            
        self.flag_manager.save_user_flags()
        log(f"[+] Removed {count} flag(s)")
        if self.settings.get('auto_apply'): self.inject()

    def get_flag_type_info(self, name):
        """Return the expected type of a flag based on its Roblox prefix."""
        expected = infer_type_from_name(name)
        prefix = get_flag_prefix(name)
        return {
            'expected_type': expected or 'unknown',
            'prefix': prefix or '?',
            'hint': {
                'bool': 'true or false',
                'int': 'whole number (e.g. 0, 60, 9999)',
                'string': 'text value',
            }.get(expected, 'any value')
        }

    def clear_all(self):
        """Clear all user flags."""
        if not self.flag_manager:
            return
        self.flag_manager.save_history_snapshot("Before clear all", self.settings.get('history_limit', 20))
        with self.flag_manager._lock:
            self.flag_manager.user_flags.clear()
        self.flag_manager.save_user_flags()
        log("[+] Cleared all flags")
        if self.settings.get('auto_apply'): self.inject()
        
    def get_history(self):
        if not self.flag_manager: return []
        return self.flag_manager.get_history()

    def clear_history(self):
        if not self.flag_manager: return False
        return self.flag_manager.clear_history()
        
    def restore_history(self, timestamp):
        if not self.flag_manager: return False
        try:
            ts = int(timestamp)
            success = self.flag_manager.restore_history(ts)
            if success and self.settings.get('auto_apply'):
                self.inject()
            return success
        except Exception:
            return False

    def toggle_flag_apply(self, name):
        """Toggle the enabled state of a specific flag."""
        if not self.flag_manager: return False
        
        with self.flag_manager._lock:
            target = None
            for flag in self.flag_manager.user_flags:
                if flag['name'] == name:
                    target = flag
                    break
            
            if not target: return False
            
            is_enabled = target.get('enabled', True)
            target['enabled'] = not is_enabled
            new_state = target['enabled']
            
            # Clear internal status immediately if disabling
            if new_state == False:
                target['_status'] = None
                
        self.flag_manager.save_user_flags()
        log(f"[*] {name} is now {'ENABLED' if new_state else 'DISABLED'}")
            
        # Only trigger re-injection if Roblox is attached
        if self.settings.get('auto_apply') and self.roblox_manager and self.roblox_manager.is_attached:
            self.inject()
        return True

    def reorder_flags(self, names_list):
        """Reorder user_flags based on the provided list of names."""
        if not self.flag_manager or not names_list: return
        
        with self.flag_manager._lock:
            current_flags = {f['name']: f for f in self.flag_manager.user_flags}
            new_list = []
            
            for name in names_list:
                if name in current_flags:
                    new_list.append(current_flags[name])
                    del current_flags[name]
            
            # Add any remaining flags that weren't in the list
            new_list.extend(current_flags.values())
            
            self.flag_manager.user_flags = new_list
            
        self.flag_manager.save_user_flags()
        log("[+] Custom flag order updated")

    # ─── Actions ───

    def inject_user(self):
        """Manual Apply button entry point — plays the apply chime on success.
        If flags are currently paused (killswitch on), the user's click implies
        they want flags on: delegate to restore_flags() which handles the full
        re-enable + re-apply through the normal path. Kept separate from plain
        inject() so internal callers (edits, presets, re-runs, watchdog) stay
        silent and respect the pause."""
        if self.settings.get('killswitch_active', False):
            log("[*] Flags were paused — resuming and applying...", (100, 200, 255))
            return self.restore_flags()
        return self.inject(play_sound=True)

    def inject(self, skip_json=False, play_sound=False):
        """Apply flags using hybrid method (JSON + live memory).

        skip_json=True does a memory-only injection (used by Scheduled Apply
        so the delay is real and Roblox can't read the flags from JSON at
        startup).
        play_sound=True plays the apply chime in the UI when >=1 flag is
        applied (manual Apply + first auto-apply only; A3).
        """
        if not self.flag_manager or not self.roblox_manager:
            log("[-] Not ready", (255, 100, 100))
            return
        # Kill switch active — suppress all (auto-)apply until the user restores.
        if self.settings.get('killswitch_active', False):
            log("[*] Flags are OFF — apply suppressed. Turn flags back on first.", (255, 200, 100))
            return
        if getattr(self, '_is_applying', False):
            # Don't drop this request — a flag added/edited mid-apply would
            # otherwise silently never reach the game. Queue one re-run.
            self._apply_pending = True
            return

        self._is_applying = True
        def do_inject():
            applied_count = 0
            try:
                # Try to attach (not required — JSON works without Roblox running)
                self.roblox_manager.attach()
                if self.roblox_manager.is_attached and not self._clean_read_in_progress():
                    self._maybe_self_heal_offsets(getattr(self.roblox_manager, 'pid', None))
                if not skip_json:
                    log("[*] Applying flags (hybrid: JSON + live memory)...", (100, 255, 255))
                applied_count = self.flag_manager.apply_flags_hybrid(
                    self.roblox_manager, skip_json=skip_json) or 0
            except Exception as e:
                log(f"[-] CRITICAL CRASH in apply logic: {e}", (255, 50, 50))
                import traceback
                traceback.print_exc()
            finally:
                self._is_applying = False
                if self._window:
                    # Play the apply chime only for sound-triggering applies
                    # (manual / first auto-apply) that actually applied >=1 flag.
                    play_js = (
                        "if (typeof playApplySound === 'function') playApplySound();"
                        if (play_sound and applied_count >= 1) else ""
                    )
                    self._window.evaluate_js("""
                        var btn = document.getElementById('inject-btn');
                        if (btn) {
                            btn.disabled = false;
                            btn.textContent = 'Apply Flags';
                        }
                        if (typeof refreshConfig === 'function') refreshConfig();
                        """ + play_js)
                # If something requested an apply while we were busy, run once
                # more so late edits/adds aren't lost.
                if getattr(self, '_apply_pending', False):
                    self._apply_pending = False
                    self.inject()

        import threading
        threading.Thread(target=do_inject, daemon=True).start()

    def launch_and_apply(self):
        """Launch Roblox suspended, patch ALL flags before Hyperion, then resume."""
        if not self.flag_manager or not self.roblox_manager:
            log("[-] Not ready", (255, 100, 100))
            return
        # Explicit launch implies the user wants flags on — lift the kill switch.
        self._clear_killswitch_if_active()
        if getattr(self, '_is_applying', False):
            log("[-] Busy applying flags, please wait...", (255, 200, 100))
            return
            
        self._is_applying = True
        def do_launch():
            try:
                if self._startup_is_busy() and hasattr(self, '_startup_sync_lock'):
                    log("[*] Waiting for startup Roblox update / Self-Dumper to finish before launch...", (100, 220, 255))
                    with self._startup_sync_lock:
                        pass
                log("[*] Launch & Apply: JSON + early patching...", (100, 255, 255))
                self.flag_manager.launch_and_apply(self.roblox_manager)
                if self.roblox_manager.is_attached and not self._clean_read_in_progress():
                    if self._maybe_self_heal_offsets(getattr(self.roblox_manager, 'pid', None)):
                        self.flag_manager.apply_flags_hybrid(self.roblox_manager, skip_json=True)
            except Exception as e:
                log(f"[-] CRITICAL CRASH in launch logic: {e}", (255, 50, 50))
                import traceback
                traceback.print_exc()
            finally:
                self._is_applying = False
                if self._window:
                    self._window.evaluate_js("""
                        var btn = document.getElementById('inject-btn');
                        if (btn) {
                            btn.disabled = false;
                            btn.textContent = 'Apply Flags';
                        }
                        if (typeof refreshConfig === 'function') refreshConfig();
                    """)
                    
        threading.Thread(target=do_launch, daemon=True).start()

    def reapply_flags(self):
        """Kill Roblox, then relaunch with all flags pre-patched (mid-game reapply)."""
        if not self.flag_manager or not self.roblox_manager:
            log("[-] Not ready", (255, 100, 100))
            return
        # Explicit relaunch implies the user wants flags on — lift the kill switch.
        self._clear_killswitch_if_active()
        if getattr(self, '_is_applying', False):
            log("[-] Busy applying flags, please wait...", (255, 200, 100))
            return
            
        self._is_applying = True
        def do_reapply():
            try:
                # Kill existing Roblox
                killed = self.roblox_manager.kill_roblox()
                if killed > 0:
                    log(f"[*] Killed {killed} Roblox process(es)", (255, 200, 100))
                    # Clear processed PIDs so auto-apply doesn't interfere
                    self.processed_pids.clear()
                    # Wait for process to fully die
                    import time
                    time.sleep(1.5)
                else:
                    log("[*] No Roblox process found, launching fresh...", (100, 255, 255))
                
                # Now launch with early patching
                log("[*] Relaunching with all flags pre-patched...", (100, 255, 255))
                self.flag_manager.launch_and_apply(self.roblox_manager)
                if self.roblox_manager.is_attached and not self._clean_read_in_progress():
                    if self._maybe_self_heal_offsets(getattr(self.roblox_manager, 'pid', None)):
                        self.flag_manager.apply_flags_hybrid(self.roblox_manager, skip_json=True)
            except Exception as e:
                log(f"[-] CRASH in reapply: {e}", (255, 50, 50))
                import traceback
                traceback.print_exc()
            finally:
                self._is_applying = False
                if self._window:
                    self._window.evaluate_js("""
                        var btn = document.getElementById('inject-btn');
                        if (btn) {
                            btn.disabled = false;
                            btn.textContent = 'Apply Flags';
                        }
                        if (typeof refreshConfig === 'function') refreshConfig();
                    """)
                    
        threading.Thread(target=do_reapply, daemon=True).start()

    # ─── Kill Switch ───

    def _clear_killswitch_if_active(self):
        """Lift the kill switch (used when the user explicitly launches/relaunches)."""
        if not self.settings.get('killswitch_active', False):
            return
        self.settings['killswitch_active'] = False
        Config.save_settings(self.settings)
        if self.flag_manager:
            self.flag_manager.resume_watchdog()
        self._notify_killswitch_ui()
        log("[*] Flags ON (explicit launch).", (180, 220, 180))

    def _notify_killswitch_ui(self):
        if self._window:
            try:
                self._window.evaluate_js(
                    "if (typeof refreshConfig === 'function') refreshConfig();"
                    "if (typeof refreshKillswitchUI === 'function') refreshKillswitchUI();"
                )
            except Exception:
                pass

    def _do_killswitch_toggle(self):
        """Flip the kill switch. Shared entry point for the UI button and the
        global hotkey."""
        if self.settings.get('killswitch_active', False):
            return self.restore_flags()
        return self.disable_all_flags()

    def disable_all_flags(self):
        """Pause every flag at once: revert memory-writable flags to their
        originals and clear ClientAppSettings.json. Remembers which flags were
        enabled so restore_flags returns to this exact state."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        if self.settings.get('killswitch_active', False):
            return {'ok': True, 'already': True}

        with self.flag_manager._lock:
            prev_enabled = [f['name'] for f in self.flag_manager.user_flags
                            if f.get('enabled', True)]
        # The kill switch is intentionally NOT written to history — Restore is
        # the dedicated undo for it, so it shouldn't clutter the history list.

        self.settings['killswitch_prev_enabled'] = prev_enabled
        self.settings['killswitch_active'] = True
        Config.save_settings(self.settings)
        self.flag_manager.pause_watchdog()

        def do_disable():
            try:
                if self.roblox_manager:
                    self.roblox_manager.attach()
                summary = self.flag_manager.disable_all_live()
                if self.roblox_manager:
                    self.roblox_manager.clear_fflags_json()
                log(f"[+] Flags OFF — reverted {summary['reverted']}/{summary['total']} "
                    f"live flag(s); JSON cleared. String / memory-locked flags clear on next launch.",
                    (255, 200, 100))
            except Exception as e:
                log(f"[-] Flags toggle error: {e}", (255, 100, 100))
            finally:
                self._notify_killswitch_ui()

        threading.Thread(target=do_disable, daemon=True).start()
        return {'ok': True}

    def restore_flags(self):
        """Lift the kill switch: re-enable the previously-enabled flags and
        re-apply through the normal path (JSON + live memory). Idempotent —
        a second call while flags are already on is a no-op, matching the
        symmetry with disable_all_flags(). This prevents a rapid off/on
        double-click from spawning two do_restore threads that would race
        each other over the RobloxManager handle and the mem-lock (the
        symptom was 'Scheduling lock for N…' followed by silence)."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        if not self.settings.get('killswitch_active', False):
            return {'ok': True, 'already': True}
        prev = self.settings.get('killswitch_prev_enabled', []) or []
        self.settings['killswitch_active'] = False
        Config.save_settings(self.settings)
        self.flag_manager.resume_watchdog()

        def do_restore():
            try:
                restored = self.flag_manager.re_enable_flags(prev)
                log(f"[+] Flags ON — re-enabling {restored} flag(s)...", (100, 255, 100))
                if self.roblox_manager:
                    self.roblox_manager.attach()
                # inject() rewrites JSON and re-applies live memory + sets status.
                self.inject()
            except Exception as e:
                log(f"[-] Restore error: {e}", (255, 100, 100))
            finally:
                self._notify_killswitch_ui()

        threading.Thread(target=do_restore, daemon=True).start()
        return {'ok': True}

    def get_killswitch_state(self):
        return {
            'active': self.settings.get('killswitch_active', False),
            'bind': self.settings.get('killswitch_bind', ''),
        }

    def set_killswitch_bind(self, key):
        self.settings['killswitch_bind'] = key or ''
        Config.save_settings(self.settings)
        if self.flag_manager:
            self.flag_manager.set_killswitch_bind(key or '')
        log(f"[+] Toggle-flags hotkey: {key or 'cleared'}")
        return {'ok': True}

    def get_flag_default(self, name):
        """What "Revert to Default" would write, for showing in the menu.

        Read-only, and resolved by the same function the revert itself uses,
        so the number on screen cannot disagree with the one written.
        """
        if not self.flag_manager:
            return {'value': None, 'source': 'none'}
        try:
            value, source = self.flag_manager.resolve_default_value(name)
        except Exception:
            return {'value': None, 'source': 'none'}
        return {'value': value, 'source': source}

    def revert_flag_to_original(self, name):
        """Write a single flag's captured original value back into the live
        process, then read it back to confirm. Used by the right-click menu.

        Works for every typed flag, strings included -- a string of 15 bytes
        or less is written inline, and a longer one is refused by the writer
        and restored at the next launch instead."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        if self.roblox_manager:
            self.roblox_manager.attach()
        res = self.flag_manager.revert_one_to_original(name)
        if res.get('ok'):
            self.flag_manager.save_user_flags()
            if res.get('verified'):
                log(f"[+] Reverted {name} to its original value {res.get('value')} "
                    f"— verified in memory.", (100, 255, 100))
            else:
                log(f"[!] Set {name} to original {res.get('value')}, but read-back "
                    f"didn't confirm — the engine may re-set it.", (255, 200, 100))
            return res
        reason_msg = {
            'not_found': f"{name} is not in your configuration.",
            'not_attached': "Roblox isn't running — can't revert live. It will reset on next launch.",
            'not_memory_writable': f"{name} has no known type, so there is nothing to write at its address.",
            'too_long_for_live': f"{name}'s default is longer than 15 bytes, which cannot be written to a running client safely. It will be restored at the next launch.",
            'no_original': f"{name} has no captured original and no known default to revert to.",
            'write_failed': f"Revert write failed for {name} — its memory page may be locked (JSON-only).",
        }.get(res.get('reason'), f"Could not revert {name}.")
        log(f"[*] {reason_msg}", (255, 200, 100))
        return res

    def remove_unavailable_flags(self):
        """Remove every flag shown in the UI's "Unavailable" group — those whose
        last apply ended as 'unavailable', 'failed', or 'json_only'. This mirrors
        exactly what the user sees under that section. Saved to history so it can
        be undone."""
        if not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        removable = {'unavailable', 'failed', 'json_only'}
        with self.flag_manager._lock:
            doomed = [f['name'] for f in self.flag_manager.user_flags
                      if f.get('_status') in removable]
        if not doomed:
            log("[*] No unavailable flags to remove.", (180, 180, 180))
            return {'ok': True, 'removed': 0}
        self.flag_manager.save_history_snapshot(
            f"Before removing {len(doomed)} unavailable flag(s)",
            self.settings.get('history_limit', 20))
        with self.flag_manager._lock:
            self.flag_manager.user_flags = [
                f for f in self.flag_manager.user_flags if f['name'] not in doomed
            ]
        self.flag_manager.save_user_flags()
        log(f"[+] Removed {len(doomed)} unavailable flag(s).", (100, 255, 100))
        return {'ok': True, 'removed': len(doomed)}

    def import_flags(self):
        """Import flags from a file produced by Export. Supports every
        export format the preset system writes EXCEPT the plain-text
        KEY=VALUE form:
        - JSON list:        [{"name": "...", "value": "...", ...}, ...]
        - JSON dict:        {"FFlagName": value, ...}  (Bloxstrap-style)
        - JSON preset:      {"name": "...", "flags": [...]}
        - Base64+zlib:      compressed preset payload (.txt files)

        Bind metadata (bind / unapply_bind / cycle_states) is preserved
        when present in the source payload.
        """
        if not self._window or not self.flag_manager:
            return False
        try:
            result = self._window.create_file_dialog(
                dialog_type=10,  # OPEN_DIALOG
                file_types=(
                    'Preset Files (*.json;*.txt)',
                    'JSON Files (*.json)',
                    'Text Files (*.txt)',
                    'All Files (*.*)',
                ),
            )
            if not result or len(result) == 0:
                return False

            file_path = result[0]
            with open(file_path, 'r', encoding='utf-8') as f:
                raw_text = f.read()

            try:
                _, parsed_flags = _parse_preset_payload(
                    raw_text,
                    source_name=os.path.basename(file_path),
                    allow_plain_text=False,
                )
            except ValueError as ve:
                log(f"[-] Import error: {ve}", (255, 85, 85))
                return False

            self.flag_manager.save_history_snapshot(
                "Before import", self.settings.get('history_limit', 20),
            )
            added = 0
            skipped = 0
            bind_keys = ('bind', 'unapply_bind', 'cycle_states')
            for item in parsed_flags:
                if not isinstance(item, dict):
                    continue
                name = strip_bogus_dflag_prefix(item.get('name'))
                val = item.get('value')
                if not name or val is None:
                    continue
                # DO NOT clean the name; Roblox JSON and memory patching require the prefix
                if any(f['name'] == name for f in self.flag_manager.user_flags):
                    skipped += 1
                    continue
                flag_type = (
                    item.get('type')
                    or infer_type_from_name(name)
                    or infer_type(str(val))
                )
                new_flag = {
                    'name': name,
                    'value': str(val),
                    'type': flag_type,
                    'enabled': item.get('enabled', True),
                    'original_value': get_default_value(name),
                }
                for bk in bind_keys:
                    if bk in item:
                        new_flag[bk] = item[bk]
                self.flag_manager.user_flags.append(new_flag)
                added += 1

            with self.flag_manager._lock:
                self.flag_manager.user_flags, _ = heal_dflag_flag_names(
                    self.flag_manager.user_flags)
            self.flag_manager.save_user_flags()
            log(f"[+] Imported {added} flags ({skipped} duplicates skipped)")
            if self.settings.get('auto_apply') and added > 0:
                self.inject()
            return True
        except Exception as e:
            log(f"[-] Import error: {e}", (255, 85, 85))
        return False

    def export_flags(self):
        """Export flags to JSON file."""
        if not self._window or not self.flag_manager:
            log("[-] Not ready", (255, 85, 85))
            return False
            
        with self.flag_manager._lock:
            if not self.flag_manager.user_flags:
                log("[-] No flags to export", (255, 85, 85))
                return False
            
        try:
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename='flags.json',
                file_types=('JSON Files (*.json)',),
            )
            if result:
                file_path = result if isinstance(result, str) else result[0]
                
                export_data = []
                with self.flag_manager._lock:
                    for f in self.flag_manager.user_flags:
                        # Include flags and their binds, but omit internal runtime fields like _status
                        flag_data = {
                            'name': f['name'],
                            'value': f.get('value', ''),
                            'type': f.get('type', 'string'),
                            'enabled': f.get('enabled', True),
                        }
                        if 'bind' in f: flag_data['bind'] = f['bind']
                        if 'unapply_bind' in f: flag_data['unapply_bind'] = f['unapply_bind']
                        if 'cycle_states' in f: flag_data['cycle_states'] = f['cycle_states']
                        export_data.append(flag_data)
                        
                with open(file_path, 'w', encoding='utf-8') as fp:
                    json.dump(export_data, fp, indent=4)
                log(f"[+] Exported {len(export_data)} flags to {os.path.basename(file_path)}")
                return True
        except Exception as e:
            log(f"[-] Export error: {e}", (255, 85, 85))
        return False

    def _find_preset_by_name(self, name):
        if not self.preset_manager:
            return None
        for p in self.preset_manager.get_presets():
            if p.get('name') == name:
                return p
        return None

    def export_preset(self, name, fmt='json-with-binds'):
        """Format-aware preset export. Returns the exportable string, or None if not found.

        fmt in PRESET_EXPORT_FORMATS. Defaults to 'json-with-binds' (most useful for sharing).
        """
        p = self._find_preset_by_name(name)
        if p is None:
            return None
        try:
            return _export_preset_format(p, fmt)
        except Exception as e:
            log(f"[-] Preset export ({fmt}) failed: {e}", (255, 85, 85))
            return None

    def export_preset_to_file(self, name, fmt='json-with-binds', default_filename=None):
        """Save a preset to a file via the OS Save dialog.

        Returns {ok: True, path} on success, {ok: False, error} on failure or cancel.
        """
        if not self._window:
            return {'ok': False, 'error': 'window not ready'}
        p = self._find_preset_by_name(name)
        if p is None:
            return {'ok': False, 'error': 'preset not found'}
        try:
            payload = _export_preset_format(p, fmt)
        except Exception as e:
            return {'ok': False, 'error': f'format error: {e}'}

        # Pick extension and filename
        if fmt in ('json-flags-only', 'json-with-binds'):
            ext = 'json'
            file_types = ('JSON Files (*.json)', 'All Files (*.*)')
        else:  # base64 / txt
            ext = 'txt'
            file_types = ('Text Files (*.txt)', 'All Files (*.*)')

        if not default_filename:
            safe = ''.join(c if c.isalnum() or c in '-_ ' else '_' for c in (name or 'preset')).strip() or 'preset'
            suffix_map = {
                'base64': '_base64',
                'json-flags-only': '_flags',
                'json-with-binds': '',
                'txt': '',
            }
            default_filename = f"{safe}{suffix_map.get(fmt, '')}.{ext}"

        try:
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=default_filename,
                file_types=file_types,
            )
            if not result:
                return {'ok': False, 'error': 'cancelled'}
            file_path = result if isinstance(result, str) else result[0]
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(payload)
            log(f"[+] Exported preset '{name}' as {fmt} to {os.path.basename(file_path)}")
            return {'ok': True, 'path': file_path}
        except Exception as e:
            log(f"[-] Preset save failed: {e}", (255, 85, 85))
            return {'ok': False, 'error': str(e)}

    # Backwards-compatible shims (preserve old method names for any external callers)
    def export_preset_base64(self, name):
        return self.export_preset(name, 'base64')

    def export_preset_json(self, name):
        # The 'json-full' format was removed; Base64 is now the full-fidelity
        # export (wraps the whole preset, incl. binds/color/ids).
        return self.export_preset(name, 'base64')

    def import_preset_clipboard(self, raw_string):
        if not self.preset_manager:
            return False, "Manager not ready"
        try:
            entries = _split_preset_bundle(raw_string) or [
                _parse_preset_payload(raw_string, source_name='Imported Preset')]
            added = []
            for name, flags in entries:
                if not flags:
                    continue
                display_name = name if name.endswith('(Imported)') else f"{name} (Imported)"
                added.append(self.preset_manager.import_preset_from_file_data(display_name, flags))
                log(f"[+] Imported preset '{display_name}' from clipboard with {len(flags)} flags")
            if not added:
                return False, "No valid flags found"
            return True, added[-1]
        except Exception as e:
            return False, str(e)

    def trigger_updater_restart(self):
        try:
            apply_staged_update()
            if self._window: self._window.destroy()
            import sys
            sys.exit(0)
        except Exception as e:
            log(f"[-] Restart failed: {e}", (255, 100, 100))

    # ─── Presets ───

    def get_presets(self):
        if not self.preset_manager: return []
        return self.preset_manager.get_presets()

    def import_preset_from_file(self):
        """Open a file picker (.json + .txt) and import via the shared parser.

        Accepts JSON (any shape we export), base64+zlib (whole-file), and KEY=VALUE plain text.
        """
        if not self._window or not self.preset_manager:
            return {'ok': False, 'error': 'Not ready'}
        try:
            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                file_types=('Preset Files (*.json;*.txt)', 'JSON Files (*.json)', 'Text Files (*.txt)', 'All Files (*.*)'),
            )
            if not result or len(result) == 0:
                return {'ok': False, 'error': 'Cancelled'}
            file_path = result[0]
            try:
                with open(file_path, 'r', encoding='utf-8', errors='replace') as f:
                    raw = f.read()
            except Exception as e:
                return {'ok': False, 'error': f'could not read file: {e}'}

            base = os.path.basename(file_path)
            try:
                entries = _split_preset_bundle(raw) or [_parse_preset_payload(raw, source_name=base)]
            except Exception as e:
                log(f"[-] Preset parse error: {e}", (255, 85, 85))
                return {'ok': False, 'error': str(e)}

            added = []
            for name, flags in entries:
                if not flags:
                    continue
                added.append(self.preset_manager.import_preset_from_file_data(name, flags))
                log(f"[+] Imported preset '{name}' from {base} ({len(flags)} flags)")
            if not added:
                return {'ok': False, 'error': 'No flags found in file'}
            return {'ok': True, 'preset': added[-1]}
        except Exception as e:
            log(f"[-] Preset import error: {e}", (255, 85, 85))
            return {'ok': False, 'error': str(e)}

    def import_preset_from_config(self, name, color):
        if not self.preset_manager or not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
        
        # Strip internal fields like _status, but keep binds
        clean_flags = []
        with self.flag_manager._lock:
            for f in self.flag_manager.user_flags:
                flag_data = {
                    'name': f['name'],
                    'value': f.get('value', ''),
                    'type': f.get('type', 'string'),
                    'enabled': f.get('enabled', True),
                }
                if 'bind' in f: flag_data['bind'] = f['bind']
                if 'unapply_bind' in f: flag_data['unapply_bind'] = f['unapply_bind']
                if 'cycle_states' in f: flag_data['cycle_states'] = f['cycle_states']
                clean_flags.append(flag_data)
        
        if not clean_flags:
            return {'ok': False, 'error': 'Current configuration is empty'}

        new_preset = self.preset_manager.add_preset(name, clean_flags, color)
        log(f"[+] Saved current configuration as preset '{name}'")
        return {'ok': True, 'preset': new_preset}

    def update_preset_from_config(self, preset_id):
        if not self.preset_manager or not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}

        clean_flags = []
        with self.flag_manager._lock:
            for f in self.flag_manager.user_flags:
                flag_data = {
                    'name': f['name'],
                    'value': f.get('value', ''),
                    'type': f.get('type', 'string'),
                    'enabled': f.get('enabled', True),
                }
                if 'bind' in f: flag_data['bind'] = f['bind']
                if 'unapply_bind' in f: flag_data['unapply_bind'] = f['unapply_bind']
                if 'cycle_states' in f: flag_data['cycle_states'] = f['cycle_states']
                clean_flags.append(flag_data)
        
        if not clean_flags:
            return {'ok': False, 'error': 'Current configuration is empty'}

        success = self.preset_manager.update_preset(preset_id, flags=clean_flags)
        if success:
            presets = self.preset_manager.get_presets()
            name = next((p['name'] for p in presets if p['id'] == preset_id), 'Unknown')
            log(f"[+] Updated preset '{name}' flags with current configuration")
            return {'ok': True}
        return {'ok': False, 'error': 'Preset not found'}

    # ─── Merge Preset (two-phase: analyze → apply) ───
    # The previous single-shot merge_preset silently skipped most overlaps.
    # The UI now drives a conflict-resolver picker between analyze and apply.

    _MERGE_FIELDS = ('value', 'type', 'enabled', 'bind', 'unapply_bind', 'cycle_states')

    @staticmethod
    def _normalize_flag_for_compare(f):
        """Project a flag into a comparable shape (drops runtime/internal keys)."""
        if not isinstance(f, dict):
            return {}
        out = {}
        for k in Api._MERGE_FIELDS:
            v = f.get(k)
            if k == 'cycle_states':
                # Treat None and [] as equivalent
                v = list(v) if isinstance(v, list) else []
            elif k == 'enabled':
                v = bool(v) if v is not None else True
            elif v is None:
                v = ''
            out[k] = v
        return out

    @classmethod
    def _flags_equal_ignoring_runtime(cls, a, b):
        return cls._normalize_flag_for_compare(a) == cls._normalize_flag_for_compare(b)

    @classmethod
    def _flag_diff_fields(cls, a, b):
        na, nb = cls._normalize_flag_for_compare(a), cls._normalize_flag_for_compare(b)
        return [k for k in cls._MERGE_FIELDS if na.get(k) != nb.get(k)]

    @staticmethod
    def _strip_runtime_fields(f):
        """Drop internal _* keys and preset-only metadata when copying into user_flags."""
        if not isinstance(f, dict):
            return {}
        out = {}
        for k, v in f.items():
            if not isinstance(k, str):
                continue
            if k.startswith('_'):
                continue
            if k in ('id', 'added_at', 'color'):
                continue
            out[k] = v
        return out

    def merge_preset_analyze(self, preset_id):
        """Read-only diff between a preset and the current flag set.

        Returns:
          {ok: True, preset_name, to_add: [flag], identical: [name], conflicts: [
            {name, current, preset, diff_fields}
          ]}
        """
        if not self.preset_manager or not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}

        preset = next((p for p in self.preset_manager.get_presets() if p.get('id') == preset_id), None)
        if not preset:
            return {'ok': False, 'error': 'Preset not found'}

        incoming_flags = preset.get('flags') or []
        to_add = []
        identical = []
        conflicts = []

        with self.flag_manager._lock:
            current_map = {f['name']: f for f in self.flag_manager.user_flags if isinstance(f, dict) and 'name' in f}

            for incoming in incoming_flags:
                if not isinstance(incoming, dict) or 'name' not in incoming:
                    continue
                name = incoming['name']
                clean = self._strip_runtime_fields(incoming)
                if name not in current_map:
                    to_add.append(clean)
                    continue
                current = current_map[name]
                if self._flags_equal_ignoring_runtime(current, clean):
                    identical.append(name)
                else:
                    conflicts.append({
                        'name': name,
                        'current': self._normalize_flag_for_compare(current),
                        'preset':  self._normalize_flag_for_compare(clean),
                        'diff_fields': self._flag_diff_fields(current, clean),
                    })

        return {
            'ok': True,
            'preset_name': preset.get('name', ''),
            'to_add': to_add,
            'identical': identical,
            'conflicts': conflicts,
        }

    def merge_preset_apply(self, preset_id, decisions=None):
        """Apply a merge given per-conflict decisions.

        decisions: {flagName: 'preset' | 'current'}; missing names default to 'current' (no-op).
        Returns {ok, added, replaced, kept, identical} or {ok: False, error}.
        """
        try:
            if not self.preset_manager or not self.flag_manager:
                return {'ok': False, 'error': 'Not ready'}

            preset = next((p for p in self.preset_manager.get_presets() if p.get('id') == preset_id), None)
            if not preset:
                return {'ok': False, 'error': 'Preset not found'}

            decisions = decisions if isinstance(decisions, dict) else {}
            incoming_flags = preset.get('flags') or []

            # Snapshot first so Ctrl+Z restores pre-merge state
            try:
                self.flag_manager.save_history_snapshot(
                    f"Before merge of '{preset.get('name', '?')}'",
                    self.settings.get('history_limit', 20),
                )
            except Exception as e:
                log(f"[!] merge: history snapshot skipped: {e}", (255, 200, 100))

            added = 0
            replaced = 0
            kept = 0
            identical = 0

            # IMPORTANT: only hold _lock while mutating user_flags in-memory.
            # Release it BEFORE calling save_user_flags(), which acquires the same
            # (non-reentrant) lock internally — otherwise the call deadlocks.
            with self.flag_manager._lock:
                current_by_name = {f['name']: f for f in self.flag_manager.user_flags if isinstance(f, dict) and 'name' in f}

                for incoming in incoming_flags:
                    if not isinstance(incoming, dict) or 'name' not in incoming:
                        continue
                    name = incoming['name']
                    clean = self._strip_runtime_fields(incoming)

                    if name not in current_by_name:
                        # Brand new — always add
                        new_flag = dict(clean)
                        new_flag.setdefault('value', '')
                        new_flag.setdefault('type', 'string')
                        new_flag.setdefault('enabled', True)
                        new_flag['original_value'] = get_default_value(name)
                        self.flag_manager.user_flags.append(new_flag)
                        added += 1
                        continue

                    current = current_by_name[name]
                    if self._flags_equal_ignoring_runtime(current, clean):
                        identical += 1
                        continue

                    choice = decisions.get(name, 'current')
                    if choice == 'preset':
                        # Overwrite the merge fields, keep runtime extras (original_value etc.)
                        for k in self._MERGE_FIELDS:
                            if k == 'cycle_states':
                                current[k] = list(clean.get(k) or [])
                            elif k == 'enabled':
                                current[k] = bool(clean.get(k, True))
                            elif k in clean:
                                current[k] = clean[k]
                            else:
                                current.pop(k, None)
                        replaced += 1
                    else:
                        kept += 1

            # Lock released — now safe to call save_user_flags() (it re-acquires _lock).
            self.flag_manager.save_user_flags()

            log(f"[+] Merge '{preset.get('name', '?')}': +{added} added, ~{replaced} replaced, ={kept} kept, ={identical} identical")
            if self.settings.get('auto_apply') and (added > 0 or replaced > 0):
                try:
                    self.inject()
                except AttributeError:
                    pass  # inject() not present in this build
                except Exception as e:
                    log(f"[!] auto-apply after merge failed: {e}", (255, 100, 100))

            return {'ok': True, 'added': added, 'replaced': replaced, 'kept': kept, 'identical': identical}
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            log(f"[-] merge_preset_apply crashed: {e}\n{tb}", (255, 85, 85))
            return {'ok': False, 'error': str(e)}

    def merge_preset(self, preset_id):
        """Backwards-compat shim: defaults every conflict to 'preset' (matches the
        user's 'use preset for all' intent). New UI calls analyze + apply directly.
        """
        analysis = self.merge_preset_analyze(preset_id)
        if not analysis.get('ok'):
            return analysis
        decisions = {c['name']: 'preset' for c in analysis.get('conflicts', [])}
        return self.merge_preset_apply(preset_id, decisions)

    def apply_preset(self, preset_id):
        if not self.preset_manager or not self.flag_manager:
            return {'ok': False, 'error': 'Not ready'}
            
        presets = self.preset_manager.get_presets()
        target = next((p for p in presets if p["id"] == preset_id), None)
        if not target:
            return {'ok': False, 'error': 'Preset not found'}
            
        self.flag_manager.save_history_snapshot(f"Before applying preset '{target['name']}'", self.settings.get('history_limit', 20))

        # Map the new preset's flags over. Ensure they have 'enabled': True set.
        new_user_flags = []
        for pf in target['flags']:
            nf = dict(pf)
            # Phase 2: Refresh types during application (Source of truth: Name)
            nf['type'] = infer_type_from_name(nf['name']) or nf.get('type', 'string')
            if 'enabled' not in nf:
                nf['enabled'] = True
            new_user_flags.append(nf)

        # A4: clean-slate switch — revert the OUTGOING preset's flags in live
        # memory first so two presets don't intercept each other. Pause the
        # watchdog around the swap so it can't re-enforce the old flags mid-switch.
        with self.flag_manager._lock:
            old_flags = list(self.flag_manager.user_flags)
        attached = bool(self.roblox_manager and self.roblox_manager.is_attached)

        self.flag_manager.pause_watchdog()
        try:
            if attached and old_flags:
                # Professional switch: don't kill-switch every old flag. Revert
                # ONLY the flags the new preset won't actively set (removed or
                # now-disabled); shared flags are overwritten in place by the
                # apply below, and untouched flags are left alone.
                to_revert = _preset_switch_revert_set(old_flags, new_user_flags)
                kept = len(old_flags) - len(to_revert)
                if to_revert:
                    reverted = self.flag_manager.revert_flags_in_memory(to_revert)
                    log(f"[*] Preset switch: kept {kept} shared flag(s), reverted "
                        f"{reverted}/{len(to_revert)} removed flag(s)")
                else:
                    log(f"[*] Preset switch: all {kept} previous flag(s) carried over "
                        f"— nothing to revert")

            with self.flag_manager._lock:
                self.flag_manager.user_flags = new_user_flags
            self.flag_manager.save_user_flags()

            log(f"[+] Applied preset '{target['name']}' ({len(new_user_flags)} flags)")

            if self.settings.get('auto_apply'):
                # inject() overwrites ClientAppSettings.json with exactly the new
                # set + writes live memory, so nothing carries over.
                self.inject()
            else:
                # Auto Apply OFF: live memory is already reverted above. Clear the
                # JSON too so the OLD preset can't come back on the next launch
                # (neither old nor new applies until the user manually Applies).
                try:
                    self.clear_clientapp_json()
                except Exception:
                    pass
        finally:
            self.flag_manager.resume_watchdog()
        return {'ok': True}

    def update_preset(self, preset_id, name, color):
        if not self.preset_manager: return False
        success = self.preset_manager.update_preset(preset_id, name, color)
        if success: log(f"[*] Updated preset {name}")
        return success

    def update_preset_flags(self, preset_id, flags):
        """A2: commit edited values + deletions from the preset editor."""
        if not self.preset_manager: return False
        if not isinstance(flags, list): return False
        success = self.preset_manager.update_preset_flags(preset_id, flags)
        if success: log(f"[*] Saved preset edits ({len(flags)} flags)")
        return success

    def delete_preset(self, preset_id):
        if not self.preset_manager: return False
        success = self.preset_manager.delete_preset(preset_id)
        if success: log(f"[-] Deleted preset")
        return success

    def reorder_presets(self, ids):
        if not self.preset_manager: return False
        return self.preset_manager.reorder_presets(ids)

    # ─── Status ───

    def get_status(self):
        """Return current connection status."""
        fm = self.flag_manager
        rm = self.roblox_manager
        needs_refresh = False
        if fm:
            # Check for scanner completion (removes startup question marks)
            if fm.offsets_loaded and not self._last_offsets_loaded_state:
                self._last_offsets_loaded_state = True
                needs_refresh = True
                log("[*] Scanner finished, updating UI with recognized flags", (100, 255, 100))

            # Check for manual application
            if fm.last_apply_time > self._last_apply_time:
                self._last_apply_time = fm.last_apply_time
                needs_refresh = True

        # One-shot refresh requested by the monitor loop (e.g. Roblox closed).
        if self._needs_ui_refresh:
            needs_refresh = True
            self._needs_ui_refresh = False
        return {
            'attached': bool(rm and rm.is_attached),
            'pid': (rm.pid or 0) if rm else 0,
            'flag_count': len(fm.user_flags) if fm else 0,
            'needs_refresh': needs_refresh,
            'maximized': getattr(self, '_maximized', False),
        }

    # ─── Logs ───

    def get_logs(self, since_index=0, since_tail_epoch=0):
        """Return new log entries since the given monotonic sequence number.

        Uses `get_logs_since` so the console keeps updating after the 1000-line
        ring buffer starts dropping old lines (previously froze 'after a while').

        Each entry may carry a `replace` flag: when true the entry supersedes
        the caller's previously-rendered last line (used for consecutive
        duplicate collapse — one line with an "xN" counter that updates in
        place, instead of the log flooding with repeated identical output).

        `since_tail_epoch` is the last tail-mutation counter the client saw;
        the response echoes the current value in `tail_epoch`. When the
        server has no new appends but the tail was mutated, the response
        returns just the mutated tail so the client updates its rendering.
        """
        logs_out = []
        new_logs, total, tail_epoch = get_logs_since(since_index,
                                                     since_tail_epoch)
        for entry in new_logs:
            # Backward compatibility: old entries were 2-tuples (msg, color).
            if len(entry) == 3:
                msg, color, replace = entry
            else:
                msg, color = entry
                replace = False
            logs_out.append({
                'msg': msg,
                'color': list(color) if color else None,
                'replace': bool(replace),
            })
        return {
            'logs': logs_out,
            'total': total,
            'tail_epoch': tail_epoch,
        }

    # ─── Window Controls ───

    def _get_hwnd(self):
        """Helper to find the true top-level HWND for the WebView2 window.

        pywebview 6.x exposes the WinForms window as ``window.native`` (the Form
        object); its HWND is ``native.Handle.ToInt32()``. Older builds used
        ``native_id``. Try both so this works across versions."""
        if not self._window:
            return None
        hwnd = None
        try:
            native = getattr(self._window, 'native', None)
            if native is not None and hasattr(native, 'Handle'):
                hwnd = native.Handle.ToInt32()
        except Exception:
            hwnd = None
        if not hwnd:
            hwnd = getattr(self._window, 'native_id', None)
        if not hwnd:
            return None
        # Safety: Ensure we have the top-level window
        try:
            parent = ctypes.windll.user32.GetAncestor(hwnd, 2)  # GA_ROOT
            return parent if parent else hwnd
        except Exception:
            return hwnd

    def minimize_window(self):
        if self._window:
            self._window.minimize()

    def toggle_maximize(self):
        """Toggle between maximized and normal window state.

        Uses work-area sizing instead of true OS maximize so the Windows
        taskbar stays visible (frameless windows otherwise cover it)."""
        if self._window:
            try:
                is_max = getattr(self, '_maximized', False)
                if not is_max:
                    # Save current geometry for restore
                    try:
                        self._pre_max_rect = (
                            self._window.x, self._window.y,
                            self._window.width, self._window.height,
                        )
                    except Exception:
                        self._pre_max_rect = None

                    # Get work area (screen minus taskbar) via Win32
                    try:
                        import ctypes.wintypes
                        rect = ctypes.wintypes.RECT()
                        ctypes.windll.user32.SystemParametersInfoW(
                            0x0030, 0, ctypes.byref(rect), 0  # SPI_GETWORKAREA
                        )
                        wa_x, wa_y = rect.left, rect.top
                        wa_w = rect.right - rect.left
                        wa_h = rect.bottom - rect.top
                    except Exception:
                        wa_x, wa_y, wa_w, wa_h = 0, 0, 1920, 1040

                    self._window.move(wa_x, wa_y)
                    self._window.resize(wa_w, wa_h)
                    self._maximized = True
                else:
                    # Restore saved geometry or fall back to settings
                    pre = getattr(self, '_pre_max_rect', None)
                    if pre:
                        self._window.move(pre[0], pre[1])
                        self._window.resize(pre[2], pre[3])
                    else:
                        w = self.settings.get('window_width', 1380)
                        h = self.settings.get('window_height', 780)
                        self._window.resize(w, h)
                    self._maximized = False

                self.settings['window_maximized'] = self._maximized
                Config.save_settings(self.settings)

                return self._maximized
            except Exception as e:
                log(f"[!] Maximize error: {e}", (255, 100, 100))
        return False

    def start_drag(self):
        """Invoke native Win32 window dragging."""
        hwnd = self._get_hwnd()
        if hwnd:
            try:
                ctypes.windll.user32.ReleaseCapture()
                # 0x0112 = WM_SYSCOMMAND, 0xF012 = SC_MOVE + 2 (Drag)
                ctypes.windll.user32.PostMessageW(hwnd, 0x0112, 0xF012, 0)
            except Exception as e:
                log(f"[!] Drag error: {e}", (255, 100, 100))

    def start_resize(self, direction):
        """Invoke native Win32 window resizing."""
        hwnd = self._get_hwnd()
        if hwnd:
            try:
                # 0x0112 = WM_SYSCOMMAND, 0xF000 = SC_SIZE
                # SC_SIZE + direction (1=L, 2=R, 3=T, 4=TL, 5=TR, 6=B, 7=BL, 8=BR)
                ctypes.windll.user32.ReleaseCapture()
                ctypes.windll.user32.PostMessageW(hwnd, 0x0112, 0xF000 | direction, 0)
            except Exception as e:
                log(f"[!] Resize error: {e}", (255, 100, 100))

    def get_window_bounds(self):
        """Return the current window bounds for JS-based resizing fallback."""
        if self._window:
            try:
                # pywebview usually has width and height attributes
                return {
                    'width': self._window.width,
                    'height': self._window.height,
                    'x': getattr(self._window, 'x', 0),
                    'y': getattr(self._window, 'y', 0)
                }
            except Exception:
                pass
        return {'width': 1050, 'height': 780, 'x': 0, 'y': 0}

    def resize_window(self, width, height, anchor_east=False, anchor_south=False):
        """Resize the window from the frontend, anchoring the opposite edge.

        WebView2 intercepts the WndProc messages the native SC_SIZE/SetWindowPos
        resize relies on, so pywebview's own resize(fix_point=...) is the
        reliable path for frameless edge-resizing. anchor_east keeps the RIGHT
        edge fixed (when dragging the left edge); anchor_south keeps the BOTTOM
        edge fixed (when dragging the top edge)."""
        if not self._window:
            return
        w = max(800, int(width))
        h = max(600, int(height))
        try:
            from webview.window import FixPoint
            horiz = FixPoint.EAST if anchor_east else FixPoint.WEST
            vert = FixPoint.SOUTH if anchor_south else FixPoint.NORTH
            self._window.resize(w, h, fix_point=horiz | vert)
        except TypeError:
            # Older pywebview without fix_point support.
            self._window.resize(w, h)
        except Exception:
            pass

    def get_window_rect(self):
        """Return the true physical-pixel window rect (GetWindowRect).

        pywebview's own anchored resize() does NOT apply the DPI scale
        factor (winforms.py resize() vs move()), so on any non-100%
        display every left/top edge resize mis-positions the window and
        it "walks". We drive resizing from raw Win32 coordinates instead,
        which are unit-consistent at any scale."""
        hwnd = self._get_hwnd()
        if hwnd:
            try:
                rect = wintypes.RECT()
                ok = ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
                if not ok:
                    log(f"[!] GetWindowRect failed (hwnd={hwnd})", (255, 100, 100))
                    return None
                return {
                    'left': rect.left,
                    'top': rect.top,
                    'right': rect.right,
                    'bottom': rect.bottom,
                }
            except Exception as e:
                log(f"[!] get_window_rect error: {e}", (255, 100, 100))
        else:
            log("[!] get_window_rect: no hwnd", (255, 100, 100))
        return None

    def set_window_rect(self, x, y, width, height):
        """Apply an absolute physical-pixel window rect in one SetWindowPos.

        JS computes the target rect from the start rect (captured once at
        mousedown) plus the cursor delta, so there is no per-call
        re-anchoring and therefore no drift. Clamping at the minimum size
        produces a constant edge position, so the window holds still
        instead of translating across the screen."""
        hwnd = self._get_hwnd()
        if not hwnd:
            log("[!] set_window_rect: no hwnd", (255, 100, 100))
            return
        try:
            w = max(1, int(width))
            h = max(1, int(height))
            # Mirror pywebview's own working SetWindowPos call (winforms.py):
            # no strict argtypes, hwndInsertAfter=None. Flags keep z-order and
            # focus untouched while still repositioning + resizing.
            # SWP_NOZORDER(0x4) | SWP_NOACTIVATE(0x10) | SWP_SHOWWINDOW(0x40)
            ctypes.windll.user32.SetWindowPos(
                int(hwnd), None, int(x), int(y), w, h, 0x0054
            )
        except Exception as e:
            log(f"[!] set_window_rect error: {e}", (255, 100, 100))


    def save_ui_layout(self, layout):
        """Save the UI layout (sidebar, console) to settings."""
        if not layout:
            return
        
        try:
            self.settings['sidebar_width'] = layout.get('sidebarWidth', 240)
            self.settings['console_height'] = layout.get('consoleHeight', 180)
            self.settings['sidebar_collapsed'] = layout.get('isSidebarCollapsed', False)
            # We don't save to disk on every resize to keep it snappy.
            # State will be persisted on exit/move.
        except Exception as e:
            log(f"[!] Error updating UI layout state: {e}", (255, 100, 100))

    def save_window_state(self):
        """Save the current window geometry to settings."""
        if not self._window:
            return
        
        try:
            # Update maximized status
            is_max = getattr(self, '_maximized', False)
            self.settings['window_maximized'] = is_max
            
            # ONLY save dimensions if NOT maximized
            if not is_max:
                self.settings['window_width'] = self._window.width
                self.settings['window_height'] = self._window.height
            
            Config.save_settings(self.settings)
        except Exception as e:
            log(f"[!] Error saving window state: {e}", (255, 100, 100))

    def close_window(self):
        """Handle window close request from UI."""
        if self._window:
            # Check the setting from our loaded config
            if self.settings.get('close_to_tray', False):
                # Save state before hiding
                self.save_window_state()
                # Hide to tray via MainWindow instead of destroying
                if hasattr(self, '_app'):
                    self._app.hide_window()
                else:
                    self._window.hide()
                log("[*] Application hidden to system tray", (180, 180, 200))
            else:
                self.exit_app()

    def exit_app(self):
        """Full application exit (from UI or Tray)."""
        log("[*] Closing application...", (255, 100, 100))
        self.save_window_state()
        if self._should_wipe_clientapp():
            try:
                self.clear_clientapp_json()
            except Exception:
                pass
        if hasattr(self, '_app'):
            self._app.exit_app()
        elif self._window:
            self._window.destroy()

    # ─── Background Monitor ───

    def _auto_unlock_fps(self):
        """On startup, apply OR undo the file-based FPS unlock per the setting.
        ON (default) = FramerateCap=9999 + read-only. OFF = release the lock so
        the user's own FPS flags can take effect. Best-effort and quiet."""
        try:
            from src.core import fps_unlocker
            if self.settings.get('fps_unlocker_enabled', True):
                changed, msg = fps_unlocker.unlock_fps()
                if changed:
                    log(f"[*] FPS unlocked ({msg})", (150, 180, 150))
            else:
                changed, msg = fps_unlocker.restore_fps()
                if changed:
                    log(f"[*] FPS Unlocker off — {msg}", (150, 180, 150))
        except Exception:
            pass

    def set_fps_unlocker(self, enabled):
        """Toggle the FPS unlocker. Saves the setting, applies/undoes the file
        lock immediately, and refreshes the editor so FPS-flag badges update."""
        en = bool(enabled)
        self.settings['fps_unlocker_enabled'] = en
        Config.save_settings(self.settings)
        try:
            from src.core import fps_unlocker
            changed, msg = fps_unlocker.unlock_fps() if en else fps_unlocker.restore_fps()
            log(f"[*] FPS Unlocker {'ON' if en else 'OFF'} ({msg})", (150, 180, 150))
        except Exception:
            pass
        if self._window:
            try:
                self._window.evaluate_js(
                    "if (typeof refreshConfig === 'function') refreshConfig();")
            except Exception:
                pass
        return en

    def _should_wipe_clientapp(self):
        """True when leftover ClientAppSettings.json should be emptied.

        Auto Apply ON keeps the file so the next Play/shortcut boots with flags
        already on disk. Set KEEP_JSON_WHEN_AUTO_APPLY to False to restore
        wipe-on-close / wipe-on-FFM-exit.
        """
        if not self.settings.get('auto_clear_json', True):
            return False
        if KEEP_JSON_WHEN_AUTO_APPLY and self.settings.get('auto_apply', False):
            return False
        if RobloxManager.startup_write_in_progress():
            return False
        return True

    def _auto_apply_skip_json(self):
        """Skip a second JSON write when Play/Join (or a prior Apply) already
        staged ClientAppSettings.json."""
        try:
            if RobloxManager.startup_write_in_progress():
                return True
            return bool(RobloxManager.clientapp_json_has_flags())
        except Exception:
            return False

    def _monitor_poll_seconds(self, pid, auto_on):
        """Fast poll while hunting for a new Roblox PID; slow once attached."""
        if not pid:
            return MONITOR_POLL_FAST
        if auto_on and pid not in self.processed_pids:
            return MONITOR_POLL_FAST
        return MONITOR_POLL_SLOW

    def _reconcile_idle_clear(self):
        """Enforce the rule: auto-apply OFF + Roblox not running ⇒ no flags left
        on disk. Wipes every ClientAppSettings.json (per-version + legacy global)
        the moment we're idle, so a closed Roblox never carries staged overrides
        from a manual Apply, a previous session, or a crash.

        Safe by construction: FFM only pre-stages flags to disk while auto-apply
        is ON (except a short Play-handler write window), so clearing when it's
        OFF can't undermine the cold/website-launch path. No-ops (no disk write)
        when already clean, when auto-apply is ON, when a Play write is in
        progress, when the user disabled auto-clear, or when Roblox is open."""
        try:
            if not self.roblox_manager or not self.flag_manager:
                return
            if not self._should_wipe_clientapp():
                return
            if self.roblox_manager.find_roblox_process():
                return  # Roblox is open — leave its live flags alone
            if RobloxManager.clientapp_json_has_flags():
                log("[*] Idle (auto-apply off, Roblox closed) — clearing leftover flags", (180, 200, 180))
                self.clear_clientapp_json()
        except Exception:
            pass

    def _monitor_loop(self):
        """Background thread: monitor Roblox process (Auto Apply)."""
        while True:
            try:
                if not self.roblox_manager or not self.flag_manager:
                    time.sleep(5)
                    continue

                # We call find_roblox_process manually to avoid unwanted side effects of attach() if we aren't ready
                pid = self.roblox_manager.find_roblox_process()
                
                if pid:
                    delay = int(self.settings.get('scheduled_apply_delay', 0) or 0)
                    auto_on = self.settings.get('auto_apply', False)
                    if self._clean_read_in_progress():
                        auto_on = False
                    new_pid = pid not in self.processed_pids
                    # Defense-in-depth: with auto-apply OFF and a NEW Roblox
                    # PID, verify ClientAppSettings.json is empty. If it
                    # isn't, a stale write from a prior session or a race with
                    # the startup reconciler let Roblox read it — that's the
                    # "auto-apply off but flags still applied on first launch"
                    # bug. We can't unring the bell for this PID (Roblox
                    # already read the file), but clearing NOW keeps every
                    # subsequent launch clean, and the log line makes the
                    # cause visible in the console.
                    if not auto_on and new_pid and self.settings.get('auto_clear_json', True):
                        try:
                            from src.core.roblox_manager import RobloxManager as _RM
                            if _RM.startup_write_in_progress():
                                pass  # Play handler write still in TTL; leave JSON
                            elif _RM.clientapp_json_has_flags():
                                log(f"[!] Auto-apply is OFF but ClientAppSettings.json wasn't clean when Roblox launched (PID {pid}) — some flags may have applied on this launch. Clearing to keep subsequent launches clean.", (255, 200, 100))
                                self.clear_clientapp_json()
                        except Exception:
                            pass
                    # If Auto Apply is on, and this is a new pid we haven't processed
                    if auto_on and new_pid and self.flag_manager.offsets_loaded:
                        self.processed_pids.add(pid)
                        # We must attach first so inject() knows it's ready
                        if self.roblox_manager.attach():
                            if delay > 0:
                                # Scheduled Apply: defer a memory-only injection.
                                self._scheduled_due[pid] = time.time() + delay
                                log(f"[*] Scheduled Apply: waiting {delay}s before injecting (PID {pid})...", (100, 255, 255))
                            else:
                                # A new Roblox launch overrides the paused
                                # state (per Automatic Launch semantics). If
                                # flags are paused, resume through the same
                                # restore path a manual Apply would use — the
                                # thread it spawns handles re-enable + inject.
                                if self.settings.get('killswitch_active', False):
                                    log(f"[*] Auto Apply: New Roblox detected (PID {pid}), flags were paused — resuming and applying...", (100, 200, 255))
                                    self.restore_flags()
                                else:
                                    log(f"[*] Auto Apply: New Roblox detected (PID {pid}), applying flags...", (100, 255, 255))
                                    # First auto-apply for this launch -> play sound.
                                    # Skip JSON when Play/Join already staged the file.
                                    self.inject(
                                        skip_json=self._auto_apply_skip_json(),
                                        play_sound=True,
                                    )
                    elif auto_on and new_pid and not self.flag_manager.offsets_loaded:
                        # Roblox is already running but our offsets are still
                        # loading (typical when FFM opens AFTER a Play-through-
                        # browser launch, or after Roblox was started while FFM
                        # was closed). DO NOT mark this pid as processed — if we
                        # did, we'd never come back to apply flags once offsets
                        # finish loading. Just attach and let the next tick
                        # retry. Log once so the user can see we're waiting.
                        if not getattr(self, '_awaiting_offsets_pid', None) == pid:
                            self._awaiting_offsets_pid = pid
                            log(f"[*] Auto Apply: Roblox detected (PID {pid}) — waiting for flag definitions to finish loading...", (100, 200, 255))
                        self.roblox_manager.attach()
                    else:
                        # Even with auto-apply OFF, mark this pid as processed
                        # so we don't repeat the diagnostic check every tick.
                        if new_pid:
                            self.processed_pids.add(pid)
                        # Just attach to update status, and background-heal offsets
                        if self.roblox_manager.attach() and new_pid and not self._clean_read_in_progress():
                            if self.settings.get('auto_self_heal_offsets', True):
                                threading.Thread(
                                    target=self._maybe_self_heal_offsets,
                                    args=(pid,),
                                    daemon=True,
                                ).start()
                    # Fire any due scheduled injection for the still-running pid.
                    if pid in self._scheduled_due and time.time() >= self._scheduled_due[pid]:
                        del self._scheduled_due[pid]
                        if self.roblox_manager.is_attached:
                            if self.settings.get('killswitch_active', False):
                                log(f"[*] Scheduled Apply: firing (PID {pid}) — flags were paused, resuming...", (100, 200, 255))
                                self.restore_flags()
                            else:
                                log(f"[*] Scheduled Apply: injecting now (PID {pid})", (100, 255, 255))
                                # First (scheduled) auto-apply for this launch -> play sound.
                                self.inject(skip_json=True, play_sound=True)
                    self._last_seen_roblox_pid = pid
                else:
                    # One-shot Roblox-exit transition: only fire the clear when
                    # we go from "saw a pid last tick" -> "no pid this tick".
                    just_exited = self._last_seen_roblox_pid is not None
                    self.roblox_manager.reset()
                    self.flag_manager.flags_applied = False
                    # Clear statuses
                    cleared_any = False
                    with self.flag_manager._lock:
                        for f in self.flag_manager.user_flags:
                            if f.get('_status'):
                                f['_status'] = None
                                cleared_any = True
                    # Tell the UI to re-render so green LIVE dots don't linger
                    # after Roblox closes.
                    if cleared_any or just_exited:
                        self._needs_ui_refresh = True
                    # Clean up old PIDs to prevent unbounded growth
                    self.processed_pids.clear()
                    self._scheduled_due.clear()
                    self._last_seen_roblox_pid = None
                    self._awaiting_offsets_pid = None
                    # Roblox is gone, so a clean read can no longer happen on
                    # this launch. Without this, launching clean and never
                    # pressing scan leaves the watchdog paused for good.
                    if just_exited:
                        self._end_clean_read()
                    if just_exited and self._should_wipe_clientapp():
                        log("[*] Roblox closed — clearing ClientAppSettings.json", (180, 200, 180))
                        try:
                            self.clear_clientapp_json()
                        except Exception:
                            pass
                    elif just_exited and self.settings.get('auto_apply', False):
                        log("[*] Roblox closed — leaving ClientAppSettings.json (Auto Apply on)",
                            (180, 200, 180))
                    if just_exited and getattr(self, '_deferred_update_pending', False):
                        self._deferred_update_pending = False
                        self.trigger_startup_sync()
                    # Idle enforcement: with auto-apply OFF and Roblox closed,
                    # no flags should ever sit on disk — wipe leftovers from a
                    # manual Apply, a prior session, or a crash (not just the
                    # exit transition above). Cheap: only writes when dirty.
                    self._reconcile_idle_clear()
            except Exception as e:
                log(f"[!] Monitor error: {e}", (255, 100, 100))
                time.sleep(5)  # Back off on error
                continue
            time.sleep(self._monitor_poll_seconds(
                pid, self.settings.get('auto_apply', False)))
