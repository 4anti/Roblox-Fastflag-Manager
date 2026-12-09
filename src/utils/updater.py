import hashlib
import json
import os
import re
import threading
import time

import requests
from src.utils.logger import log

VERSION_FILE = "version.json"
GITHUB_API = "https://api.github.com/repos/4anti/Roblox-Fastflag-Manager/releases/latest"
# Used when the API refuses: it allows only 60 unauthenticated requests per hour
# per IP (shared behind one router), then answers 403. github.com pages are not
# under that limit; /releases/latest redirects to /releases/tag/<tag>.
GITHUB_WEB = "https://github.com/4anti/Roblox-Fastflag-Manager"
INSTALLER_ASSET = "FFM_Installer.exe"

# Below this the download is an error page or a cut-off transfer, not Setup.
MIN_INSTALLER_BYTES = 100000
# Silent (auto) installs of one version are tried this many times. After that
# the update is offered in Settings instead, so a broken installer can never
# make FFM close itself on every launch.
MAX_AUTO_ATTEMPTS = 2
PENDING_FILE_NAME = "update_pending.json"

# exe_url -> {"size": int|None, "sha256": str|None} from the release asset.
_ASSET_META = {}
# One download/launch at a time (auto loop and Update Now can overlap).
_UPDATE_LOCK = threading.Lock()
# For the UI: how the last launched install ended (set at startup), and why
# the most recent download/launch was refused.
_LAST_RESULT = None
_LAST_ERROR = ""
# False when the last GitHub check could not be completed (network, HTTP
# error); the update loop then retries soon instead of in 10 minutes.
LAST_CHECK_OK = True
CHECK_TIMEOUT = 10


def update_status():
    """{'result': {...} or None, 'error': str} for the Settings page."""
    return {"result": _LAST_RESULT, "error": _LAST_ERROR}


def _fail(message):
    """Log a refused download/launch and keep the reason for the UI."""
    global _LAST_ERROR
    _LAST_ERROR = message
    log(f"[!] {message}", (255, 100, 100))


def get_current_version():
    """Read local version from version.json."""
    try:
        # If in EXE, version.json is bundled
        from src.utils.helpers import get_resource_path
        v_path = get_resource_path(VERSION_FILE)
        with open(v_path, "r") as f:
            data = json.load(f)
            return data.get("version", "0.0.0")
    except Exception as e:
        log(f"[!] Could not read local version.json: {e}", (255, 200, 100))
        return "0.0.0"


def parse_version(text):
    """'v4.3.1' -> (4, 3, 1). None when it has no numeric X.Y[.Z] part, so an
    odd tag is never mistaken for a newer release."""
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if not m:
        return None
    return tuple(int(p or 0) for p in m.groups())


def _asset_sha256(asset):
    digest = str(asset.get("digest") or "")
    if digest.lower().startswith("sha256:") and len(digest) == 71:
        return digest[7:].lower()
    return None


def _release_via_web():
    """Latest release as a minimal API-shaped dict, read from github.com
    instead of the REST API. No size/digest: the download is then checked
    against Content-Length and the minimum size only."""
    r = requests.get(f"{GITHUB_WEB}/releases/latest", timeout=CHECK_TIMEOUT,
                     allow_redirects=True)
    m = re.search(r"/releases/tag/([^/?#]+)", getattr(r, "url", "") or "")
    if r.status_code != 200 or not m:
        return None
    tag = m.group(1)
    return {
        "tag_name": tag,
        "body": f"Release notes: {GITHUB_WEB}/releases/tag/{tag}",
        "assets": [{
            "name": INSTALLER_ASSET,
            "browser_download_url": f"{GITHUB_WEB}/releases/download/{tag}/{INSTALLER_ASSET}",
        }],
    }


def _fetch_release():
    """API release JSON, or the github.com fallback when the API refuses."""
    api_problem = None
    try:
        response = requests.get(GITHUB_API, timeout=CHECK_TIMEOUT)
        if response.status_code == 200:
            return response.json()
        api_problem = f"HTTP {response.status_code}"
    except Exception as e:
        api_problem = str(e)
    try:
        data = _release_via_web()
    except Exception as e:
        data = None
        api_problem = f"{api_problem}; github.com: {e}"
    if data:
        log(f"[*] GitHub API unavailable ({api_problem}); read the latest release from github.com.",
            (255, 200, 100))
        return data
    log(f"[!] Update check failed: {api_problem}", (255, 200, 100))
    return None


def check_for_updates():
    """Check GitHub for a newer version. Returns (has_update, exe_url, version_str, changelog)"""
    global LAST_CHECK_OK
    LAST_CHECK_OK = False
    try:
        data = _fetch_release()
        if data is not None:
            LAST_CHECK_OK = True
            remote_version = data.get("tag_name", "0.0.0").replace("v", "")
            remote_parts = parse_version(remote_version)
            local_parts = parse_version(get_current_version())
            has_update = bool(remote_parts and local_parts and remote_parts > local_parts)

            if has_update:
                # Look for the Setup.exe in assets (case-insensitive)
                exe_url = None
                for asset in data.get("assets", []):
                    asset_name = asset.get("name", "").lower()
                    if asset_name.endswith(".exe") and ("setup" in asset_name or "installer" in asset_name):
                        exe_url = asset.get("browser_download_url")
                        size = asset.get("size")
                        _ASSET_META[exe_url] = {
                            "size": size if isinstance(size, int) and size > 0 else None,
                            "sha256": _asset_sha256(asset),
                        }
                        break

                if not exe_url:
                    log(f"[*] Update v{remote_version} found, but no Setup.exe asset was found on GitHub.", (255, 200, 100))

                return True, exe_url, remote_version, data.get("body", "")
    except Exception as e:
        log(f"[!] Update check failed: {e}", (255, 100, 100))
    return False, None, None, None


# ───────────────────────── install tracking ─────────────────────────

def _pending_path():
    from src.utils.config import Config
    return os.path.join(str(Config.APP_DIR), PENDING_FILE_NAME)


def _read_pending():
    try:
        with open(_pending_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_pending(data):
    try:
        os.makedirs(os.path.dirname(_pending_path()), exist_ok=True)
        with open(_pending_path(), "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as e:
        log(f"[!] Could not record pending update: {e}", (255, 200, 100))


def _clear_pending():
    try:
        os.remove(_pending_path())
    except OSError:
        pass


def _setup_log_path(version):
    return os.path.join(os.environ.get("TEMP", "."), f"FFM_Setup_{version}.log")


def _setup_log_reason(path):
    """The line(s) of an Inno Setup log that say why it stopped, or ''."""
    keys = ("Defaulting to", "EAbort", "Error", "error", "Exit code", "aborted")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = [ln.strip() for ln in f if any(k in ln for k in keys)]
        return " | ".join(lines[-3:])
    except OSError:
        return ""


def reconcile_pending_update():
    """Run once at startup: report how the last launched installer went.

    Success clears the record. A failure is logged with the reason Setup
    wrote, and the attempt count stays so auto-update stops retrying."""
    global _LAST_RESULT
    pending = _read_pending()
    if not pending:
        return None
    target = parse_version(pending.get("version"))
    current = parse_version(get_current_version())
    if target and current and current >= target:
        log(f"[+] Updated to v{get_current_version()} successfully.", (100, 255, 100))
        _LAST_RESULT = {"state": "installed", "version": get_current_version()}
        _clear_pending()
        for p in (pending.get("setup"), pending.get("log")):
            try:
                if p:
                    os.remove(p)
            except OSError:
                pass
        return "installed"
    reason = _setup_log_reason(pending.get("log") or "") or "no reason in the setup log"
    log(f"[!] Update to v{pending.get('version')} did not install "
        f"(attempt {pending.get('attempts', 1)}): {reason}", (255, 100, 100))
    _LAST_RESULT = {"state": "failed", "version": pending.get("version"),
                    "attempts": int(pending.get("attempts", 1)), "reason": reason}
    return "failed"


def auto_update_allowed(version):
    """False once silent installs of `version` failed MAX_AUTO_ATTEMPTS times."""
    pending = _read_pending() or {}
    if pending.get("version") != version:
        return True
    return int(pending.get("attempts", 0)) < MAX_AUTO_ATTEMPTS


# ───────────────────────── download + launch ─────────────────────────

def _download_verified(exe_url, new_version, progress_callback=None):
    """Stream the installer to a .part file and accept it only when it is
    complete: Content-Length, the release asset's size and SHA-256 (when
    GitHub publishes them) must all match. Returns the final path or None."""
    meta = _ASSET_META.get(exe_url, {})
    temp_dir = os.environ.get("TEMP", ".")
    final = os.path.join(temp_dir, f"Setup_FFM_{new_version}.exe")
    part = final + ".part"
    try:
        r = requests.get(exe_url, stream=True, timeout=120)
        if r.status_code != 200:
            _fail(f"Download failed: HTTP {r.status_code}")
            return None
        total = int(r.headers.get('content-length', 0) or 0)
        sha = hashlib.sha256()
        downloaded = 0
        with open(part, "wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
                    sha.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback and total > 0:
                        progress_callback(downloaded, total)

        problem = None
        if downloaded < MIN_INSTALLER_BYTES:
            problem = f"suspiciously small ({downloaded} bytes)"
        elif total and downloaded != total:
            problem = f"incomplete ({downloaded} of {total} bytes)"
        elif meta.get("size") and downloaded != meta["size"]:
            problem = f"size {downloaded} does not match the release ({meta['size']})"
        elif meta.get("sha256") and sha.hexdigest() != meta["sha256"]:
            problem = "SHA-256 does not match the release"
        if problem:
            _fail(f"Downloaded installer rejected: {problem}.")
            os.remove(part)
            return None

        os.replace(part, final)
        log(f"[+] Download complete ({downloaded} bytes, verified). Launching installer...",
            (100, 255, 100))
        return final
    except Exception as e:
        _fail(f"Download failed: {e}")
        try:
            os.remove(part)
        except OSError:
            pass
        return None


# Inno Setup flags for both Auto Update and Update Now. /VERYSILENT keeps
# this a one-click install (no wizard). /FORCECLOSEAPPLICATIONS lets Setup
# replace FFM.exe even if this process has not fully unwound yet.
_INSTALLER_ARGS = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /FORCECLOSEAPPLICATIONS"


def _launch_installer_and_exit(setup_path, new_version=None):
    """Hand the installer to the Windows shell, then exit immediately.

    ``ShellExecuteW("open", ...)`` routes through Explorer, which owns the
    user's interactive session and handles UAC. Verb is ``open`` (not
    ``runas``) because Inno Setup already carries its own UAC manifest;
    ``runas`` fails silently from background threads.

    Setup writes a log next to it and the attempt is recorded, so the next
    start can say whether the update landed (reconcile_pending_update).

    Returns False if the launch failed so the caller can keep running (UAC
    cancel, missing file, etc.). On success this never returns in production
    — ``_exit_now(0)`` runs immediately so Setup can replace FFM.exe.
    """
    import ctypes
    args = _INSTALLER_ARGS
    if new_version:
        setup_log = _setup_log_path(new_version)
        args = f'{_INSTALLER_ARGS} /LOG="{setup_log}"'
        prev = _read_pending() or {}
        attempts = int(prev.get("attempts", 0)) + 1 if prev.get("version") == new_version else 1
        _write_pending({"version": new_version, "from": get_current_version(),
                        "attempts": attempts, "log": setup_log,
                        "setup": setup_path, "ts": int(time.time())})
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "open", setup_path, args, None, 1
    )
    log(f"[*] ShellExecuteW returned: {result} (>32 = success)", (100, 255, 255))
    if result <= 32:
        _fail(f"Installer could not be started (code {result}; UAC cancelled?).")
        return False
    log("[*] Restarting app to apply update...", (100, 255, 100))
    _exit_now(0)
    return True


def _exit_now(code):
    """End this process at once so the single-instance mutex and FFM.exe are
    released before Setup checks them. os._exit runs DLL detach for every
    loaded module, and with WebView2 loaded that can keep the process alive
    long enough for Setup to see FFM as still running."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.TerminateProcess(k32.GetCurrentProcess(), code)
    except Exception:
        pass
    os._exit(code)


def download_update(exe_url, new_version, progress_callback=None):
    """Download the installer with progress reporting, verify it, then hand
    it to the Windows shell.

    Launch goes through ``ShellExecuteW("open", ...)``: a detached-cmd child
    has no station/desktop for the UAC consent prompt, so elevation silently
    failed and the installer never ran with the old batch-script approach.
    """
    if not exe_url:
        log("[!] Update URL not found.", (255, 100, 100))
        return False
    if not _UPDATE_LOCK.acquire(blocking=False):
        log("[*] An update is already being downloaded.", (255, 200, 100))
        return False
    global _LAST_ERROR
    _LAST_ERROR = ""
    try:
        log(f"[*] Downloading installer for v{new_version}...", (100, 255, 100))
        setup = _download_verified(exe_url, new_version, progress_callback)
        if not setup:
            return False
        return _launch_installer_and_exit(setup, new_version)
    finally:
        _UPDATE_LOCK.release()


def perform_silent_update(exe_url, new_version):
    """Auto Update: same verified download and launch, no progress UI."""
    if not exe_url:
        log("[!] Update URL not found. Manual update required.", (255, 100, 100))
        return False
    return download_update(exe_url, new_version)


def apply_staged_update():
    """Legacy function - not needed with Inno Setup but kept for main.pyw compatibility."""
    return False
