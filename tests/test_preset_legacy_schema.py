import json
from types import SimpleNamespace

import pytest

from src.core.preset_manager import PresetManager
from src.gui.api import Api, _parse_preset_payload
from src.utils.config import Config

FLAG_A = {"name": "DFIntA", "value": "1", "type": "int", "enabled": True}
FLAG_B = {"name": "FFlagB", "value": "True", "type": "bool", "enabled": True}


@pytest.fixture
def presets_path(tmp_path, monkeypatch):
    path = tmp_path / "presets.json"
    monkeypatch.setattr(Config, "PRESETS_FILE", path)
    return path


def _api():
    api = Api.__new__(Api)  # bypass the heavy __init__
    api.preset_manager = PresetManager()
    return api


def _presets_file_text():
    """What a user's presets.json (or a backup of it) looks like."""
    return json.dumps([
        {"id": "a1", "name": "alpha", "color": "#00d4aa", "added_at": 1.0, "flags": [FLAG_A]},
        {"id": "b2", "name": "beta", "color": "#ff0000", "added_at": 2.0, "flags": [FLAG_A, FLAG_B]},
    ])


def _assert_real_presets(presets, names):
    assert [p["name"] for p in presets] == names
    for p in presets:
        assert p["flags"] and all("flags" not in f and f["name"].startswith(("DFInt", "FFlag")) for f in p["flags"])


def test_load_heals_presets_missing_id(presets_path):
    # Arrange: one preset written by the ui_lab viewer (no id/color/added_at), one normal.
    presets_path.write_text(json.dumps([
        {"name": "viewer", "color_hex": 0x00D4AA, "created_date": "Created 2025", "flags": [FLAG_A]},
        {"id": "keep-me", "name": "normal", "color": "#ff0000", "added_at": 1.0, "flags": [FLAG_A]},
    ]), encoding="utf-8")

    # Act
    pm = PresetManager()

    # Assert: every preset is addressable by id, color restored, normal preset untouched.
    healed, normal = pm.get_presets()
    assert healed["id"] and healed["color"] == "#00d4aa" and "added_at" in healed
    assert normal == {"id": "keep-me", "name": "normal", "color": "#ff0000", "added_at": 1.0, "flags": [FLAG_A]}
    assert pm.update_preset(healed["id"], name="renamed") is True
    on_disk = json.loads(presets_path.read_text(encoding="utf-8"))
    assert [p["id"] for p in on_disk] == [healed["id"], "keep-me"]


def test_clipboard_import_of_presets_file_adds_each_preset(presets_path):
    api = _api()

    ok, _ = api.import_preset_clipboard(_presets_file_text())

    assert ok is True
    _assert_real_presets(api.preset_manager.get_presets(), ["alpha (Imported)", "beta (Imported)"])


def test_file_import_of_presets_file_adds_each_preset(presets_path, tmp_path):
    src = tmp_path / "backup" / "presets.json"
    src.parent.mkdir()
    src.write_text(_presets_file_text(), encoding="utf-8")
    api = _api()
    api._window = SimpleNamespace(create_file_dialog=lambda *a, **k: [str(src)])

    res = api.import_preset_from_file()

    assert res["ok"] is True
    _assert_real_presets(api.preset_manager.get_presets(), ["alpha", "beta"])


def test_single_preset_import_still_works(presets_path):
    api = _api()

    ok, _ = api.import_preset_clipboard(json.dumps({"name": "solo", "flags": [FLAG_A]}))

    assert ok is True
    _assert_real_presets(api.preset_manager.get_presets(), ["solo (Imported)"])


@pytest.mark.parametrize("payload", [
    [{"name": "p", "flags": [FLAG_A]}],                       # presets.json list
    {"name": "wrapper", "flags": [{"name": "p", "flags": [FLAG_A]}]},  # preset holding presets
])
def test_parser_never_returns_presets_as_flags(payload):
    with pytest.raises(ValueError):
        _parse_preset_payload(json.dumps(payload))


def test_unreadable_presets_file_is_kept_not_overwritten(presets_path):
    presets_path.write_text('[{"id": "x", "name": "half-writ', encoding="utf-8")

    pm = PresetManager()
    pm.add_preset("new", [FLAG_A])

    kept = list(presets_path.parent.glob("presets.json.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_text(encoding="utf-8").startswith('[{"id": "x"')
    assert [p["name"] for p in json.loads(presets_path.read_text(encoding="utf-8"))] == ["new"]
    assert not list(presets_path.parent.glob("*.tmp"))
