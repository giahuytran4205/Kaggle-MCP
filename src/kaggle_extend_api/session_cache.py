"""Small, atomic session-id cache outside the repository; contains no URLs/tokens.

The web account list remains authoritative. This cache lets SDK-created
sessions be reconnected after an MCP restart without web login. A missing cache
entry is never proof that no other browser/API session exists.
"""

import json
import os
import tempfile
import threading
from pathlib import Path

_lock = threading.Lock()


def cache_path():
    return Path(os.environ.get("KAGGLE_EXT_SESSION_CACHE", str(Path.home() / ".kaggle/kaggle_extend_api_sessions.json")))


def _read():
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def lookup(slug):
    with _lock:
        value = _read().get(slug)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def remember(slug, session_id):
    """Best effort after creation: a disk error must not lose a live session id."""
    staged = None
    try:
        with _lock:
            path = cache_path()
            data = _read()
            data[slug] = int(session_id)
            data = dict(list(data.items())[-100:])
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix="kea_sessions_", suffix=".tmp", delete=False) as file:
                staged = Path(file.name)
                json.dump(data, file)
            os.replace(staged, path)
        return True
    except OSError:
        return False
    finally:
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass
