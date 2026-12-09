"""The credits popup comes back once after every update.

"Don't show again" used to be permanent, so a user who dismissed it on one
version never saw the credits again. The dismissal is now scoped to the
version it was made on.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.utils.config import Config  # noqa: E402
from src.gui import api as api_module  # noqa: E402
from src.gui.api import Api  # noqa: E402


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "SETTINGS_FILE", tmp_path / "settings.json")
    a = Api.__new__(Api)
    a.settings = Config.DEFAULT_SETTINGS.copy()
    return a


def at_version(monkeypatch, version):
    monkeypatch.setattr(api_module, "get_current_version", lambda: version)


def test_not_dismissed_by_default(api, monkeypatch):
    # Arrange
    at_version(monkeypatch, "4.3.0")

    # Act / Assert
    assert api.get_settings()["promo_dismissed"] is False


def test_dismissal_holds_within_the_same_version(api, monkeypatch):
    # Arrange
    at_version(monkeypatch, "4.3.0")

    # Act
    api.set_promo_dismissed(True)

    # Assert
    assert api.get_settings()["promo_dismissed"] is True


def test_dismissal_lapses_after_an_update(api, monkeypatch):
    # Arrange
    at_version(monkeypatch, "4.3.0")
    api.set_promo_dismissed(True)

    # Act: the user updates.
    at_version(monkeypatch, "4.4.0")

    # Assert: the credits are shown once more.
    assert api.get_settings()["promo_dismissed"] is False


def test_redismissing_on_the_new_version_sticks_again(api, monkeypatch):
    # Arrange
    at_version(monkeypatch, "4.3.0")
    api.set_promo_dismissed(True)
    at_version(monkeypatch, "4.4.0")

    # Act
    api.set_promo_dismissed(True)

    # Assert
    assert api.get_settings()["promo_dismissed"] is True


def test_a_legacy_dismissal_without_a_version_lapses(api, monkeypatch):
    """Settings written before this change carry no version, so they must not
    silence the popup forever."""
    # Arrange
    at_version(monkeypatch, "4.3.0")
    api.settings["promo_dismissed"] = True
    api.settings.pop("promo_dismissed_version", None)

    # Act / Assert
    assert api.get_settings()["promo_dismissed"] is False
