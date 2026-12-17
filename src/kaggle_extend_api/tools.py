"""JupyterTools: use the live Jupyter server inside a Kaggle session.

The session's ``jupyter_url`` (``https://.../k/<session_id>/<jwt>/proxy``) is a
signed proxy: every jupyter-server REST endpoint and websocket channel works
against it with no further authentication. These tools cover the useful subset:

* code execution (websocket kernel channels),
* kernel management (list/start/interrupt/restart/kill),
* file management via the contents API (list/get/put/delete),
* a keepalive loop to defeat the idle shutdown timer.
"""

import base64
import json
import os
import re
import time
import uuid
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode

import requests
import websocket

from kaggle_extend_api._transfer_http import DownloadHTTPError, TransferFailure, download
from kaggle_extend_api.errors import ToolError

DEFAULT_KERNEL_NAME = "python3"
_CHANNEL_SERVER_RE = re.compile(r"^(wss?)://(.*?)/proxy", re.IGNORECASE)
_CHANNEL_KERNEL_RE = re.compile(r"kernels/([0-9a-f-]+)/channels", re.IGNORECASE)


class JupyterHTTPError(ToolError):
    def __init__(self, method, path, status, detail):
        super().__init__(f"{method} {path} -> {status}: {detail}")
        self.status = status
        self.detail = detail


class _ContentsUpload:
    """Produce a sized Jupyter JSON body without buffering the entire file."""

    _PREFIX = b'{"type":"file","format":"base64","content":"'
    _SUFFIX = b'"}'
    _BLOCK = 3 * 256 * 1024

    def __init__(self, stream):
        self.stream = stream
        info = os.fstat(stream.fileno())
        self.size = info.st_size
        self.modified = info.st_mtime_ns

    def __len__(self):
        return len(self._PREFIX) + 4 * ((self.size + 2) // 3) + len(self._SUFFIX)

    def __iter__(self):
        yield self._PREFIX
        remaining = self.size
        while remaining:
            count = min(remaining, self._BLOCK)
            chunk = self.stream.read(count)
            if len(chunk) != count:
                raise ToolError("Local file changed during upload")
            yield base64.b64encode(chunk)
            remaining -= count
        after = os.fstat(self.stream.fileno())
        if (after.st_size, after.st_mtime_ns) != (self.size, self.modified):
            raise ToolError("Local file changed during upload")
        yield self._SUFFIX


def _cell_source(cell: Dict[str, Any]) -> str:
    source = cell.get("source", "")
    return source if isinstance(source, str) else "".join(source)


def parse_channels_url(channels_url: str):
    """Parse a browser-copied channels URL into ``(base_url, kernel_id)``."""
    match = _CHANNEL_SERVER_RE.match(channels_url)
    if not match:
        raise ToolError(
            "Not a Kaggle channels URL; expected "
            "wss://.../proxy/api/kernels/<id>/channels?..."
        )
    scheme = "https" if match.group(1).lower() == "wss" else "http"
    base_url = f"{scheme}://{match.group(2)}/proxy"
    kernel = _CHANNEL_KERNEL_RE.search(channels_url)
    return base_url, (kernel.group(1) if kernel else None)


class JupyterTools:
    """Synchronous Jupyter tools bound to one session server."""

    def __init__(self, base_url: str, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/proxy"):
            raise ToolError(
                "base_url must be a Kaggle session proxy URL ending in /proxy "
                f"(got {base_url!r})"
            )
        self.timeout = timeout
        self._http = requests.Session()

    # ------------------------------------------------------------------
    # server / kernels
    # ------------------------------------------------------------------

    def server_info(self) -> Dict[str, Any]:
        return self._req("GET", "/api").json()

    def list_kernels(self) -> List[Dict[str, Any]]:
        return self._req("GET", "/api/kernels").json()

    def list_sessions(self) -> List[Dict[str, Any]]:
        return self._req("GET", "/api/sessions").json()

    def start_kernel(self, name: str = DEFAULT_KERNEL_NAME) -> Dict[str, Any]:
        return self._req("POST", "/api/kernels", json={"name": name}).json()

    def interrupt_kernel(self, kernel_id: str) -> None:
        self._req("POST", f"/api/kernels/{kernel_id}/interrupt")

    def restart_kernel(self, kernel_id: str) -> None:
        self._req("POST", f"/api/kernels/{kernel_id}/restart")

    def kill_kernel(self, kernel_id: str) -> None:
        self._req("DELETE", f"/api/kernels/{kernel_id}")

    def _ensure_kernel(self, name: str = DEFAULT_KERNEL_NAME) -> str:
        kernels = self.list_kernels()
        usable = [
            k
            for k in kernels
            if k.get("name") == name and k.get("execution_state") != "busy"
        ]
        if usable:
            return usable[0]["id"]
        return self.start_kernel(name)["id"]

    # ------------------------------------------------------------------
    # code execution
    # ------------------------------------------------------------------

    def execute(
        self,
        code: str,
        *,
        timeout: float = 300.0,
        kernel_id: Optional[str] = None,
        store_history: bool = True,
        on_event=None,
    ) -> Dict[str, Any]:
        """Execute code and return a normalized reply.

        Returns ``{"status", "execution_count", "outputs", "stdout", "stderr",
        "error"}`` where ``outputs`` follows the nbformat output schema.
        """
        if timeout <= 0:
            raise ToolError("timeout must be positive")
        kernel_id = kernel_id or self._ensure_kernel()
        ws_url = self._ws_url(kernel_id)
        client_session = str(uuid.uuid4())
        msg_id = str(uuid.uuid4())

        try:
            ws = websocket.create_connection(
                ws_url,
                timeout=min(timeout, 60.0),
                origin=self.base_url,
            )
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"Cannot open kernel channels {ws_url}: {exc}") from exc

        request = {
            "header": {
                "msg_id": msg_id,
                "msg_type": "execute_request",
                "version": "5.3",
                "session": client_session,
                "username": "kaggle-extend-api",
                "date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
            "parent_header": {},
            "metadata": {},
            "content": {
                "code": code,
                "silent": False,
                "store_history": store_history,
                "user_expressions": {},
                "allow_stdin": False,
                "stop_on_error": True,
            },
            "channel": "shell",
            "buffers": [],
        }

        outputs: List[Dict[str, Any]] = []
        stdout_parts: List[str] = []
        stderr_parts: List[str] = []
        reply: Optional[Dict[str, Any]] = None
        error: Optional[Dict[str, Any]] = None
        idle_seen = False  # iopub idle may arrive BEFORE the shell reply

        try:
            ws.send(json.dumps(request))
            if on_event:
                on_event({"type": "submitted", "kernel_id": kernel_id, "message_id": msg_id})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    ws.settimeout(max(0.001, min(deadline - time.monotonic(), 60.0)))
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    break
                msg = json.loads(raw)
                header = msg.get("header") or {}
                parent = (msg.get("parent_header") or {}).get("msg_id")
                msg_type = header.get("msg_type")
                content = msg.get("content") or {}

                if msg.get("channel") == "shell" and parent == msg_id \
                        and msg_type == "execute_reply":
                    if on_event:
                        on_event({"type": "execute_reply", "status": content.get("status")})
                    reply = content
                    if content.get("status") == "error":
                        error = {
                            "ename": content.get("ename"),
                            "evalue": content.get("evalue"),
                            "traceback": content.get("traceback") or [],
                        }
                    if idle_seen:
                        break
                    continue

                if msg.get("channel") != "iopub" or parent != msg_id:
                    continue

                if on_event:
                    if msg_type == "stream":
                        on_event({"type": "stream", "stream": content.get("name", "stdout"), "text": content.get("text", "")})
                    elif msg_type in ("execute_result", "display_data", "update_display_data"):
                        data = content.get("data") or {}
                        text = data.get("text/plain", "")
                        if isinstance(text, list):
                            text = "".join(text)
                        rich = sorted(key for key in data if key != "text/plain")
                        if rich:
                            text += "\n[Rich output omitted: " + ", ".join(rich) + "]"
                        on_event({"type": msg_type, "text": text + "\n", "_mime": data,
                                  "_display": (content.get("transient") or {}).get("display_id")})
                    elif msg_type == "clear_output":
                        on_event({"type": msg_type, "wait": content.get("wait", False)})
                    elif msg_type == "error":
                        on_event({"type": "error", "text": "\n".join(content.get("traceback") or []) or
                                  f"{content.get('ename', 'Error')}: {content.get('evalue', '')}"})
                    elif msg_type == "status":
                        on_event({"type": "kernel_status", "state": content.get("execution_state")})

                if msg_type == "stream":
                    text = content.get("text", "")
                    if content.get("name") == "stderr":
                        stderr_parts.append(text)
                    else:
                        stdout_parts.append(text)
                elif msg_type == "execute_result":
                    outputs.append({
                        "output_type": "execute_result",
                        "execution_count": content.get("execution_count"),
                        "data": content.get("data") or {},
                        "metadata": content.get("metadata") or {},
                    })
                elif msg_type == "display_data":
                    outputs.append({
                        "output_type": "display_data",
                        "data": content.get("data") or {},
                        "metadata": content.get("metadata") or {},
                    })
                elif msg_type == "error":
                    error = error or {
                        "ename": content.get("ename"),
                        "evalue": content.get("evalue"),
                        "traceback": content.get("traceback") or [],
                    }
                    outputs.append({
                        "output_type": "error",
                        "ename": content.get("ename"),
                        "evalue": content.get("evalue"),
                        "traceback": content.get("traceback") or [],
                    })
                elif msg_type == "status" and content.get("execution_state") == "idle":
                    idle_seen = True
                    if reply is not None:
                        break
        except websocket.WebSocketException as exc:
            raise ToolError(f"Kernel channels error: {exc}") from exc
        finally:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass

        if (reply is None or not idle_seen) and error is None:
            error = {
                "ename": "KernelTimeout",
                "evalue": f"Execution did not complete (execute_reply and idle) within {timeout:g}s",
                "traceback": [],
            }
        elif reply and reply.get("status") != "ok" and error is None:
            error = {"ename": "KernelAborted", "evalue": f"Execution status: {reply.get('status')}", "traceback": []}
        status = "error" if error else "ok"
        return {
            "status": status,
            "execution_count": (reply or {}).get("execution_count"),
            "outputs": outputs,
            "stdout": "".join(stdout_parts),
            "stderr": "".join(stderr_parts),
            "error": error,
        }

    # ------------------------------------------------------------------
    # files (jupyter contents API)
    # ------------------------------------------------------------------

    def list_files(self, path: str = "/") -> Dict[str, Any]:
        """List a directory. Paths are relative to the session's working
        directory (``/kaggle/working`` in the container)."""
        return self._req("GET", self._contents_path(path)).json()

    def download_file(self, remote_path, local_path, *, timeout=None):
        """Stream exact bytes through Jupyter's file endpoint."""
        path = self._contents_path(remote_path).removeprefix("/api/contents/")
        return download(f"{self.base_url}/files/{path}?download=1", local_path,
                        self.timeout if timeout is None else timeout, get=self._http.get)

    def get_file(self, remote_path: str, local_path: Optional[str] = None) -> str:
        """Download a file, preserving the Contents API's notebook serialization."""
        local_path = local_path or os.path.basename(remote_path)
        if not remote_path.lower().endswith(".ipynb") and ".." not in remote_path.split("/"):
            try:
                self.download_file(remote_path, local_path)
                return local_path
            except DownloadHTTPError as exc:
                if not 300 <= exc.status < 400 and exc.status not in (400, 401, 403, 404, 405, 501):
                    raise ToolError(str(exc)) from None
            except (TransferFailure, requests.RequestException, ValueError) as exc:
                message = str(exc) if isinstance(exc, TransferFailure) else "Jupyter file download failed"
                raise ToolError(message) from None
        model = self._req("GET", self._contents_path(remote_path, content="1")).json()
        content = model.get("content")
        if content is None:
            raise ToolError(f"{remote_path!r} has no content (truncated?)")
        if model.get("format") == "base64":
            data = base64.b64decode(content)
        elif model.get("type") == "notebook":
            data = json.dumps(model["content"], indent=1).encode("utf-8")
        else:  # text / string payloads come back as plain unicode
            data = content.encode("utf-8")
        with open(local_path, "wb") as fh:
            fh.write(data)
        return local_path

    def put_file(self, local_path: str, remote_path: Optional[str] = None) -> str:
        """Upload a local file through a single streaming Contents API request."""
        remote_path = remote_path or os.path.basename(local_path)
        with open(local_path, "rb") as stream:
            data = _ContentsUpload(stream)
            path = self._contents_path(remote_path)
            with self._req("PUT", path, data=data, headers={"Content-Type": "application/json"},
                           allow_redirects=False) as response:
                if not 200 <= response.status_code < 300:
                    raise JupyterHTTPError("PUT", path, response.status_code, "Unexpected upload response")
        return remote_path

    def read_text(self, remote_path: str, *, max_bytes: int = 2_000_000) -> str:
        """Read a small UTF-8 text file. Download large/binary files instead."""
        metadata = self._req("GET", self._contents_path(remote_path, content="0")).json()
        if metadata.get("type") != "file":
            raise ToolError("read_text requires a file; use notebook methods for .ipynb")
        size = metadata.get("size")
        if size is None or size > max_bytes:
            raise ToolError("File size is unknown or exceeds text read limit; download it instead")
        model = self._req("GET", self._contents_path(remote_path, content="1", format="text")).json()
        text = model.get("content")
        if model.get("format") != "text" or not isinstance(text, str):
            raise ToolError("File is not text; download it instead")
        if len(text.encode("utf-8")) > max_bytes:
            raise ToolError("File exceeds text read limit; download it instead")
        return text

    def write_text(self, remote_path: str, text: str) -> None:
        """Write UTF-8 text directly without staging a local file."""
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        self._req("PUT", self._contents_path(remote_path),
                  json={"type": "file", "format": "text", "content": text})

    def delete_file(self, remote_path: str) -> None:
        try:
            self._req("DELETE", self._contents_path(remote_path))
        except JupyterHTTPError as exc:
            # Some Kaggle images reject Contents DELETE even for existing files.
            if "send2trash" not in exc.detail and not (
                exc.status == 400 and exc.detail.strip().lower() == "not found"
            ):
                raise
            relative = remote_path.lstrip("/").removeprefix("kaggle/working/")
            code = (
                "from pathlib import Path\n"
                "base = Path('/kaggle/working').resolve()\n"
                f"target = base / {relative!r}\n"
                "if not target.parent.resolve().is_relative_to(base):\n"
                "    raise ValueError('File must be inside /kaggle/working')\n"
                "target.unlink()\n"
            )
            reply = self.execute(f"exec({code!r}, {{}})", timeout=60, store_history=False)
            if reply["status"] != "ok":
                error = reply.get("error") or {}
                raise ToolError(f"Cannot delete {remote_path!r}: {error.get('evalue') or 'kernel operation failed'}") from exc

    # ------------------------------------------------------------------
    # notebook editing (contents API, type=notebook)
    # ------------------------------------------------------------------

    def get_notebook(self, path: str) -> Dict[str, Any]:
        """Read a .ipynb in the session as an nbformat dict."""
        model = self._req("GET", self._contents_path(path, content="1")).json()
        if model.get("type") != "notebook":
            raise ToolError(f"{path!r} is a {model.get('type')!r}, not a notebook")
        return model["content"]

    def save_notebook(self, notebook: Dict[str, Any], path: str) -> None:
        """Write an nbformat dict back to the session."""
        self._req("PUT", self._contents_path(path), json={
            "type": "notebook",
            "content": notebook,
        })

    @staticmethod
    def new_code_cell(code: str) -> Dict[str, Any]:
        return {
            "cell_type": "code",
            "execution_count": None,
            "metadata": {},
            "outputs": [],
            "source": code,
        }

    @staticmethod
    def new_markdown_cell(text: str) -> Dict[str, Any]:
        return {"cell_type": "markdown", "metadata": {}, "source": text}

    def list_cells(self, path: str) -> List[Dict[str, Any]]:
        """Return [{index, type, first_line}] for each cell."""
        nb = self.get_notebook(path)
        cells = []
        for i, cell in enumerate(nb.get("cells", [])):
            source = cell.get("source", "")
            first = (source if isinstance(source, str) else "".join(source)).strip().splitlines()
            cells.append({"index": i, "type": cell.get("cell_type"), "first_line": first[0] if first else ""})
        return cells

    def get_cell(self, path: str, index: int) -> str:
        nb = self.get_notebook(path)
        try:
            return _cell_source(nb["cells"][index])
        except IndexError:
            raise ToolError(f"Cell {index} does not exist ({len(nb['cells'])} cells)") from None

    def append_cell(self, path: str, code: str, cell_type: str = "code") -> Dict[str, Any]:
        """Append a cell to the notebook in the session; returns the new cell."""
        if cell_type not in ("code", "markdown"):
            raise ToolError("cell_type must be code or markdown")
        nb = self.get_notebook(path)
        cell = (
            self.new_code_cell(code) if cell_type == "code" else self.new_markdown_cell(code)
        )
        nb.setdefault("cells", []).append(cell)
        self.save_notebook(nb, path)
        return cell

    def set_cell(self, path: str, index: int, code: str) -> None:
        """Replace cell source at ``index``."""
        nb = self.get_notebook(path)
        try:
            cell = nb["cells"][index]
        except IndexError:
            raise ToolError(f"Cell {index} does not exist ({len(nb['cells'])} cells)") from None
        cell["source"] = code
        if cell.get("cell_type") == "code":
            cell["outputs"] = []
            cell["execution_count"] = None
        self.save_notebook(nb, path)

    def delete_cell(self, path: str, index: int) -> None:
        nb = self.get_notebook(path)
        try:
            del nb["cells"][index]
        except IndexError:
            raise ToolError(f"Cell {index} does not exist ({len(nb['cells'])} cells)") from None
        self.save_notebook(nb, path)

    # ------------------------------------------------------------------
    # snapshot / restore (persistence workaround)
    # ------------------------------------------------------------------

    def snapshot(self, local_dir: str, *, skip_hidden: bool = True) -> List[str]:
        """Download every file under the session working dir to ``local_dir``.

        Kaggle session persistence (Variables and Files) is not exposed by the
        public API; snapshotting files before stopping and restoring after a
        new session is the reliable equivalent for file state.
        """
        saved = []
        for rel in self._walk("/", skip_hidden=skip_hidden):
            target = os.path.join(local_dir, rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            self.get_file(rel, target)
            saved.append(rel)
        return saved

    def restore(self, local_dir: str) -> List[str]:
        """Upload every file under ``local_dir`` into the session working dir."""
        if not os.path.isdir(local_dir):
            raise ToolError(f"Local directory does not exist: {local_dir!r}")
        restored = []
        for root, _dirs, files in os.walk(local_dir):
            rel_dir = os.path.relpath(root, local_dir).replace(os.sep, "/")
            if rel_dir != ".":
                self._req("PUT", self._contents_path(rel_dir), json={"type": "directory"})
            for name in files:
                local = os.path.join(root, name)
                rel = os.path.relpath(local, local_dir).replace(os.sep, "/")
                self.put_file(local, rel)
                restored.append(rel)
        return restored

    def _walk(self, path: str, *, skip_hidden: bool = True):
        listing = self.list_files(path)
        for entry in listing.get("content", []):
            name = entry.get("name", "")
            if skip_hidden and name.startswith("."):
                continue
            rel = (path.rstrip("/") + "/" + name).lstrip("/")
            if entry.get("type") == "directory":
                yield from self._walk("/" + rel, skip_hidden=skip_hidden)
            else:
                yield rel

    # ------------------------------------------------------------------
    # keepalive
    # ------------------------------------------------------------------

    def keepalive(self, interval: float = 300.0, max_loops: Optional[int] = None):
        """Yield forever (or ``max_loops`` times), running a no-op execution
        every ``interval`` seconds so Kaggle's idle shutdown never fires.

        Kaggle terminates interactive sessions after sustained inactivity;
        kernel activity resets that timer.
        """
        loops = 0
        while max_loops is None or loops < max_loops:
            reply = self.execute("pass", timeout=120.0)
            if reply["status"] != "ok":
                raise ToolError(f"Keepalive execution failed: {reply['error']}")
            loops += 1
            yield {"at": time.time(), "runs": loops}
            if max_loops is None or loops < max_loops:
                time.sleep(interval)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _req(self, method: str, path: str, **kwargs) -> requests.Response:
        url = self.base_url + path
        try:
            response = self._http.request(method, url, timeout=kwargs.pop("timeout", self.timeout), **kwargs)
        except requests.RequestException as exc:
            raise ToolError(f"{method} {path} failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:300]
            response.close()
            raise JupyterHTTPError(method, path, response.status_code, detail)
        return response

    def _ws_url(self, kernel_id: str, session_id: Optional[str] = None) -> str:
        base = self.base_url.replace("https://", "wss://").replace("http://", "ws://")
        session_id = session_id or str(uuid.uuid4())
        return f"{base}/api/kernels/{kernel_id}/channels?session_id={session_id}"

    @staticmethod
    def _contents_path(path: str, **params) -> str:
        # The jupyter contents API is rooted at /kaggle/working in the
        # container; accept both "relative" and "/kaggle/working/..." forms.
        stripped = path.lstrip("/")
        if stripped == "kaggle/working":
            stripped = ""
        elif stripped.startswith("kaggle/working/"):
            stripped = stripped[len("kaggle/working/"):]
        path = "api/contents/" + quote(stripped, safe="/")
        query = urlencode(params)
        return "/" + path + (f"?{query}" if query else "")
