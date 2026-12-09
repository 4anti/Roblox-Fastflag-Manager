"""The autouse fixture in conftest.py is itself load-bearing, so it gets tests.

A test's result must not depend on which tests ran before it. Before the
fixture existed, tests/test_search_cache_invalidation.py failed roughly half
of all full-suite runs purely because earlier files left module counters
non-clean. These tests fail if that protection is ever removed or narrowed.
"""

import threading

from src.core import flag_defaults, offset_discovery, offset_loader
from src.core.version_changer import deployment, fastpath, hashcache
from src.utils import config, helpers, logger

REAL_STORE = ".FFlagManager"


def test_every_test_starts_with_clean_counters():
    # Assert: this is the exact predicate the search-cache flake turned on.
    assert helpers._rot_is_dirty() is False


def test_a_test_may_dirty_the_counters():
    # Arrange / Act: stand in for tests/test_rot_vectors.py and friends, which
    # reset in setUp and leave the counters dirty behind them.
    helpers._rot_subtract(347)

    # Assert
    assert helpers._rot_is_dirty() is True


def test_the_next_test_does_not_inherit_that():
    """Runs immediately after the test above, in file order.

    This is the regression: without the fixture this assertion fails, and so
    does every later test that consults the same predicate.
    """
    # Assert
    assert helpers._rot_is_dirty() is False


def test_no_user_data_store_points_at_the_real_directory(tmp_path):
    # Arrange: every path the suite could write through.
    paths = [
        str(config.Config.APP_DIR),
        str(config.Config.SETTINGS_FILE),
        str(config.Config.USER_FLAGS_FILE),
        str(config.Config.PRESETS_FILE),
        str(config.Config.HISTORY_FILE),
        str(offset_loader.CACHE_PATH),
        str(flag_defaults.store_path()),
        str(hashcache.PATH),
        str(fastpath.PATH),
        str(offset_discovery._probes_file()),
        str(helpers._persistence_flag_path()),
    ]

    # Assert
    for p in paths:
        assert REAL_STORE not in p or "pytest" in p.lower(), p


def test_the_config_store_is_never_split():
    """APP_DIR and its siblings must agree.

    The sibling paths are frozen against APP_DIR at class-creation time, so
    moving APP_DIR alone sends settings to one directory and user flags,
    presets and history to another.
    """
    # Arrange
    app_dir = str(config.Config.APP_DIR)

    # Assert
    for name in ('SETTINGS_FILE', 'USER_FLAGS_FILE', 'PRESETS_FILE',
                 'HISTORY_FILE', 'LAST_VERSION_FILE', 'FFLAGS_FILE',
                 'KNOWN_FLAGS_FILE'):
        sibling = str(getattr(config.Config, name))
        assert sibling.startswith(app_dir), f"{name} -> {sibling}"


def test_no_background_ticker_runs_during_tests():
    """A 30-second timer thread drives the same counters this fixture resets.

    No before/after fixture can bracket a thread, so the fixture stops one
    from ever being spawned. If this fails, the counters can change in the
    middle of a test and nothing downstream is reproducible.
    """
    # Act
    logger.Logger.get_instance().log("probe")

    # Assert
    assert [t.name for t in threading.enumerate() if t.name == "log-rotation"] == []


def test_logging_never_opens_the_real_log_file():
    # Assert: get_instance() must not run __init__, which mkdirs the real
    # ~/.FFlagManager/logs and attaches logging to the real log file.
    inst = logger.Logger.get_instance()
    assert inst is not None
    assert logger._s6_thread_started is False


def test_the_build_resolver_cache_starts_empty():
    # Assert: a pinned guid survives 300s, longer than a whole suite run, and
    # an unpinned miss reaches the network.
    assert deployment._CACHE['guid'] is None
