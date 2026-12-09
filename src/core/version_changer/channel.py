"""Manage the active Roblox player deployment channel around launches.

RobloxPlayerBeta.exe reads
HKCU\\SOFTWARE\\ROBLOX Corporation\\Environments\\RobloxPlayer\\Channel
value ``www.roblox.com``. An empty string means production (Froststrap
writes the same). Custom channels (e.g. ``zlive``, ``znext``) write the
normalized channel name, and join URIs carrying ``channel:<name>`` are
rewritten to match the configured channel.
"""
from __future__ import annotations

import re
from typing import Optional

from src.utils.logger import log

try:
    import winreg
except ImportError:  # pragma: no cover - Windows-only
    winreg = None

_PLAYER_CHANNEL_KEY = r"SOFTWARE\ROBLOX Corporation\Environments\RobloxPlayer\Channel"
_PLAYER_CHANNEL_VALUE = "www.roblox.com"
_RX_CHANNEL_TOKEN = re.compile(r"channel:[a-zA-Z0-9\-_]+", re.IGNORECASE)
_RX_VALID_CHANNEL = re.compile(r"^[a-z0-9][a-z0-9\-_.]{0,63}$")

CHANNEL_PRESETS = ("production", "zlive", "znext", "zcanary")


def normalize_channel(name: Optional[str]) -> str:
    """Normalize a channel name ('', 'live', 'production', invalid -> 'production')."""
    raw = str(name or "").strip().lower()
    if not raw or raw in ("production", "live", "default"):
        return "production"
    if _RX_VALID_CHANNEL.match(raw):
        return raw
    return "production"


def read_player_channel() -> str:
    """Return the current channel stored in the Roblox HKCU registry key."""
    if winreg is None:
        return "production"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PLAYER_CHANNEL_KEY) as key:
            val, _ = winreg.QueryValueEx(key, _PLAYER_CHANNEL_VALUE)
            return normalize_channel(val)
    except Exception:
        return "production"


def get_configured_channel() -> str:
    """Return the user's configured Roblox channel from Config (default 'production')."""
    try:
        from src.utils.config import Config
        cfg = Config.load_settings()
        ch = cfg.get("roblox_channel")
        if ch:
            return normalize_channel(ch)
    except Exception:
        pass
    return "production"


def rewrite_launch_args_channel(args: Optional[str],
                                channel_name: Optional[str] = None) -> Optional[str]:
    """Replace any ``channel:<token>`` in a join URI / cmdline with the target channel."""
    if not args:
        return args
    target = normalize_channel(channel_name or get_configured_channel())
    return _RX_CHANNEL_TOKEN.sub(f"channel:{target}", args)


def pin_production_channel() -> bool:
    """Write the empty production channel value. Best-effort; never raises."""
    try:
        _write_player_channel("")
        return True
    except Exception as exc:
        log(f"[!] Production channel pin skipped: {exc}", (255, 200, 100))
        return False


def pin_configured_channel(channel_name: Optional[str] = None) -> bool:
    """Pin HKCU Roblox channel to `channel_name` or the configured setting."""
    target = normalize_channel(channel_name or get_configured_channel())
    if target == "production":
        return pin_production_channel()
    try:
        _write_player_channel(target)
        return True
    except Exception as exc:
        log(f"[!] Channel pin ({target}) skipped: {exc}", (255, 200, 100))
        return False


def _write_player_channel(value: str) -> None:
    if winreg is None:
        raise RuntimeError("winreg unavailable")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _PLAYER_CHANNEL_KEY) as key:
        winreg.SetValueEx(key, _PLAYER_CHANNEL_VALUE, 0, winreg.REG_SZ, value)
