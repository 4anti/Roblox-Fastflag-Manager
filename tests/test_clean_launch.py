"""The Dumper's launch must leave the client untouched.

Reading "default" values off a client FFM has already written to just reads
FFM's own values back. Four separate things can write flags, and all four have
to be off for the read to mean anything.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.gui.api import Api  # noqa: E402


class FakeFlagManager:
    def __init__(self):
        self.paused = False
        self.pause_calls = 0

    def pause_watchdog(self):
        self.paused = True
        self.pause_calls += 1

    def resume_watchdog(self):
        self.paused = False


class FakeRM:
    def __init__(self, running=None, launch_ok=True):
        self.running = running
        self.launch_ok = launch_ok
        self.patched_with = None

    def find_roblox_process(self):
        return self.running

    def launch_and_patch_roblox(self, flags_list):
        self.patched_with = flags_list
        return (self.launch_ok, 4242, 0, 0)


@pytest.fixture
def api():
    a = Api.__new__(Api)
    a.flag_manager = FakeFlagManager()
    a.roblox_manager = FakeRM()
    a.processed_pids = set()
    a._clean_read_pending = False
    a.cleared = 0

    def clear():
        a.cleared += 1
        return True

    a.clear_clientapp_json = clear
    return a


def test_launch_applies_no_flags(api):
    # Act
    out = api.launch_roblox_clean()

    # Assert: the launch is handed an empty flag list, not user_flags.
    assert out["success"] is True
    assert api.roblox_manager.patched_with == []


def test_launch_clears_clientappsettings(api):
    """Roblox reads that file at startup; a stale one applies flags before
    FFM gets anywhere near the process."""
    # Act
    api.launch_roblox_clean()

    # Assert
    assert api.cleared == 1


def test_launch_pauses_the_watchdog(api):
    """The watchdog re-enforces on a timer and does not check auto_apply, so
    it is the one thing that would silently undo a clean launch."""
    # Act
    api.launch_roblox_clean()

    # Assert
    assert api.flag_manager.paused is True


def test_launch_marks_the_pid_so_auto_apply_skips_it(api):
    # Act
    api.launch_roblox_clean()

    # Assert
    assert 4242 in api.processed_pids


def test_refuses_when_roblox_is_already_running(api):
    # Arrange
    api.roblox_manager = FakeRM(running=999)

    # Act
    out = api.launch_roblox_clean()

    # Assert: a running client may already hold applied flags.
    assert out["success"] is False
    assert api.flag_manager.paused is False


def test_a_failed_launch_restores_enforcement(api):
    """Leaving the watchdog paused after a failed launch would quietly stop
    every flag the user has set."""
    # Arrange
    api.roblox_manager = FakeRM(launch_ok=False)

    # Act
    out = api.launch_roblox_clean()

    # Assert
    assert out["success"] is False
    assert api.flag_manager.paused is False
    assert api._clean_read_pending is False


def test_enforcement_resumes_after_the_read(api):
    # Arrange
    api.launch_roblox_clean()
    assert api.flag_manager.paused is True

    # Act
    api._end_clean_read()

    # Assert
    assert api.flag_manager.paused is False
    assert api._clean_read_pending is False


def test_ending_a_read_that_never_started_is_a_no_op(api):
    """A normal value read must not resume a watchdog the user paused."""
    # Arrange
    api.flag_manager.paused = True
    api._clean_read_pending = False

    # Act
    api._end_clean_read()

    # Assert
    assert api.flag_manager.paused is True


def test_a_live_clean_read_blocks_auto_apply(api):
    """The monitor asks this before auto-applying.

    Claiming the launch PID alone is not enough: Roblox re-execs itself on some
    startups, so the PID we claimed is not always the one the monitor sees, and
    that new PID would get flags written into the client we are reading.
    """
    # Arrange
    api.launch_roblox_clean()

    # Act / Assert
    assert api._clean_read_in_progress() is True


def test_the_gate_opens_again_once_the_read_is_done(api):
    # Arrange
    api.launch_roblox_clean()

    # Act
    api._end_clean_read()

    # Assert
    assert api._clean_read_in_progress() is False
    assert api.flag_manager.paused is False


def test_the_gate_is_shut_when_no_clean_launch_happened(api):
    # Assert: an Api that never launched clean must not block anything.
    assert api._clean_read_in_progress() is False
