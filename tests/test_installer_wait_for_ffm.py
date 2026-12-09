"""The installer must not use AppMutex: under /SUPPRESSMSGBOXES its prompt
answers Cancel and aborted in-app updates while the old FFM was exiting."""
import os
import re

ISS = os.path.join(os.path.dirname(__file__), "..", "installer.iss")


def _iss():
    with open(ISS, encoding="utf-8") as f:
        return f.read()


def test_no_app_mutex_directive():
    assert not re.search(r"^\s*AppMutex\s*=", _iss(), re.MULTILINE)


def test_setup_waits_for_ffm():
    s = _iss()
    assert "FFlagManager_SingleInstance_Mutex" in s
    assert "Result := WaitForFFMToClose(WizardSilent);" in s
    assert "taskkill.exe" in s
