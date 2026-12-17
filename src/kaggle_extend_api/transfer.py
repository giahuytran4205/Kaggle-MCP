"""Transfer files without routing their contents through MCP or kernel logs."""

import base64
import hashlib
import json
import os
import time
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import requests

from kaggle_extend_api._transfer_http import TransferFailure, download, upload
from kaggle_extend_api.errors import ToolError
from kaggle_extend_api.tools import JupyterHTTPError

_REMOTE = """
try:
    base = Path("/kaggle/working").resolve()
    target = (base / path).resolve()
    if not target.is_relative_to(base) or target == base:
        raise TransferFailure("Remote file must be inside /kaggle/working")
    if action == "commit":
        staged = base / staging
        try:
            with staged.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                result = {"bytes": os.fstat(stream.fileno()).st_size, "sha256": digest}
            if result != expected:
                raise TransferFailure("Staged Jupyter upload failed its size or SHA-256 check")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    elif action == "upload":
        result = upload(url, target, timeout)
    else:
        result = download(url, target, timeout, expected)
    print(json.dumps({"result": result}))
except TransferFailure as exc:
    print(json.dumps({"error": str(exc)}))
except requests.RequestException:
    print(json.dumps({"error": "Relay unreachable. Check Kaggle Internet and relay availability."}))
except (OSError, ValueError):
    print(json.dumps({"error": "Transfer failed while accessing a file or reading the relay response."}))
"""


class TransferUncertain(ToolError):
    """The kernel may still be transferring data."""


def remote_file(path):
    path = str(path)
    if path.startswith("/kaggle/working/"):
        path = path.removeprefix("/kaggle/working/")
    relative = PurePosixPath(path)
    if relative.is_absolute() or relative == PurePosixPath(".") or ".." in relative.parts or "\\" in path or "\x00" in path:
        raise ValueError("Provide a file path relative to /kaggle/working")
    return relative.as_posix()


def relay_urls(descriptor):
    try:
        config = json.loads(Path(descriptor).expanduser().read_text(encoding="utf-8-sig"))
        put, get = config["put_url"], config["get_url"]
        for url in (put, get):
            if not isinstance(url, str):
                raise ValueError
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.fragment:
                raise ValueError
    except (OSError, TypeError, ValueError, KeyError):
        raise ValueError("Relay descriptor must contain valid HTTPS put_url and get_url values") from None
    return put, get


def _run_remote(tools, action, path, url, timeout, expected, on_event, *, staging=None):
    source = Path(__file__).with_name("_transfer_http.py").read_text(encoding="utf-8")
    program = "import json\n" + source + _REMOTE
    args = {"action": action, "path": path, "url": url, "timeout": timeout, "expected": expected, "staging": staging}
    # Relay URLs stay outside history and job events. Retain only execution IDs.
    code = f"exec({program!r}, {args!r})"

    def event(event):
        if event.get("type") == "submitted":
            on_event(event)

    try:
        reply = tools.execute(code, timeout=timeout + 5, store_history=False, on_event=event)
    except ToolError:
        raise TransferUncertain("Kernel connection failed during transfer. Reconnect or stop it before retrying.") from None
    if reply["status"] != "ok":
        raise TransferUncertain("Kernel did not finish the transfer. Reconnect or stop it before retrying.")
    try:
        response = json.loads(reply["stdout"].splitlines()[-1])
        if "error" in response:
            raise TransferFailure(response["error"])
        result = response["result"]
        if not isinstance(result["bytes"], int) or len(result["sha256"]) != 64:
            raise ValueError
    except (KeyError, ValueError, TypeError, IndexError):
        raise TransferFailure("Kernel returned an invalid transfer result") from None
    return result


_JUPYTER_CHUNK_BYTES = 8 * 1024 * 1024
_JUPYTER_FALLBACK_BYTES = 1024 * 1024


def _stage_jupyter(tools, source, deadline, chunk_bytes):
    stage = f"kaggle-transfer-{uuid.uuid4().hex}.bin"
    digest = hashlib.sha256()
    uploaded = 0
    attempted = False
    try:
        with Path(source).open("rb") as stream:
            info = os.fstat(stream.fileno())
            parts = max(1, (info.st_size + chunk_bytes - 1) // chunk_bytes)
            for part in range(1, parts + 1):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransferFailure("Jupyter upload exceeded its deadline")
                count = min(info.st_size - uploaded, chunk_bytes)
                chunk = stream.read(count)
                if len(chunk) != count:
                    raise TransferFailure("Local file changed during upload")
                body = {"type": "file", "format": "base64", "content": base64.b64encode(chunk).decode("ascii")}
                if parts > 1:
                    body["chunk"] = -1 if part == parts else part
                attempted = True
                with tools._req("PUT", tools._contents_path(stage), json=body,
                                timeout=min(remaining, tools.timeout), allow_redirects=False) as response:
                    if response.status_code not in (200, 201):
                        raise JupyterHTTPError("PUT", "", response.status_code, "Jupyter staging rejected a file chunk")
                digest.update(chunk)
                uploaded += count
            after = os.fstat(stream.fileno())
            if (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns):
                raise TransferFailure("Local file changed during upload")
            if time.monotonic() >= deadline:
                raise TransferFailure("Jupyter upload exceeded its deadline")
        return stage, {"bytes": uploaded, "sha256": digest.hexdigest()}
    except (OSError, ToolError, TransferFailure) as exc:
        if attempted and (uploaded or not isinstance(exc, JupyterHTTPError) or exc.status != 413):
            try:
                tools.delete_file(stage)
            except ToolError:
                pass
        raise


def _upload_jupyter(tools, source, path, timeout, on_event):
    deadline = time.monotonic() + timeout
    chunk_bytes = _JUPYTER_CHUNK_BYTES
    try:
        stage, expected = _stage_jupyter(tools, source, deadline, chunk_bytes)
    except JupyterHTTPError as exc:
        if exc.status != 413:
            raise
        chunk_bytes = _JUPYTER_FALLBACK_BYTES
        on_event({"type": "jupyter_chunk_retry", "chunk_bytes": chunk_bytes})
        stage, expected = _stage_jupyter(tools, source, deadline, chunk_bytes)
    on_event({"type": "jupyter_staged", "bytes": expected["bytes"], "path": stage, "chunk_bytes": chunk_bytes})
    return _run_remote(tools, "commit", path, None, max(1, deadline - time.monotonic()), expected, on_event, staging=stage)


def transfer(tools, direction, path, local, *, relay=None, timeout=900, on_event):
    start = time.monotonic()
    relay_stages = None
    try:
        if relay is None and direction == "upload":
            result = _upload_jupyter(tools, local, path, timeout, on_event)
        elif relay is None:
            result = tools.download_file(path, local, timeout=timeout)
        else:
            put_url, get_url = relay
            if direction == "upload":
                expected = upload(put_url, local, timeout)
            else:
                expected = _run_remote(tools, "upload", path, put_url, timeout, None, on_event)
            staged = time.monotonic()
            on_event({"type": "relay_staged", "bytes": expected["bytes"], "put_seconds": round(staged - start, 3)})
            if direction == "upload":
                result = _run_remote(tools, "download", path, get_url, timeout, expected, on_event)
            else:
                result = download(get_url, local, timeout, expected)
            relay_stages = {"put_seconds": round(staged - start, 3),
                            "get_seconds": round(time.monotonic() - staged, 3)}
    except TransferFailure as exc:
        raise ToolError(str(exc)) from None
    except (requests.RequestException, OSError, ValueError):
        raise ToolError("Transfer I/O failed. Check the file, session, and relay availability.") from None
    elapsed = time.monotonic() - start
    result.update(direction=direction, path=path, local=str(local), transport="relay" if relay else "jupyter",
                  elapsed_seconds=round(elapsed, 3), throughput_mib_s=round(result["bytes"] / (1024 ** 2 * elapsed), 2))
    if relay_stages is not None:
        result.update(relay_stages)
    return result
