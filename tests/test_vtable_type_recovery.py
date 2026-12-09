"""Types are recovered from the descriptor's vtable when the tag is gone.

A Roblox build moved (or changed) the packed type tag at +0xB0, so
_detect_type_tag found nothing and every flag came back untyped -- which,
since a value cannot be read without its type, meant 3 default values out of
15116. The vtable still separates the types on that same build: the Probe
flag types diagnostic put all 14 known bools in one descriptor group, all 13
known strings in another, and no group mixed two types.
"""

import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.core import offset_discovery as od  # noqa: E402

BASE = 0x7FF600000000
# Descriptor addresses, one per group, mirroring a real build's layout.
VT_BOOL, VT_INT, VT_STR, VT_ORPHAN = 0x7102F60, 0x71029E8, 0x7102D30, 0x7102C18


class FakeReader:
    """Serves a u64 at each descriptor address: its vtable pointer."""

    def __init__(self, descriptors):
        self.descriptors = descriptors  # {getter_addr: vtable}

    def read_memory_external(self, addr, size, allow_partial=False):
        if addr in self.descriptors and size == 8:
            return struct.pack("<Q", self.descriptors[addr])
        return None


def build(sample_pairs, extras=()):
    """[(bare_name, vtable)] -> (reader, found) in _resolve_types' shape."""
    found, descriptors = [], {}
    for i, (name, vt) in enumerate(list(sample_pairs) + list(extras)):
        getter = BASE + 0x900000 + i * 0x100
        descriptors[getter] = vt
        found.append((name, 0x8000000 + i * 8, getter))
    return FakeReader(descriptors), found


def known_of(kind, n):
    """n bare names the shipped sample already labels as `kind`."""
    names = [k for k, v in od.sample_known_types().items() if v == kind]
    assert len(names) >= n, f"only {len(names)} known {kind} names"
    return names[:n]


def test_a_group_is_typed_from_its_known_flags():
    # Arrange: two known bools and two known ints, in separate groups.
    reader, found = build(
        [(n, VT_BOOL) for n in known_of("bool", 2)]
        + [(n, VT_INT) for n in known_of("int", 2)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert [t for _i, _r, t, _f in out] == ["bool", "bool", "int", "int"]


def test_unknown_flags_inherit_their_group_s_type():
    """The whole point: a flag nobody published a type for gets one."""
    # Arrange
    reader, found = build(
        [(n, VT_BOOL) for n in known_of("bool", 2)],
        extras=[("SomeFlagNobodyPublished", VT_BOOL)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert out[-1][0] == "SomeFlagNobodyPublished"
    assert out[-1][2] == "bool"


def test_a_group_with_no_known_flag_stays_unknown():
    # Arrange
    reader, found = build(
        [(n, VT_BOOL) for n in known_of("bool", 2)],
        extras=[("OrphanFlag", VT_ORPHAN)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert: an unlabelled group must not inherit a neighbour's type.
    assert out[-1][2] == "unknown"


def test_a_group_whose_known_flags_disagree_is_left_alone():
    """Disagreement means the grouping does not mean what we think.

    Labelling anyway would write one wrong type into every flag in the group,
    which is worse than leaving them untyped.
    """
    # Arrange: a bool and an int sharing one vtable.
    reader, found = build(
        [(known_of("bool", 1)[0], VT_STR), (known_of("int", 1)[0], VT_STR)],
        extras=[("Bystander", VT_STR)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert [t for _i, _r, t, _f in out] == ["unknown"] * 3


def test_an_unreadable_descriptor_does_not_sink_the_pass():
    # Arrange: one flag whose vtable cannot be read.
    reader, found = build([(n, VT_INT) for n in known_of("int", 2)])
    found.append(("Unreadable", 0x8FF0000, BASE + 0xDEAD000))

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert out[-1][2] == "unknown"
    assert [t for _i, _r, t, _f in out[:2]] == ["int", "int"]


def test_names_stay_bare_because_a_vtable_has_no_scope():
    # Arrange
    reader, found = build([(n, VT_INT) for n in known_of("int", 2)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert: no prefix is invented; full_name equals the identifier.
    assert all(ident == full for ident, _r, _t, full in out)


def test_resolve_types_uses_the_vtable_when_the_tag_is_missing(monkeypatch):
    # Arrange
    monkeypatch.setattr(od, "_detect_type_tag", lambda *a, **k: None)
    reader, found = build(
        [(n, VT_BOOL) for n in known_of("bool", 2)],
        extras=[("UnpublishedFlag", VT_BOOL)])

    # Act
    out = od._resolve_types(reader, found)

    # Assert: the whole regression -- this used to return all-unknown.
    assert [t for _i, _r, t, _f in out] == ["bool"] * 3


def test_one_known_flag_is_not_enough_to_type_a_group():
    """A lone label would type thousands of flags off a single name.

    Nothing downstream can catch a wrong group type: the value is read back
    with it, stored as the default with it, and written again on revert with
    it, so every step agrees because each reads the same bytes the same wrong
    way -- and the revert reports itself verified.
    """
    # Arrange: one known flag, plus 20 unknowns sharing its descriptor.
    reader, found = build(
        [(known_of("int", 1)[0], VT_INT)],
        extras=[(f"Passenger{i}", VT_INT) for i in range(20)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert {t for _i, _r, t, _f in out} == {"unknown"}


def test_a_group_survives_one_bad_label():
    """Unanimity does not scale once a scan remembers 60 names per group.

    One stale or mistaken entry must not un-type every flag beside it.
    """
    # Arrange: nine agreeing knowns and one that disagrees.
    reader, found = build(
        [(n, VT_INT) for n in known_of("int", 9)]
        + [(known_of("bool", 1)[0], VT_INT)],
        extras=[("Passenger", VT_INT)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert out[-1][2] == "int"


def test_an_even_split_still_types_nothing():
    # Arrange: five against five means the grouping is not what we think.
    reader, found = build(
        [(n, VT_STR) for n in known_of("int", 5)]
        + [(n, VT_STR) for n in known_of("bool", 5)],
        extras=[("Passenger", VT_STR)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert
    assert out[-1][2] == "unknown"


def test_a_correction_beats_its_group(monkeypatch):
    # Arrange: a group cleanly labelled int, and a correction naming one of
    # its flags a float.
    monkeypatch.setattr(od, "_load_corrected_types",
                        lambda: {"Oddball": "float"})
    reader, found = build(
        [(n, VT_INT) for n in known_of("int", 3)],
        extras=[("Oddball", VT_INT), ("Normal", VT_INT)])

    # Act
    out = od._types_from_vtables(reader, found)

    # Assert: the named flag is settled, its neighbours are not disturbed.
    assert dict((i, t) for i, _r, t, _f in out)["Oddball"] == "float"
    assert dict((i, t) for i, _r, t, _f in out)["Normal"] == "int"


def test_the_decompiled_flag_is_a_known_int():
    # Assert: ground truth from a decompiled read site, FInt::S2PhysicsSenderRate.
    assert od.sample_known_types()["S2PhysicsSenderRate"] == "int"


def test_a_lookalike_tag_field_is_rejected(monkeypatch):
    """The tag search only asks whether a field DECODES plausibly.

    An unrelated field of small paired integers can pass that and type every
    flag confidently wrong. The flags whose type is already known are what
    tell a real tag from a lookalike.
    """
    # Arrange: a "tag" that types a known int flag as a string.
    known_int = known_of("int", 1)[0]
    monkeypatch.setattr(od, "_detect_type_tag", lambda *a, **k: 0xB0)
    monkeypatch.setattr(od, "_tag_disagreements", lambda resolved: 1)
    reader, found = build([(known_int, VT_INT), (known_of("int", 2)[1], VT_INT)])

    # Act
    out = od._resolve_types(reader, found)

    # Assert: it fell back to the descriptor, which types them correctly.
    assert [t for _i, _r, t, _f in out] == ["int", "int"]


def test_a_tag_that_agrees_with_what_we_know_is_kept():
    # Arrange / Act
    resolved = [("Known", 0x10, "int", "FIntKnown")]
    monkey = od.sample_known_types()

    # Assert: a flag absent from the sample cannot count as a disagreement.
    assert "Known" not in monkey
    assert od._tag_disagreements(resolved) == 0


def test_a_tag_contradicting_a_known_flag_is_counted():
    # Arrange: the sample says this one is an int.
    resolved = [("S2PhysicsSenderRate", 0x10, "string", "FStringS2Physics")]

    # Act / Assert
    assert od._tag_disagreements(resolved) == 1


def test_a_harvested_label_cannot_veto_a_fresh_tag_read(store_free=None):
    """A remembered label is derived data; the tag is a fresh authoritative read.

    Letting the first veto the second would reject the tag outright the first
    time Roblox legitimately changes a flag's type -- and the stale label
    would keep winning on every later scan.
    """
    # Arrange: the learned file insists a flag is an int; the tag says string.
    from src.core import offset_discovery as m
    import json as _json
    path = m._learned_types_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        _json.dump({"schema_version": m.LEARNED_TYPES_SCHEMA,
                    "types": {"Shifty": "int"}}, f)
    m.sample_known_types()  # the learned label is live

    # Act
    disputed = m._tag_disagreements([("Shifty", 0x10, "string", "FStringShifty")])

    # Assert
    assert disputed == 0


def test_a_correction_can_veto_a_fresh_tag_read():
    # Arrange: a hand-written correction is curated, so it does count.
    from src.core import offset_discovery as m
    import json as _json
    path = m._learned_types_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        _json.dump({"schema_version": m.LEARNED_TYPES_SCHEMA,
                    "corrections": {"Shifty": "int"}}, f)

    # Act / Assert
    assert m._tag_disagreements([("Shifty", 0x10, "string", "FStringShifty")]) == 1
