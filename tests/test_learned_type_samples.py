"""The label sample widens itself, instead of decaying until types break.

Descriptor groups are labelled from flags whose type is already known. That
list was taken off the top of a sorted dump, so 42 of its 46 names begin with
"A" -- which is why the Luau group had no label at all -- and one of them has
already been deleted by Roblox. A scan that managed to type its flags now
writes back a sample spread across the alphabet, so the next scan does not
depend on the built-in list surviving.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_discovery as od  # noqa: E402


@pytest.fixture
def store(tmp_path):
    # conftest already points _learned_types_file at the per-test store; this
    # just names the file so a test can read it back.
    return tmp_path / "userdata" / "type_samples.json"


def typed(*pairs):
    """(ident, rva, type, full_name) rows, as _resolve_types returns them."""
    return [(name, 0x1000 + i, ftype, name)
            for i, (name, ftype) in enumerate(pairs)]


def write_store(store, types=None, corrections=None, schema=None):
    store.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": od.LEARNED_TYPES_SCHEMA if schema is None
               else schema}
    if types is not None:
        payload["types"] = types
    if corrections is not None:
        payload["corrections"] = corrections
    store.write_text(json.dumps(payload), encoding="utf-8")


def saved(store, section="types"):
    return json.loads(store.read_text(encoding="utf-8"))[section]


# ─── remembering ───

def test_a_scan_remembers_the_types_it_resolved(store):
    # Act
    n = od.harvest_type_samples(typed(("Zulu", "bool"), ("Mike", "int")))

    # Assert
    assert n == 2
    assert saved(store) == {"Zulu": "bool", "Mike": "int"}


def test_untyped_flags_are_not_remembered(store):
    # Act
    od.harvest_type_samples(typed(("Known", "bool"), ("Mystery", "unknown")))

    # Assert
    assert saved(store) == {"Known": "bool"}


def test_nothing_is_written_when_no_flag_was_typed(store):
    # Act
    n = od.harvest_type_samples(typed(("A", "unknown"), ("B", "unknown")))

    # Assert
    assert n == 0
    assert not store.exists()


def test_a_later_scan_does_not_erase_what_an_earlier_one_learned(store):
    """The float case, which is the whole reason this must merge.

    A float label can only come from a build where the descriptor tag was
    found. A later scan on a tag-less build types no floats at all, so
    replacing the file would delete them permanently with no way back.
    """
    # Arrange: a good scan that recovered a float.
    od.harvest_type_samples(typed(("Ratio", "float"), ("Count", "int")))

    # Act: a later, poorer scan that only managed one bool.
    od.harvest_type_samples(typed(("Switch", "bool")))

    # Assert
    assert saved(store) == {"Ratio": "float", "Count": "int",
                            "Switch": "bool"}


def test_a_rescan_updates_a_name_whose_type_changed(store):
    # Arrange
    od.harvest_type_samples(typed(("Shifty", "int")))

    # Act
    od.harvest_type_samples(typed(("Shifty", "string")))

    # Assert: merging must not mean the first answer is frozen forever.
    assert saved(store)["Shifty"] == "string"


def test_a_harvest_keeps_the_hand_written_corrections(store):
    # Arrange
    write_store(store, types={}, corrections={"MyFlag": "float"})

    # Act
    od.harvest_type_samples(typed(("Other", "int")))

    # Assert: a scan must not quietly discard the user's own edits.
    assert saved(store, "corrections") == {"MyFlag": "float"}


# ─── spread ───

def test_a_crowded_initial_cannot_squeeze_the_others_out(store, monkeypatch):
    # Arrange: a tight budget and the skew that produced the all-"A" list.
    monkeypatch.setattr(od, "MAX_LEARNED_PER_TYPE", 4)
    rows = [(f"A{i:02d}", "int") for i in range(50)] + [("Zed", "int")]

    # Act
    od.harvest_type_samples(typed(*rows))

    # Assert: the rare initial survives, which is the entire point.
    assert "Zed" in saved(store)
    assert len(saved(store)) == 4


def test_the_budget_is_per_type_not_shared(store, monkeypatch):
    # Arrange
    monkeypatch.setattr(od, "MAX_LEARNED_PER_TYPE", 2)
    rows = [("Ab", "int"), ("Bb", "int"), ("Cb", "int"),
            ("Dd", "bool"), ("Ee", "bool"), ("Ff", "bool")]

    # Act
    od.harvest_type_samples(typed(*rows))

    # Assert: a type with many flags must not starve one with few.
    kept = saved(store)
    assert sorted(kept.values()).count("int") == 2
    assert sorted(kept.values()).count("bool") == 2


# ─── reading back ───

def test_learned_labels_widen_the_built_in_sample(store):
    # Arrange
    od.harvest_type_samples(typed(("ZzTopFlag", "string")))

    # Act
    known = od.sample_known_types()

    # Assert
    assert known["ZzTopFlag"] == "string"
    assert known["S2PhysicsSenderRate"] == "int"


def test_a_learned_label_cannot_overrule_a_built_in_one(store):
    # Arrange
    write_store(store, types={"S2PhysicsSenderRate": "string"})

    # Act / Assert: ground truth wins, so a bad harvest cannot poison it.
    assert od.sample_known_types()["S2PhysicsSenderRate"] == "int"


def test_bad_entries_are_dropped_without_losing_the_good_ones(store):
    # Arrange
    write_store(store, types={
        "GoodFlag": "bool",
        "BadType": "widget",      # not a type FFM can read
        "has spaces": "int",      # not a flag name
        "AlsoGood": "string",
    })

    # Act
    known = od.sample_known_types()

    # Assert: one typo must not cost the rest of the file.
    assert known["GoodFlag"] == "bool"
    assert known["AlsoGood"] == "string"
    assert "BadType" not in known
    assert "has spaces" not in known


def test_an_unreadable_file_falls_back_to_the_built_in_sample(store):
    # Arrange
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("{not json", encoding="utf-8")

    # Act / Assert
    assert od.sample_known_types()["S2PhysicsSenderRate"] == "int"


def test_a_file_from_a_newer_build_is_refused(store):
    """The declared schema has to mean something or it is just decoration."""
    # Arrange
    write_store(store, types={"FutureFlag": "bool"},
                schema=od.LEARNED_TYPES_SCHEMA + 1)

    # Act
    known = od.sample_known_types()

    # Assert: an older FFM must not guess at a layout it has never seen.
    assert "FutureFlag" not in known


def test_a_file_with_no_schema_at_all_is_refused(store):
    # Arrange
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps({"types": {"Orphan": "bool"}}),
                     encoding="utf-8")

    # Act / Assert
    assert "Orphan" not in od.sample_known_types()


# ─── corrections ───

def test_a_correction_settles_one_flag_outright(store):
    """Corrections are applied per flag, not counted as one vote in sixty.

    As a vote a correction would be outnumbered by the group it is trying to
    fix and change nothing, which is not what the file promises.
    """
    # Arrange
    write_store(store, corrections={"Wrongly": "float"})

    # Act
    out = od._load_corrected_types()

    # Assert
    assert out == {"Wrongly": "float"}


def test_corrections_are_not_mistaken_for_learned_labels(store):
    # Arrange
    write_store(store, types={"Learned": "int"},
                corrections={"Fixed": "float"})

    # Act / Assert: a correction must not vote in group labelling.
    assert "Fixed" not in od.sample_known_types()
    assert od.sample_known_types()["Learned"] == "int"
