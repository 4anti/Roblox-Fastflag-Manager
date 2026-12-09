"""Rescanning a Roblox build replaces that build's dump, never duplicates it.

With more than one dump kept, scanning A then B rotates A into a history slot.
Scanning A again has to drop the stale A, or the user ends up paying disk for
two copies of the same build and FFM can pick the older one.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_loader as ol  # noqa: E402


@pytest.fixture
def cache(monkeypatch, tmp_path):
    # History slots live beside the cache in the real user dir, so BOTH have
    # to be redirected or the test writes into ~/.FFlagManager.
    monkeypatch.setattr(ol, "CACHE_PATH", str(tmp_path / "offsets.json"))
    monkeypatch.setattr(ol, "_history_path",
                        lambda i: str(tmp_path / f"offsets_v{i}.json"))
    monkeypatch.setattr(ol, "_dump_keep", lambda: 3)
    return tmp_path


def write(path, build):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"source_build_version": build, "flags": {}}, f)


def builds_on_disk(cache):
    out = {}
    if os.path.isfile(ol.CACHE_PATH):
        out["main"] = json.load(open(ol.CACHE_PATH, encoding="utf-8"))[
            "source_build_version"]
    for i in range(1, 3):
        p = ol._history_path(i)
        if os.path.isfile(p):
            out[f"v{i}"] = json.load(open(p, encoding="utf-8"))[
                "source_build_version"]
    return out


def test_a_rescan_of_the_same_build_replaces_the_main_dump(cache):
    # Arrange
    write(ol.CACHE_PATH, "A")

    # Act
    ol._rotate_history_if_needed("A")

    # Assert: nothing rotated, so the write that follows overwrites in place.
    assert builds_on_disk(cache) == {"main": "A"}


def test_a_new_build_rotates_the_old_one_into_history(cache):
    # Arrange
    write(ol.CACHE_PATH, "A")

    # Act
    ol._rotate_history_if_needed("B")

    # Assert
    assert builds_on_disk(cache) == {"v1": "A"}


def test_rescanning_a_build_that_is_already_in_history_drops_the_old_copy(cache):
    # Arrange: A was rotated out by B, and now A is scanned again.
    write(ol._history_path(1), "A")
    write(ol.CACHE_PATH, "B")

    # Act
    ol._rotate_history_if_needed("A")

    # Assert: the stale A is gone and B took the history slot -- exactly one
    # dump per build.
    assert builds_on_disk(cache) == {"v1": "B"}


def test_history_slots_stay_contiguous_after_a_drop(cache):
    # Arrange: v1=B, v2=A, main=C; rescanning A must leave no hole at v2.
    write(ol._history_path(1), "B")
    write(ol._history_path(2), "A")
    write(ol.CACHE_PATH, "C")

    # Act
    ol._rotate_history_if_needed("A")

    # Assert
    assert builds_on_disk(cache) == {"v1": "C", "v2": "B"}


def test_one_dump_kept_means_no_history_is_touched(cache, monkeypatch):
    # Arrange
    monkeypatch.setattr(ol, "_dump_keep", lambda: 1)
    write(ol._history_path(1), "A")
    write(ol.CACHE_PATH, "A")

    # Act
    ol._rotate_history_if_needed("A")

    # Assert: keep=1 never rotates, so the leftover slot is left alone.
    assert builds_on_disk(cache) == {"main": "A", "v1": "A"}


def test_an_unreadable_history_slot_is_left_in_place(cache):
    # Arrange
    with open(ol._history_path(1), "w", encoding="utf-8") as f:
        f.write("not json")
    write(ol.CACHE_PATH, "A")

    # Act / Assert: a corrupt slot must not take the rescan down.
    ol._rotate_history_if_needed("A")
    assert os.path.isfile(ol._history_path(1))
