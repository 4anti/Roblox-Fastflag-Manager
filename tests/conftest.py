"""Per-test isolation for the whole suite.

A test's result must not depend on which tests ran before it, nor on what is
in the developer's own ~/.FFlagManager. Two things in this repo broke that:

1. Several files deliberately drive the module-level counters and the
   fire-once latches in src/ (tests/test_rot_vectors.py,
   tests/test_e2e_tamper.py, tests/test_shard_s*.py) and reset them in setUp
   but not afterwards, so whatever the last test of such a file leaves behind
   is inherited by every file collected after it. The visible symptom was
   tests/test_search_cache_invalidation.py failing roughly one run in three:
   the checksum bookkeeping in src/utils/helpers.py read non-clean, and
   Api._refresh_search_cache then declined to rebuild the cache.

2. The user data stores are module-level paths resolved at import, so a few
   tests read -- and wrote -- the real ~/.FFlagManager. That made results
   depend on the developer's own settings.json and offsets cache.

This fixture brackets every test with the reset helpers that already exist in
src/ and points every store at a temp directory. No production file changes.

The store modules are imported here so the redirect lands even when nothing
else imports them (downloader reaches hashcache lazily, mid-test). The rest
are reached through sys.modules: they need the native GUI deps stubbed first,
they only own fire-once flags, and a module nothing imported cannot have
leaked anything.
"""

import sys
import threading
from collections import deque

import pytest

from src.core import flag_defaults, offset_discovery, offset_loader
from src.core.version_changer import deployment, fastpath, hashcache
from src.utils import config, helpers, logger

# Building a Logger the normal way makes the real ~/.FFlagManager/logs, points
# logging at the real 15 MB log file and starts a 30-second background ticker
# that drives the same counters this fixture resets -- a thread no per-test
# fixture can bracket. src/ reaches the logger through get_instance(), so
# seeding the singleton with a bare instance (the shape tests/test_logger_dedup
# .py already uses) keeps every log() call working and never runs __init__.
logger._shard_s6_start_thread = lambda: None


def _detached_logger():
    lg = logger.Logger.__new__(logger.Logger)
    lg.console_log = deque(maxlen=1000)
    lg._total = 0
    lg._last_core = None
    lg._repeat_count = 1
    lg._tail_epoch = 0
    lg.lock = threading.Lock()
    return lg

# module -> (reset helper for its fire-once flag, its pinned-hash attribute).
# No helper covers the pinned hashes, so the fixture clears them itself.
_LATCHES = {
    'src.gui.main_window': ('_shard_s2_reset', '_SHARD_S2_EXPECTED'),
    'src.core.preset_manager': ('_shard_s4_reset', '_SHARD_S4_EXPECTED'),
    'src.gui.api': ('_shard_s5_reset', '_SHARD_S5_EXPECTED'),
    'src.utils.logger': ('_shard_s6_reset', '_SHARD_S6_EXPECTED'),
    'src.core.flag_manager': ('_shard_s7_reset', '_SHARD_S7_EXPECTED'),
}

# Captured at import, i.e. before any test module has had a chance to
# reassign them. The sibling paths are frozen against the original APP_DIR,
# so restoring APP_DIR alone would leave a split store behind.
_CONFIG_PATHS = {
    name: getattr(config.Config, name)
    for name in ('APP_DIR', 'SETTINGS_FILE', 'USER_FLAGS_FILE',
                 'PRESETS_FILE', 'HISTORY_FILE', 'LAST_VERSION_FILE',
                 'FFLAGS_FILE', 'KNOWN_FLAGS_FILE')
}


def _reset_shared_state():
    helpers._rot_reset()
    helpers._shard_s1_reset()
    helpers._SHARD_S1_EXPECTED = None
    helpers._persistence_observer_reset()
    config._hmac_watchdog_reset()

    for name, original in _CONFIG_PATHS.items():
        setattr(config.Config, name, original)

    for mod_name, (reset, pinned) in _LATCHES.items():
        mod = sys.modules.get(mod_name)
        if mod is not None:
            getattr(mod, reset)()
            setattr(mod, pinned, None)

    # Session caches whose own reset helper covers every global they own.
    offset_loader.reset_cache()
    flag_defaults.reset_cache()
    deployment._cache_reset()  # pins a guid for 300s -- longer than a suite run
    hashcache._cache = None  # lazy mirror, no reset helper exists
    logger.Logger._instance = _detached_logger()


def _point_stores_at(store, monkeypatch):
    """Send every user-data store into `store` for the duration of one test.

    Everything goes through monkeypatch, including the Config paths. Plain
    assignment here would lose a race at teardown: monkeypatch is a dependency
    of the fixture below, so pytest finalizes it LAST, and a test that patched
    Config.APP_DIR itself would have recorded this temp path as the original
    and reinstalled it after the restore had already run -- leaving APP_DIR
    pointing at a deleted temp dir while its siblings pointed at the real
    store. Recording through the same monkeypatch keeps one undo order.
    """
    monkeypatch.setattr(config.Config, 'APP_DIR', store)
    for name, original in _CONFIG_PATHS.items():
        if name != 'APP_DIR':
            monkeypatch.setattr(config.Config, name, store / original.name)

    # These are resolved at import from user_data_dir(), so no reset can move
    # them -- they have to be replaced. A test that patches one itself nests
    # on top of this.
    monkeypatch.setattr(helpers, '_persistence_flag_path',
                        lambda: store / 'logs' / '.log_state')
    monkeypatch.setattr(offset_loader, 'CACHE_PATH',
                        str(store / 'offsets_cache.json'))
    monkeypatch.setattr(flag_defaults, 'store_path',
                        lambda: str(store / 'flag_defaults.json'))
    monkeypatch.setattr(hashcache, 'PATH',
                        str(store / 'download_hashcache.json'))
    monkeypatch.setattr(fastpath, 'PATH', str(store / 'join_fastpath.json'))
    monkeypatch.setattr(offset_discovery, '_probes_file',
                        lambda: str(store / 'probes.json'))
    monkeypatch.setattr(offset_discovery, '_learned_types_file',
                        lambda: str(store / 'type_samples.json'))


@pytest.fixture(autouse=True)
def clean_shared_state(tmp_path, monkeypatch):
    # Before: every test starts from the clean baseline and an empty store.
    # After: the last test of a file (or of a -k subset) cannot leak either.
    _reset_shared_state()
    _point_stores_at(tmp_path / 'userdata', monkeypatch)
    # A blocked join pops a real MessageBox, which would hang the run.
    from src.core import bootstrap_launch
    monkeypatch.setattr(bootstrap_launch, '_notify_launch_blocked', lambda: None)
    yield
    _reset_shared_state()
