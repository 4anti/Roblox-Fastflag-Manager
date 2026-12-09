"""Updater safety: verified downloads, install tracking, and no endless
silent-install loop when Setup fails."""
import ctypes
import hashlib
import json

import pytest

from src.utils import updater
from src.utils.config import Config

URL = "https://example.invalid/FFM_Installer.exe"
PAYLOAD = b"i" * 150000


class _Stream:
    def __init__(self, payload, length=None):
        self.status_code = 200
        self.headers = {"content-length": str(len(payload) if length is None else length)}
        self._payload = payload

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._payload), chunk_size):
            yield self._payload[i:i + chunk_size]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setattr(updater, "_ASSET_META", {})
    monkeypatch.setattr(updater, "_LAST_RESULT", None)
    monkeypatch.setattr(updater, "_LAST_ERROR", "")
    monkeypatch.setattr(updater, "get_current_version", lambda: "4.2.0")
    shell, exited = [], []
    monkeypatch.setattr(ctypes.windll.shell32, "ShellExecuteW",
                        lambda *a: shell.append(a) or 42)
    monkeypatch.setattr(updater, "_exit_now", lambda code: exited.append(code))
    return tmp_path, shell, exited


def _serve(monkeypatch, payload, length=None):
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: _Stream(payload, length))


def _pending():
    with open(updater._pending_path(), encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.parametrize("tag,expected", [
    ("v4.3.1", (4, 3, 1)), ("4.3", (4, 3, 0)), ("v4.3.1-beta", (4, 3, 1)),
    ("nightly", None), ("", None),
])
def test_parse_version(tag, expected):
    assert updater.parse_version(tag) == expected


def test_unparseable_remote_tag_is_not_an_update(monkeypatch):
    class _R:
        status_code = 200

        def json(self):
            return {"tag_name": "nightly", "assets": []}

    monkeypatch.setattr(updater, "get_current_version", lambda: "4.2.0")
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: _R())
    assert updater.check_for_updates()[0] is False


def test_verified_download_launches_with_log_and_records_attempt(env, monkeypatch):
    tmp, shell, exited = env
    updater._ASSET_META[URL] = {"size": len(PAYLOAD),
                                "sha256": hashlib.sha256(PAYLOAD).hexdigest()}
    _serve(monkeypatch, PAYLOAD)
    assert updater.download_update(URL, "4.3.1") is True
    assert exited == [0]
    assert '/LOG="' in shell[0][3]
    assert _pending()["version"] == "4.3.1" and _pending()["attempts"] == 1
    assert not list(tmp.glob("*.part"))


@pytest.mark.parametrize("meta,length", [
    ({"size": None, "sha256": "0" * 64}, None),          # wrong hash
    ({"size": len(PAYLOAD) + 1, "sha256": None}, None),  # wrong size
    ({}, len(PAYLOAD) + 5000),                           # cut-off transfer
])
def test_bad_download_is_rejected_without_launch(env, monkeypatch, meta, length):
    tmp, shell, exited = env
    updater._ASSET_META[URL] = meta
    _serve(monkeypatch, PAYLOAD, length)
    assert updater.download_update(URL, "4.3.1") is False
    assert shell == [] and exited == []
    assert not list(tmp.glob("Setup_FFM_*"))


def test_auto_update_stops_after_repeated_failures(env, monkeypatch):
    _serve(monkeypatch, PAYLOAD)
    assert updater.auto_update_allowed("4.3.1") is True
    updater.download_update(URL, "4.3.1")
    assert updater.auto_update_allowed("4.3.1") is True
    updater.download_update(URL, "4.3.1")
    assert _pending()["attempts"] == 2
    assert updater.auto_update_allowed("4.3.1") is False
    # A newer release gets its own fresh tries.
    assert updater.auto_update_allowed("4.3.2") is True


def test_reconcile_reports_failure_reason(env, monkeypatch):
    tmp, _shell, _exited = env
    log_file = tmp / "FFM_Setup_4.3.1.log"
    log_file.write_text("x\nDefaulting to Cancel for suppressed message box\nGot EAbort exception.\n",
                        encoding="utf-8")
    updater._write_pending({"version": "4.3.1", "attempts": 1, "log": str(log_file)})
    seen = []
    monkeypatch.setattr(updater, "log", lambda msg, *_a: seen.append(msg))
    assert updater.reconcile_pending_update() == "failed"
    assert any("EAbort" in m for m in seen)
    assert (Config.APP_DIR / updater.PENDING_FILE_NAME).exists()


def test_reconcile_clears_record_after_success(env, monkeypatch):
    tmp, _shell, _exited = env
    setup = tmp / "Setup_FFM_4.3.1.exe"
    setup.write_bytes(b"x")
    updater._write_pending({"version": "4.3.1", "attempts": 1, "setup": str(setup)})
    monkeypatch.setattr(updater, "get_current_version", lambda: "4.3.1")
    assert updater.reconcile_pending_update() == "installed"
    assert not (Config.APP_DIR / updater.PENDING_FILE_NAME).exists()
    assert not setup.exists()


def test_second_download_while_one_runs_is_refused(env, monkeypatch):
    _serve(monkeypatch, PAYLOAD)
    assert updater._UPDATE_LOCK.acquire(blocking=False)
    try:
        assert updater.download_update(URL, "4.3.1") is False
    finally:
        updater._UPDATE_LOCK.release()


def test_status_reports_failed_install_and_download_error(env, monkeypatch):
    tmp, _shell, _exited = env
    updater._write_pending({"version": "4.3.1", "attempts": 2, "log": str(tmp / "none.log")})
    updater.reconcile_pending_update()
    st = updater.update_status()
    assert st["result"]["state"] == "failed" and st["result"]["attempts"] == 2
    updater._ASSET_META[URL] = {"size": None, "sha256": "0" * 64}
    _serve(monkeypatch, PAYLOAD)
    updater.download_update(URL, "4.3.1")
    assert "SHA-256" in updater.update_status()["error"]


def test_settings_page_shows_update_result():
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "src", "gui", "ui", "index.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    assert 'id="update-status-note"' in html
    assert "get_update_status()" in html
    assert "info.auto_blocked" in html


def test_failed_check_is_flagged_for_quick_retry(monkeypatch):
    def boom(*_a, **_k):
        raise updater.requests.exceptions.ConnectTimeout("timed out")

    monkeypatch.setattr(updater.requests, "get", boom)
    assert updater.check_for_updates()[0] is False
    assert updater.LAST_CHECK_OK is False

    class _R:
        status_code = 200

        def json(self):
            return {"tag_name": "v4.2.0", "assets": []}

    monkeypatch.setattr(updater, "get_current_version", lambda: "4.2.0")
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: _R())
    updater.check_for_updates()
    assert updater.LAST_CHECK_OK is True


def test_reconcile_reads_a_real_inno_abort_log(env, monkeypatch, tmp_path):
    # Lines copied from the real v4.3.0 Setup log that aborted the update.
    log_file = tmp_path / "real.log"
    log_file.write_text(
        "2026-12-09 22:39:08.037   Created protected temporary directory: x\n"
        "2026-12-09 22:39:08.044   Defaulting to Cancel for suppressed message box (OK/Cancel):\n"
        "                          Setup has detected that Roblox FFlag Manager is currently running.\n"
        "2026-12-09 22:39:08.044   Got EAbort exception.\n"
        "2026-12-09 22:39:08.044   Deinitializing Setup.\n", encoding="utf-8")
    updater._write_pending({"version": "4.3.1", "attempts": 1, "log": str(log_file)})
    updater.reconcile_pending_update()
    reason = updater.update_status()["result"]["reason"]
    assert "Defaulting to Cancel" in reason and "EAbort" in reason


def test_rate_limited_api_falls_back_to_github_com(monkeypatch):
    class _Api:
        status_code = 403

    class _Web:
        status_code = 200
        url = "https://github.com/4anti/Roblox-Fastflag-Manager/releases/tag/v4.3.1"

    monkeypatch.setattr(updater, "get_current_version", lambda: "4.2.0")
    monkeypatch.setattr(updater.requests, "get",
                        lambda url, **k: _Api() if "api.github.com" in url else _Web())
    has, exe_url, ver, _ = updater.check_for_updates()
    assert has is True and ver == "4.3.1"
    assert exe_url == ("https://github.com/4anti/Roblox-Fastflag-Manager"
                       "/releases/download/v4.3.1/FFM_Installer.exe")
    assert updater.LAST_CHECK_OK is True


def test_no_release_tag_on_github_com_is_a_failed_check(monkeypatch):
    class _Api:
        status_code = 403

    class _Web:
        status_code = 200
        url = "https://github.com/4anti/Roblox-Fastflag-Manager/releases"

    monkeypatch.setattr(updater.requests, "get",
                        lambda url, **k: _Api() if "api.github.com" in url else _Web())
    assert updater.check_for_updates()[0] is False
    assert updater.LAST_CHECK_OK is False
