"""Optional one-time Kaggle login; later persistence calls are plain HTTP.

Use the installed Chrome/Edge with a dedicated persistent auth profile when
ordinary cookie readers fail. Existing-browser login is also available.
Neither mode opens a notebook.
"""

import sys
import time
import os
import shutil
import subprocess
import webbrowser
from pathlib import Path

import requests

from kaggle_extend_api.errors import AuthenticationError
from kaggle_extend_api.web_auth import save_cookie_records, save_cookie_location


def default_cookie_path():
    return Path.home() / ".kaggle" / "kaggle_extend_api_web_cookies.json"


def managed_profile_path(channel):
    return Path.home() / ".kaggle" / "kaggle_extend_api_browser" / channel


def open_existing_browser(channel, url):
    """Normal browser launch: no temporary profile or debugging arguments."""
    name = "edge" if channel == "msedge" else channel
    if sys.platform == "win32":
        relative = {"chrome": "Google/Chrome/Application/chrome.exe",
                    "edge": "Microsoft/Edge/Application/msedge.exe",
                    "firefox": "Mozilla Firefox/firefox.exe"}[name]
        for base in (os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")):
            executable = Path(base) / relative if base else None
            if executable is not None and executable.is_file():
                subprocess.Popen([str(executable), url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
    for executable in {"chrome": ("google-chrome", "chrome"), "edge": ("microsoft-edge", "msedge"),
                       "firefox": ("firefox",)}[name]:
        if shutil.which(executable) and webbrowser.get(executable).open(url):
            return
    raise AuthenticationError(f"Cannot open the selected {name} browser; open Kaggle normally and use auth web-configure")


def login_web(slug, *, channel="chrome", prompt=None, timeout=600, isolated=False, managed=False, opener=None):
    """Open normal Chrome/Edge/Firefox and detect auth without opening notebooks.

    If OS encryption prevents reading the browser, the user can export Kaggle
    cookies to the displayed external path; the same loop verifies that file.
    Managed mode keeps a dedicated Chrome/Edge auth profile outside the project;
    it automatically saves verified Kaggle cookies without an export/extension.
    """
    if isolated and managed:
        raise ValueError("select either managed or isolated login")
    if isolated or managed:
        if channel not in ("chrome", "msedge"):
            raise ValueError("managed/isolated login supports chrome or msedge; use normal mode for Firefox")
        return _login_isolated_web(slug, channel=channel, prompt=prompt, timeout=timeout, persistent=managed)
    if timeout <= 0:
        raise ValueError("login timeout must be positive")
    from kaggle_extend_api import KaggleSessionClient
    from kaggle_extend_api.browser_auth import browser_sessions, cookie_records
    from kaggle_extend_api.persistence import load_web_cookies

    (opener or open_existing_browser)(channel, "https://www.kaggle.com/account/login")
    location = default_cookie_path()
    name = "edge" if channel == "msedge" else channel
    print(f"Kaggle opened in your existing {name} browser. Sign in normally. If browser cookies cannot be read, "
          f"export only Kaggle cookies to {location}; the file will be detected automatically.", file=sys.stderr, flush=True)
    if prompt is not None:
        prompt("Complete Kaggle login or export its cookies, then press Enter. ")
    deadline = time.monotonic() + timeout
    while True:
        def sessions():
            paths = [(location, "cookie_file")]
            for path, source in paths:
                if not path.is_file():
                    continue
                try:
                    http = load_web_cookies(path)
                except AuthenticationError:
                    continue
                yield http, source
            yield from browser_sessions(name)
        for http, source in sessions():
            try:
                result = KaggleSessionClient(web_session=http).check_persistence_auth(slug)
                if source == "cookie_file":
                    result["config_file"] = save_cookie_location(location)
                else:
                    result["config_file"] = save_cookie_records(cookie_records(http), location)
                return {**result, "auth_source": source}
            except AuthenticationError:
                continue
            finally:
                http.close()
        if prompt is not None or time.monotonic() >= deadline:
            raise AuthenticationError(
                "Kaggle login could not be read/verified. The browser may protect its cookie database; "
                f"export Kaggle cookies to {location} and run auth web-configure. No credentials were saved.")
        time.sleep(min(5, max(0, deadline - time.monotonic())))


def _login_isolated_web(slug, *, channel="chrome", prompt=None, timeout=600, persistent=False):
    if timeout <= 0:
        raise ValueError("login timeout must be positive")
    try:
        from playwright.sync_api import sync_playwright, Error as PlaywrightError
    except ImportError:
        raise AuthenticationError(
            "One-time web login needs the optional dependency: pip install 'kaggle-extend-api[web-login]'. "
            "Alternatively use auth web-configure with an existing cookie export.") from None

    from kaggle_extend_api import KaggleSessionClient
    from kaggle_extend_api.browser_auth import kaggle_domain
    location = default_cookie_path()
    try:
        with sync_playwright() as playwright:
            if persistent:
                profile = managed_profile_path(channel)
                profile.mkdir(parents=True, exist_ok=True)
                context = playwright.chromium.launch_persistent_context(
                    str(profile), channel=channel, headless=False, chromium_sandbox=True)
                close_browser = context.close
            else:
                browser = playwright.chromium.launch(channel=channel, headless=False)
                context = browser.new_context()
                close_browser = browser.close
            try:
                page = context.new_page()
                page.goto("https://www.kaggle.com/account/login", wait_until="domcontentloaded")
                if prompt is not None:
                    prompt("Sign in to Kaggle in the login window, then press Enter here. No notebook is opened. ")
                else:
                    print("Sign in to Kaggle in the Chrome/Edge authentication window. Cookies are collected automatically; "
                          "no extension, manual export or notebook is needed. The ordinary browser profile is separate.",
                          file=sys.stderr, flush=True)
                deadline = time.monotonic() + timeout
                rejected = None
                while True:
                    cookies = [cookie for cookie in context.cookies(["https://www.kaggle.com/"])
                               if kaggle_domain(cookie.get("domain"))
                               and (cookie.get("expires", -1) <= 0 or cookie["expires"] > time.time())]
                    fingerprint = tuple(sorted((c["domain"], c.get("path", "/"), c["name"], c["value"], c.get("expires"))
                                               for c in cookies))
                    if prompt is None and (not cookies or fingerprint == rejected):
                        if time.monotonic() >= deadline:
                            raise AuthenticationError("Kaggle login timed out; no verified credentials were saved")
                        time.sleep(min(2, max(0, deadline - time.monotonic())))
                        continue
                    http = requests.Session()
                    try:
                        for cookie in cookies:
                            http.cookies.set(cookie["name"], cookie["value"], domain=cookie["domain"],
                                             path=cookie["path"], secure=cookie["secure"],
                                             expires=int(cookie["expires"]) if cookie["expires"] > 0 else None)
                        result = KaggleSessionClient(web_session=http).check_persistence_auth(slug)
                        break
                    except AuthenticationError:
                        rejected = fingerprint
                        if prompt is not None:
                            raise
                        if time.monotonic() >= deadline:
                            raise AuthenticationError("Kaggle login timed out; no credentials were saved") from None
                    finally:
                        http.close()
                    time.sleep(min(2, max(0, deadline - time.monotonic())))
                # Credentials stay outside the project and are saved only after
                # an actual unchanged-mode write verifies authentication.
                result["config_file"] = save_cookie_records(cookies, location)
                return result
            finally:
                close_browser()
    except PlaywrightError:
        raise AuthenticationError(
            "Cannot complete web login. Ensure the selected Chrome/Edge browser is installed, "
            "and close any other authentication window using this dedicated profile, "
            "or use auth web-configure with a cookie export.") from None
    except EOFError:
        raise AuthenticationError("Run auth web-login from an interactive terminal to complete the login") from None
