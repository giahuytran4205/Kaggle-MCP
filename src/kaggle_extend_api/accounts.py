"""Named local accounts; metadata never contains tokens or proxy URLs."""
import json
import os
import re
from pathlib import Path

from kaggle_extend_api.storage import atomic_json, file_lock
from kaggle_extend_api.errors import LoginRequired


def account_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", name):
        raise ValueError("account must be 1..48 letters/digits/_/- (no paths)")
    return name.lower()


def root():
    return Path(os.environ.get("KAGGLE_EXT_ACCOUNTS_DIR", str(Path.home() / ".kaggle/extend/accounts")))


def _path():
    return root() / "accounts.json"


def _metadata():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def selected():
    return account_name(_metadata().get("active", "default"))


def credential_path(account):
    account = account_name(account)
    if account == "default":
        from kaggle_extend_api.auth import DEFAULT_CREDENTIALS_FILE
        return Path(os.path.expanduser(DEFAULT_CREDENTIALS_FILE))
    return root() / (account + ".json")


def ensure_enabled(account):
    if _metadata().get("profiles", {}).get(account, {}).get("logged_out"):
        raise LoginRequired(f"Account {account} is logged out; login to this account again")


def register(account, username, *, activate=True):
    account = account_name(account)
    with file_lock(_path()):
        data = _metadata()
        profile = data.setdefault("profiles", {}).setdefault(account, {})
        profile.update(username=username, logged_out=False)
        if activate:
            data["active"] = account
        atomic_json(_path(), data)


def list_accounts():
    data = _metadata()
    names = set(data.get("profiles", {}))
    if credential_path("default").is_file():
        names.add("default")
    items = []
    for name in sorted(names):
        profile = data.get("profiles", {}).get(name, {})
        path = credential_path(name)
        username = profile.get("username")
        if not username and path.is_file():
            try:
                username = json.loads(path.read_text(encoding="utf-8")).get("username")
            except (OSError, ValueError, AttributeError):
                pass
        item = {"account": name, "username": username,
                "logged_in": path.is_file() and not profile.get("logged_out", False)}
        if profile.get("display_name"):
            item["display_name"] = profile["display_name"]
        items.append(item)
    return {"active_account": selected(), "accounts": items}


def set_display_name(account, display_name):
    """Update the dashboard label without changing the account identifier."""
    account = account_name(account)
    if not isinstance(display_name, str):
        raise ValueError("Invalid display name")
    display_name = display_name.strip()
    if len(display_name) > 64 or (display_name and not display_name.isprintable()):
        raise ValueError("Invalid display name")
    with file_lock(_path()):
        data = _metadata()
        profiles = data.setdefault("profiles", {})
        if account not in profiles and (account != "default" or not credential_path(account).is_file()):
            raise ValueError("Unknown account")
        profile = profiles.setdefault(account, {})
        if display_name:
            profile["display_name"] = display_name
        else:
            profile.pop("display_name", None)
        atomic_json(_path(), data)
    return {"account": account, "display_name": display_name}


def use(account):
    account = account_name(account)
    ensure_enabled(account)
    if not credential_path(account).is_file() and account != "default":
        raise LoginRequired(f"Account {account} has no login")
    with file_lock(_path()):
        data = _metadata()
        data["active"] = account
        atomic_json(_path(), data)
    return {"active_account": account}


def logout(account):
    """Remove this local OAuth login, without revoking other CLI/browser grants."""
    account = account_name(account)
    path = credential_path(account)
    with file_lock(path):
        path.unlink(missing_ok=True)
        with file_lock(_path()):
            data = _metadata()
            data.setdefault("profiles", {}).setdefault(account, {})["logged_out"] = True
            atomic_json(_path(), data)
    return {"account": account, "status": "logged_out", "remote_sessions_stopped": False,
            "note": "Local credentials removed. Remote compute is unchanged; running jobs may finish. Login to reconnect. No remote grant was revoked."}
