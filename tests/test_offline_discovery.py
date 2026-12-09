"""Self-Dumper runs completely offline without any external offset sockets."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader, offset_discovery, offset_sources  # noqa: E402


BUILD = "version-aaaabbbbccccdddd"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket
    offset_loader.reset_cache()
    monkeypatch.setattr(socket, "socket",
                        lambda *a, **k: pytest.fail("a socket was opened"))
    yield
    offset_loader.reset_cache()


def test_the_scan_itself_never_touches_the_network():
    class DeadReader:
        module_size = 0x1000

        def read_memory_external(self, addr, size, allow_partial=False):
            return None

        def query_region(self, addr):
            return None

    assert offset_discovery.discover_offsets(DeadReader(), 0x7FF600000000, 0x1000) == ({}, {})


def test_known_names_come_from_the_local_dump(monkeypatch):
    monkeypatch.setattr(offset_loader, "_known_names_from_disk_cache",
                        lambda: ({f"Flag{i}": "bool" for i in range(900)}, BUILD))

    names = offset_loader.load_known_flag_names()
    assert len(names) == 900
    assert offset_loader.last_source_build() == BUILD
    assert offset_loader.last_source_id() == offset_sources.SRC_DISK_CACHE


def test_background_version_check_is_skipped_while_a_dump_serves(monkeypatch):
    from src.gui.api import Api
    api = Api.__new__(Api)
    api.settings = {"offset_discovery_enabled": True}
    monkeypatch.setattr(offset_loader, "last_source_build", lambda: BUILD)
    monkeypatch.setattr(offset_loader, "session_flags", lambda: {"A": {}})

    assert api._local_dump_is_serving(BUILD) is True


def test_version_check_still_runs_for_a_different_build(monkeypatch):
    from src.gui.api import Api
    api = Api.__new__(Api)
    api.settings = {"offset_discovery_enabled": True}
    monkeypatch.setattr(offset_loader, "last_source_build", lambda: "version-other")
    monkeypatch.setattr(offset_loader, "session_flags", lambda: {"A": {}})
    monkeypatch.setattr(offset_loader, "cached_status",
                        lambda: {"exists": True, "build_version": "version-other", "flag_count": 1})

    assert api._local_dump_is_serving(BUILD) is False


def test_version_check_still_runs_when_discovery_is_off():
    from src.gui.api import Api
    api = Api.__new__(Api)
    api.settings = {"offset_discovery_enabled": False}

    assert api._local_dump_is_serving(BUILD) is False
