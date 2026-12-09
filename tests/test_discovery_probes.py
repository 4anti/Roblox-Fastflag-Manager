"""Probe-list loading and validation.

The probe list is the one piece of discovery data that can be refreshed without
a new FFM build: dropping a probes.json in the FFM data folder overrides the
built-in list. That also makes it the one piece a bad file can reach, so it is
validated hard and rejected whole.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_discovery as od  # noqa: E402

DEFAULTS = {n.encode(): v for n, v in od.DEFAULT_PROBES}


@pytest.fixture
def probe_file(monkeypatch, tmp_path):
    path = tmp_path / "probes.json"
    monkeypatch.setattr(od, "_probes_file", lambda: str(path))
    return path


def write(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_defaults_used_when_no_file(probe_file):
    # Act
    out = od.resolve_probes()

    # Assert
    assert out == DEFAULTS


def test_valid_file_is_used(probe_file):
    # Arrange
    write(probe_file, [["SomeFlag", 42], ["Other_Flag2", -7]])

    # Act
    out = od.resolve_probes()

    # Assert
    assert out == {b"SomeFlag": 42, b"Other_Flag2": -7}


def test_explicit_probes_beat_the_file(probe_file):
    # Arrange
    write(probe_file, [["SomeFlag", 42]])

    # Act
    out = od.resolve_probes([("Explicit", 1)])

    # Assert
    assert out == {b"Explicit": 1}


@pytest.mark.parametrize("payload", [
    "not a list",
    [],
    [["OnlyOne"]],
    [["Name", 1, 2]],
    [["Bad Name", 1]],
    [["Name", "15"]],
    [["Name", True]],
    [["Name", 2 ** 31]],
    [["Name", -(2 ** 31) - 1]],
    [[123, 15]],
    [["Good", 1], ["Bad Name", 2]],
])
def test_malformed_file_falls_back_to_defaults(probe_file, payload):
    # Arrange
    write(probe_file, payload)

    # Act
    out = od.resolve_probes()

    # Assert: rejected whole, never partially applied.
    assert out == DEFAULTS


def test_unparseable_file_falls_back_to_defaults(probe_file):
    # Arrange
    probe_file.write_text("{not json", encoding="utf-8")

    # Act / Assert
    assert od.resolve_probes() == DEFAULTS


def test_overlong_name_is_rejected(probe_file):
    # Arrange
    write(probe_file, [["A" * 129, 1]])

    # Act / Assert
    assert od.resolve_probes() == DEFAULTS
