"""Atomic private JSON and cross-process credential locking."""
import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="kea_", suffix=".tmp", delete=False) as out:
            staged = Path(out.name)
            json.dump(data, out, indent=2)
        os.replace(staged, path)
        try:
            path.chmod(0o600)
        except OSError:
            pass
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


@contextmanager
def file_lock(path, timeout=75):
    """Serialize refresh/login/logout across MCP and CLI processes."""
    path = Path(str(path) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as out:
        if out.tell() == 0:
            out.write(b"0")
            out.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                out.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(out.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(out.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise OSError("Timed out waiting for credential lock") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            out.seek(0)
            if os.name == "nt":
                msvcrt.locking(out.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(out.fileno(), fcntl.LOCK_UN)
