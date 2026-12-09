"""Store of the values flags held when they were read out of the client.

EDUCATIONAL PURPOSES ONLY.
This module exists for educational and research purposes only.

Reverting a flag needs to know what it was before FFM touched it. Without this
store the only answer available is `helpers.get_default_value`, which guesses
from the name prefix ('false' for a bool, '0' for an int) and is wrong for
every flag Roblox ships with a non-zero value.

Reading the live process at revert time is not an option either: by then FFM
has usually already written the flag, so memory holds FFM's value rather than
Roblox's. The values are therefore captured once, while the client is still
untouched, and kept here.

Keyed by the cleaned flag name, which is the same key `flag_offsets` and the
user's own flag list use, so a lookup needs no translation.
"""

from __future__ import annotations

import json
import os
from typing import Optional

from src.utils.logger import log
from src.utils.paths import user_data_dir


# 2: everything a v1 store holds was read without a type -- bools, floats and
# strings were all recorded as a raw 4-byte int. The values cannot be repaired
# after the fact, so a v1 file is dropped and re-read from the client.
SCHEMA_VERSION = 2

_cache: Optional[dict] = None


def store_path() -> str:
    return os.path.join(user_data_dir(), "flag_defaults.json")


def _load() -> dict:
    global _cache
    if _cache is not None:
        return _cache
    path = store_path()
    if not os.path.isfile(path):
        _cache = {"build_version": "", "values": {}}
        return _cache
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        values = data.get("values")
        if not isinstance(values, dict):
            raise ValueError("values is not an object")
        if int(data.get("schema_version") or 0) < SCHEMA_VERSION:
            log("[discovery] stored default values are from an older format "
                "and were read without flag types; discarding them",
                (255, 200, 100))
            _cache = {"build_version": "", "values": {}}
            return _cache
        _cache = {
            "build_version": str(data.get("build_version") or ""),
            "values": values,
        }
    except Exception as e:
        log(f"[discovery] default-value store unreadable ({type(e).__name__})",
            (255, 200, 100))
        _cache = {"build_version": "", "values": {}}
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None


def build_version() -> str:
    return _load()["build_version"]


def count() -> int:
    return len(_load()["values"])


def get(clean_name: str):
    """The stored value for a flag, or None when it was never captured."""
    return _load()["values"].get(clean_name)


def save_from_flags(flag_offsets: dict, build: str) -> int:
    """Persist every value present in `flag_offsets`. Returns how many.

    Merges rather than replaces while the build is unchanged, so reading a
    subset twice does not throw away what was captured the first time. A new
    build starts over, because the old values describe a different client.
    """
    values = {clean: info["value"]
              for clean, info in flag_offsets.items() if "value" in info}
    if not values:
        return 0

    current = _load()
    merged = dict(current["values"]) if current["build_version"] == build else {}
    merged.update(values)

    payload = {
        "schema_version": SCHEMA_VERSION,
        "build_version": build or "",
        "values": merged,
    }
    path = store_path()
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, path)
    except OSError as e:
        log(f"[discovery] could not save default values ({type(e).__name__})",
            (255, 200, 100))
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return 0

    global _cache
    _cache = {"build_version": payload["build_version"], "values": merged}
    log(f"[discovery] saved {len(merged)} default values for {build or 'unknown'}",
        (100, 255, 200))
    return len(merged)
