"""Atomic account-scoped session ids outside the repo; no signed URLs/tokens."""
import json
import os
import threading
from pathlib import Path
from kaggle_extend_api.storage import atomic_json, file_lock

_lock = threading.Lock()


def cache_path():
    return Path(os.environ.get("KAGGLE_EXT_SESSION_CACHE", str(Path.home() / ".kaggle/kaggle_extend_api_sessions.json")))


def _read():
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def lookup(slug, account="default"):
    with _lock:
        value = _read().get(account + ":" + slug)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def remember(slug, session_id, account="default"):
    """Best effort: disk failure must not lose a newly created session id."""
    try:
        with _lock, file_lock(cache_path()):
            data = _read()
            data[account + ":" + slug] = int(session_id)
            atomic_json(cache_path(), dict(list(data.items())[-100:]))
        return True
    except OSError:
        return False
