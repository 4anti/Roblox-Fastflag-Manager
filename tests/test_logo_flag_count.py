"""The logo's flag count tracks the same number as the badge.

Both are derived from data/FFlags.hpp, but only the badge was rewritten when
the mirror refreshed -- patching the logo ran solely on a version bump. So
every mirror run moved the badge and left the logo on whatever the count had
been at the last release, and the README showed "13K+ FastFlags Available!"
beside a "Modifiable FFlags 15k+" badge.
"""

import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import update_version as uv  # noqa: E402

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "mirror-offsets.yml")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A logo and a mirror the patcher can be pointed at."""
    svg = tmp_path / "logo.svg"
    svg.write_text("<text>13K+ FastFlags Available!</text>", encoding="utf-8")
    mirror = tmp_path / "FFlags.hpp"
    monkeypatch.setattr(uv, "SVG_FILE", svg)
    monkeypatch.setattr(uv, "MIRROR_FFLAGS", mirror)
    return svg, mirror


def write_offsets(mirror, n):
    mirror.write_text(
        "\n".join(f"uintptr_t Flag{i} = 0x{i:X};" for i in range(n)),
        encoding="utf-8")


def count_in(svg):
    m = re.search(r"([\dKkMm+]+) FastFlags Available", svg.read_text(encoding="utf-8"))
    return m.group(1) if m else None


def test_a_grown_mirror_moves_the_logo_count(repo):
    # Arrange
    svg, mirror = repo
    write_offsets(mirror, 15116)

    # Act
    changed = uv.patch_svg_flag_count()

    # Assert
    assert changed is True
    assert count_in(svg) == "15K+"


def test_an_unchanged_count_rewrites_nothing(repo):
    # Arrange
    svg, mirror = repo
    write_offsets(mirror, 13390)

    # Act / Assert: no needless commit churn on every mirror run.
    assert uv.patch_svg_flag_count() is False
    assert count_in(svg) == "13K+"


def test_a_truncated_mirror_cannot_stamp_a_bogus_count(repo):
    """An upstream dumper outage must not put "0" on the logo."""
    # Arrange
    svg, mirror = repo
    write_offsets(mirror, 3)

    # Act / Assert
    assert uv.patch_svg_flag_count() is False
    assert count_in(svg) == "13K+"


def test_the_struct_members_are_not_counted_as_flags(repo):
    # Arrange: the badge subtracts the FFlagList block, so the logo must too
    # or the two numbers drift apart again.
    svg, mirror = repo
    body = "\n".join(f"uintptr_t Flag{i} = 0x{i:X};" for i in range(11000))
    body += "\nnamespace FFlagList {\n"
    body += "\n".join(f"uintptr_t Member{i} = 0x{i:X};" for i in range(4000))
    body += "\n}\n"
    mirror.write_text(body, encoding="utf-8")

    # Act
    uv.patch_svg_flag_count()

    # Assert: 15000 entries in the file, but only 11000 are flags. Counting
    # the struct members too would read 15K+ here.
    assert count_in(svg) == "11K+"


def test_the_mirror_workflow_patches_the_logo():
    """The regression itself: the function existed and nothing called it.

    mirror-offsets.yml refreshed data/FFlags.hpp and badges/fflags.json on a
    schedule, so the logo could only ever be as fresh as the last release.
    """
    # Arrange
    text = open(WORKFLOW, encoding="utf-8").read()

    # Assert
    assert "patch_svg_flag_count()" in text, \
        "the mirror run must refresh the logo, not only the badge"
    assert re.search(r"git add[^\n]*logo\.svg", text), \
        "a patched logo that is never staged is never committed"
