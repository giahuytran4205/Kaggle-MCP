"""Transfer files without routing their contents through MCP or kernel logs."""

import base64
import hashlib
import json
import time
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

import requests

from kaggle_extend_api._transfer_http import TransferFailure, download, upload
from kaggle_extend_api.errors import ToolError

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


def _upload_jupyter(tools, source, path, timeout, on_event):
    stage = f"kaggle-transfer-{uuid.uuid4().hex}.bin"
    deadline = time.monotonic() + timeout
    digest = hashlib.sha256()
    size = 0

    with Path(source).open("rb") as stream:
        chunk = stream.read(1024 * 1024)
        number = 1
        try:
            while True:
                next_chunk = stream.read(1024 * 1024)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TransferFailure("Jupyter upload exceeded its deadline")
                body = {"type": "file", "format": "base64", "content": base64.b64encode(chunk).decode("ascii")}
                if next_chunk or number > 1:
                    body["chunk"] = number if next_chunk else -1
                with tools._req("PUT", tools._contents_path(stage), json=body,
                                timeout=min(remaining, tools.timeout), allow_redirects=False) as response:
                    if response.status_code not in (200, 201):
                        raise TransferFailure(f"Jupyter upload failed (HTTP {response.status_code})")
                digest.update(chunk)
                size += len(chunk)
                if not next_chunk:
                    break
                chunk = next_chunk
                number += 1
            on_event({"type": "jupyter_staged", "bytes": size, "path": stage})
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransferFailure("Jupyter upload exceeded its deadline")
        except (OSError, ToolError, TransferFailure):
            try:
                tools.delete_file(stage)
            except ToolError:
                pass
            raise
    expected = {"bytes": size, "sha256": digest.hexdigest()}
    return _run_remote(tools, "commit", path, None, remaining, expected, on_event, staging=stage)


def transfer(tools, direction, path, local, *, relay=None, timeout=900, on_event):
    start = time.monotonic()
    try:
        if relay is None and direction == "upload":
            result = _upload_jupyter(tools, local, path, timeout, on_event)
        elif relay is None:
            url = tools.base_url + "/files/" + quote(path, safe="/") + "?download=1"
            result = download(url, local, timeout)
        else:
            put_url, get_url = relay
            if direction == "upload":
                expected = upload(put_url, local, timeout)
                on_event({"type": "relay_staged", "bytes": expected["bytes"]})
                result = _run_remote(tools, "download", path, get_url, timeout, expected, on_event)
            else:
                expected = _run_remote(tools, "upload", path, put_url, timeout, None, on_event)
                on_event({"type": "relay_staged", "bytes": expected["bytes"]})
                result = download(get_url, local, timeout, expected)
    except TransferFailure as exc:
        raise ToolError(str(exc)) from None
    except (requests.RequestException, OSError, ValueError):
        raise ToolError("Transfer I/O failed. Check the file, session, and relay availability.") from None
    return {**result, "direction": direction, "path": path, "local": str(local),
            "transport": "relay" if relay else "jupyter", "elapsed_seconds": round(time.monotonic() - start, 3)}
