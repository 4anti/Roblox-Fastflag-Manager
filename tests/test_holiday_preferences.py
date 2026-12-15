"""Holiday appearance preferences and letter state use the normal settings store."""
import pytest

from src.gui.api import Api
from src.utils.config import Config


@pytest.fixture
def api(monkeypatch):
    instance = Api.__new__(Api)
    instance.settings = {"ui_theme": "matrix", "theme": "light"}
    monkeypatch.setattr(Config, "save_settings", lambda *_: True)
    return instance


def test_holiday_round_trip_keeps_theme(api):
    assert api.get_settings()["holiday"] == {}
    prefs = {"disabledYear": 2027, "quality": "Balanced", "amount": 54,
             "lights": False, "snow": True, "ice": True, "wind": True,
             "dec": "2027:seen", "jan": "2027:read"}
    api.save_setting("holiday", prefs)
    settings = api.get_settings()
    assert settings["holiday"] == prefs
    assert settings["theme"] == "light"
    assert settings["ui_theme"] == "matrix"


def test_holiday_validation(api):
    api.save_setting("holiday", {"extra": "x", "quality": "unbounded",
                                 "amount": 150, "ice": "yes", "dec": "2027:bad"})
    assert api.get_settings()["holiday"] == {"amount": 100}
    api.save_setting("holiday", None)
    assert api.get_settings()["holiday"] == {"amount": 100}

