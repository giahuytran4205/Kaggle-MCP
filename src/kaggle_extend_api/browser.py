"""Open the ordinary browser for OAuth only; never read browser cookies."""
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from kaggle_extend_api.errors import AuthenticationError


def open_existing_browser(channel, url):
    if channel != "chrome":
        raise ValueError("Only Chrome is explicitly supported; default browser is the fallback")
    if sys.platform == "win32":
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            executable = Path(base) / "Google/Chrome/Application/chrome.exe" if base else None
            if executable and executable.is_file():
                subprocess.Popen([str(executable), url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
    for executable in ("google-chrome", "chrome"):
        if shutil.which(executable) and webbrowser.get(executable).open(url):
            return
    raise AuthenticationError("Chrome unavailable; use default browser")
