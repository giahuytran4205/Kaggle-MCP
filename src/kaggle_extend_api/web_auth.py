"""Remember the location of web credentials outside the project.

The config contains a file path only, never cookie/token contents.
"""

import json
import os
import tempfile
from pathlib import Path

from kaggle_extend_api.errors import AuthenticationError


def config_path():
    return Path.home() / ".kaggle" / "kaggle_extend_api_web.json"


def configured_cookie_file():
    env_path = os.environ.get("KAGGLE_WEB_COOKIES_FILE")
    if env_path:
        return env_path
    path = config_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        location = data.get("cookies_file") if isinstance(data, dict) else None
        if not isinstance(location, str) or not location:
            raise ValueError()
        return location
    except (OSError, ValueError):
        raise AuthenticationError("Invalid saved web-auth configuration; run kaggle-ext auth web-configure again") from None


def save_cookie_location(cookie_file):
    location = str(Path(cookie_file).expanduser().resolve(strict=True))
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cookies_file": location}, indent=2) + "\n", encoding="utf-8")
    return str(path)


def web_auth_status():
    location = configured_cookie_file()
    return {"configured": bool(location), "cookies_file": location,
            "file_exists": bool(location and Path(location).is_file())}


def save_cookie_records(cookies, location):
    """Save an already verified session atomically outside the project."""
    location = Path(location)
    location.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=location.parent,
                                         prefix="kea_web_auth_", suffix=".tmp", delete=False) as out:
            staged = Path(out.name)
            json.dump({"cookies": cookies}, out)
        os.replace(staged, location)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return save_cookie_location(location)


def auto_web_auth(slug, *, browser="auto", interactive=True):
    """Try SDK/saved/browser auth, then collect cookies from one-time Chrome login."""
    from kaggle_extend_api import KaggleSessionClient
    from kaggle_extend_api.browser_auth import cookie_records
    from kaggle_extend_api.web_login import default_cookie_path, login_web

    client = KaggleSessionClient(web_browser=browser)
    try:
        result = client.check_persistence_auth(slug)
    except AuthenticationError:
        if not interactive:
            raise
        channel = {"edge": "msedge", "firefox": "firefox"}.get(browser, "chrome")
        result = login_web(slug, channel=channel, managed=channel != "firefox")
        return {**result, "auth_source": "managed_browser_login" if channel != "firefox" else "browser_login"}
    result["auth_source"] = client._web_auth_source
    if client._web_auth_source in ("chrome", "edge", "firefox"):
        try:
            result["config_file"] = save_cookie_records(cookie_records(client._web_session), default_cookie_path())
        finally:
            client._web_session.close()
    return result
