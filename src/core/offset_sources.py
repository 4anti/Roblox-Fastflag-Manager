"""Local offset sources (disk cache, live discovery, and bundled baseline catalog).

External third-party offset APIs are removed: live memory discovery in
``offset_discovery`` produces per-build offsets directly from the local
Roblox client. The bundled ``FFlags_baseline.hpp`` is used strictly for
offline flag names and types before a local dump exists — never for live
memory addresses.
"""

from __future__ import annotations

import os
from typing import Optional

from src.utils.logger import log
from src.utils.paths import resource_path


# Source IDs (telemetry and UI status in offset_loader)
SRC_LIVE_DISCOVERY = "live_discovery"
SRC_DISK_CACHE = "disk_cache"
SRC_OLDER_DUMP = "older_dump"
SRC_BUNDLED = "bundled_baseline"

# Bundled baseline (shipped inside _MEIPASS via PyInstaller --add-data=src/data)
BUNDLED_BASELINE_PATH = resource_path(os.path.join("src", "data", "FFlags_baseline.hpp"))

# Safety limit on baseline reads
MAX_BYTES = 16 * 1024 * 1024


def read_bundled_baseline() -> Optional[bytes]:
    """Read the bundled FFlags_baseline.hpp shipped inside the app.

    Used strictly as an offline known-names/types catalog before the user's
    first local memory dump completes.
    """
    try:
        if not os.path.isfile(BUNDLED_BASELINE_PATH):
            return None
        with open(BUNDLED_BASELINE_PATH, "rb") as f:
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            log(f"[!] bundled baseline: exceeds {MAX_BYTES}B cap", (255, 100, 100))
            return None
        return data
    except Exception as e:
        log(f"[!] bundled baseline read failed: {type(e).__name__}", (255, 200, 100))
        return None
