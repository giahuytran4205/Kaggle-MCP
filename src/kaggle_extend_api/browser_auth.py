"""Read existing Kaggle browser cookies without opening a browser.

Only Kaggle domains are returned. Errors are classified without credential
values. No browser is closed and no elevated/shadow-copy access is attempted.
"""

import os
import sys
import threading
from pathlib import Path

import requests

from kaggle_extend_api.errors import AuthenticationError

BROWSERS = ("chrome", "edge", "firefox")
_READ_LOCK = threading.Lock()


def kaggle_domain(domain):
    host = domain.lstrip(".").lower() if isinstance(domain, str) else ""
    return host == "kaggle.com" or host.endswith(".kaggle.com")


def browser_sources(browser="auto"):
    """Use explicit Windows profile databases; other platforms use library discovery."""
    if browser not in ("auto", *BROWSERS):
        raise ValueError("web_browser must be auto, chrome, edge, or firefox")
    names = BROWSERS if browser == "auto" else (browser,)
    for name in names:
        if sys.platform == "win32" and name in ("chrome", "edge"):
            local = os.environ.get("LOCALAPPDATA")
            if not local:
                continue
            root = Path(local) / ("Google/Chrome/User Data" if name == "chrome" else "Microsoft/Edge/User Data")
            for profile in sorted(root.glob("*")):
                if profile.name != "Default" and not profile.name.startswith("Profile "):
                    continue
                for rel in ("Network/Cookies", "Cookies"):
                    database = profile / rel
                    if database.is_file():
                        yield name, database, root / "Local State"
        else:
            yield name, None, None


def _reason(exc):
    # Never interpolate third-party exception text into tool output.
    if isinstance(exc, PermissionError):
        return "access_denied"
    if isinstance(exc, FileNotFoundError):
        return "not_found"
    return "unavailable_or_encrypted"


def browser_sessions(browser="auto", *, failures=None):
    """Yield (requests.Session, source) candidates; caller must close rejects."""
    failures = failures if failures is not None else []
    try:
        import browser_cookie3
    except ImportError:
        failures.append({"source": "browser", "reason": "optional_dependency_missing"})
        return
    for name, database, key_file in browser_sources(browser):
        try:
            kwargs = {"domain_name": "kaggle.com"}
            if database is not None:
                kwargs.update(cookie_file=str(database), key_file=str(key_file))
            # Some library versions attempt a privileged volume shadow copy
            # after a locked DB. Keep extraction within ordinary user access.
            with _READ_LOCK:
                shadowcopy = getattr(browser_cookie3, "shadowcopy", None)
                try:
                    browser_cookie3.shadowcopy = None
                    jar = getattr(browser_cookie3, name)(**kwargs)
                finally:
                    browser_cookie3.shadowcopy = shadowcopy
            session = requests.Session()
            for cookie in jar:
                if kaggle_domain(cookie.domain) and not cookie.is_expired():
                    session.cookies.set_cookie(cookie)
            if not session.cookies:
                session.close()
                failures.append({"source": name, "reason": "no_valid_kaggle_cookies"})
                continue
            yield session, name
        except Exception as exc:  # browser/OS decrypt errors vary across platforms
            failures.append({"source": name, "reason": _reason(exc)})


def cookie_records(session):
    """Export only valid Kaggle cookies from a verified session."""
    return [{"name": cookie.name, "value": cookie.value, "domain": cookie.domain,
             "path": cookie.path, "secure": cookie.secure,
             "expires": cookie.expires if cookie.expires is not None else -1,
             "httpOnly": cookie.has_nonstandard_attr("HttpOnly")}
            for cookie in session.cookies if kaggle_domain(cookie.domain) and not cookie.is_expired()]


def auth_failure(failures):
    detail = ", ".join(f"{item['source']}: {item['reason']}" for item in failures)
    return AuthenticationError(
        "Kaggle rejected SDK authentication and no usable browser login was found"
        + (f" ({detail})" if detail else "")
        + ". Run kaggle-ext auth web-auto --slug owner/notebook in an interactive terminal "
        "to sign in normally. No notebook page or compute session is needed.")
