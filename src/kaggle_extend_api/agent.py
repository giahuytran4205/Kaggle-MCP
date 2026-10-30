"""Small stateful API for agents; signed URLs stay inside this process.

Long operations run once in background threads. Poll their job id rather than
resubmitting code after a tool timeout. A server restart does not stop compute;
reattach with the numeric Kaggle session id returned by open/status.
"""

import math
import re
import threading
from dataclasses import dataclass, field
from typing import Optional

from kaggle_extend_api.accelerators import normalize_accelerator
from kaggle_extend_api.client import KaggleSessionClient
from kaggle_extend_api.errors import AuthenticationError, KaggleExtendError, SessionError
from kaggle_extend_api.session import KernelSession


class AgentError(KaggleExtendError):
    def __init__(self, code, message, next_action):
        self.detail = {"code": code, "message": message, "next_action": next_action}
        super().__init__(message)


def error_detail(exc):
    if isinstance(exc, AgentError):
        return exc.detail
    if isinstance(exc, AuthenticationError):
        return {"code": "authentication_required", "message": "Kaggle authentication is unavailable or rejected.",
                "next_action": "Sign in with kaggle_status(login=true) or kaggle-ext auth login; no manual API key. If SDK login already works and only editor/persistence RPCs fail, run kaggle-ext auth web-auto --slug owner/notebook once for separate web authentication."}
    if isinstance(exc, (KaggleExtendError, ValueError, OSError, IndexError)):
        # Upstream errors can contain signed proxy URLs. Never expose them.
        message = re.sub(r"(?:https?|wss?)://[^\s\"'<>]+", "<url>", str(exc))[:1000]
        return {"code": "operation_failed", "message": message,
                "next_action": "Inspect status and fix the input or session. Do not blindly rerun code or create another session; a timed-out operation may have taken effect."}
    return {"code": "internal_error", "message": "Unexpected operation failure.",
            "next_action": "Inspect session status before retrying; no automatic retry was performed."}


def _number(value, low, high, name):
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")


def page_text(text, offset=0, max_chars=6000):
    _number(offset, 0, 10**9, "offset")
    _number(max_chars, 1, 20000, "max_chars")
    if not isinstance(offset, int) or not isinstance(max_chars, int):
        raise ValueError("offset and max_chars must be integers")
    end = min(offset + max_chars, len(text))
    result = {"text": text[offset:end], "total_chars": len(text)}
    if end < len(text):
        result["next_offset"] = end
    return result


def execution_text(reply):
    """One text representation: no duplicate stdout, HTML or base64 images."""
    parts = [reply.get("stdout") or ""]
    if reply.get("stderr"):
        parts.append("\n[stderr]\n" + reply["stderr"])
    for output in reply.get("outputs", []):
        if output.get("output_type") in ("display_data", "execute_result"):
            data = output.get("data", {})
            plain = data.get("text/plain")
            if plain:
                parts.append("\n" + ("".join(plain) if isinstance(plain, list) else str(plain)))
            rich = sorted(key for key in data if key != "text/plain")
            if rich:
                parts.append("\n[Rich output omitted: " + ", ".join(rich) + "; save remote artifacts and download with files.]")
    error = reply.get("error")
    if error:
        parts.append("\n" + str(error.get("ename") or "Error") + ": " + str(error.get("evalue") or ""))
        trace = "\n".join(error.get("traceback") or [])
        if trace:
            parts.append("\n" + re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", trace))
    return "".join(parts)


@dataclass
class _Session:
    handle: str
    slug: str
    options: dict
    value: Optional[KernelSession] = None
    state: str = "opening"
    busy: Optional[str] = None
    tools: object = None
    create_attempted: bool = False


@dataclass
class _Job:
    id: str
    session: str
    kind: str
    done: threading.Event = field(default_factory=threading.Event)
    result: object = None
    error: object = None


class KaggleAgent:
    """Remember active session, reuse it, and keep long task results for polling.

    Scope one instance to one trusted agent/MCP connection. Credentials and
    live objects/jobs are not shared across processes; SDK session ids are
    cached outside the repository for reconnect. No operation automatically
    enables persistence, allocates GPU, retries code, or stops compute on exit.
    """

    def __init__(self, client=None, *, max_jobs=64):
        if max_jobs < 1:
            raise ValueError("max_jobs must be positive")
        self._client_value = client
        self._lock = threading.RLock()
        self._sessions = {}
        self._jobs = {}
        self._counter = 0
        self._active = None
        self._max_jobs = max_jobs

    @property
    def client(self):
        with self._lock:
            if self._client_value is None:
                self._client_value = KaggleSessionClient()
            return self._client_value

    def _summary(self, entry):
        result = {"session": entry.handle, "slug": entry.slug, "state": entry.state}
        if entry.value:
            result["session_id"] = entry.value.session_id
        if entry.busy:
            result["job"] = entry.busy
        return result

    def status(self, *, discover=False):
        """Local status; optionally discover account sessions without URLs."""
        with self._lock:
            result = {"active_session": self._active,
                    "sessions": [self._summary(s) for s in self._sessions.values()],
                    "usage": "open(slug) then run(code); omit session for active. Poll job(id) for running tasks. Files use paths relative to /kaggle/working. Stop explicitly when finished.",
                    "restart": "State/jobs are in memory. After server restart use open(session_id=...) to reconnect without allocating compute."}
        if discover:
            result["remote_sessions"] = [{key: row[key] for key in ("kernelId", "kernelRunId", "type", "sourceType", "accelerator", "isInternetEnabled", "title") if key in row}
                                         for row in self.client.active_sessions()]
        return result

    def notebooks(self, search=None, user=None, page=1, limit=10):
        _number(page, 1, 10000, "page")
        _number(limit, 1, 50, "limit")
        if not isinstance(page, int) or not isinstance(limit, int):
            raise ValueError("page and limit must be integers")
        args = {"page": page, "page_size": limit}
        if search:
            args["search"] = search
        if user:
            args["user"] = user
        elif not search:
            args["user"] = self.client.auth.username or self.client._username_from_token()
            if not args["user"]:
                raise ValueError("Supply user or search when credentials have no username")
        response = self.client.raw("kernels.kernels_api_client", "list_kernels", args)
        items = response.get("kernels", [])
        return {"items": [{k: item[k] for k in ("ref", "title", "language", "kernelType", "isPrivate") if k in item}
                          for item in items], "page": page, "has_more": bool(response.get("nextPageToken")) or len(items) == limit}

    def settings(self, *, slug=None, persistence=None, quota=False):
        """Native persistence and optional accelerator quota, without a browser."""
        if not slug:
            with self._lock:
                slug = self._entry().slug
            if not slug:
                raise ValueError("Supply slug when the session was reconnected by numeric id only")
        result = (self.client.set_persistence(slug, persistence) if persistence is not None
                  else self.client.get_persistence(slug))
        if quota:
            result = {**result, "quota": self.client.quota()}
        return result

    def _entry(self, session=None, *, ready=False, idle=False):
        handle = session or self._active
        entry = self._sessions.get(handle)
        if entry is None:
            raise AgentError("session_not_found", "No matching managed session.", "Call open(slug) first, or pass a session handle returned by open/status.")
        if idle and entry.busy:
            raise AgentError("session_busy", "The session already has a running task.", f"Poll job {entry.busy}; do not resubmit the operation.")
        if ready and entry.state != "ready":
            raise AgentError("session_not_ready", f"Session state is {entry.state}.", "Poll its opening job, or reconnect using the numeric session_id. No new compute was allocated.")
        return entry

    def _submit(self, entry, kind, function, wait):
        _number(wait, 0, 20, "wait")
        with self._lock:
            self._entry(entry.handle, idle=True)
            if len(self._jobs) >= self._max_jobs:
                completed = next((key for key, job in self._jobs.items() if job.done.is_set()), None)
                if completed is None:
                    raise AgentError("job_limit", "All retained jobs are still running.", "Wait for a job to finish.")
                del self._jobs[completed]
            self._counter += 1
            job = _Job(f"j{self._counter}", entry.handle, kind)
            self._jobs[job.id] = job
            entry.busy = job.id

            def work():
                try:
                    job.result = function()
                except Exception as exc:
                    job.error = error_detail(exc)
                    if kind == "open" and entry.state != "stopped":
                        entry.state = "error"
                    elif kind == "run" and entry.state != "stopped":
                        entry.state = "uncertain"
                finally:
                    with self._lock:
                        entry.busy = None
                        job.done.set()
            threading.Thread(target=work, name=f"kaggle-{job.id}", daemon=True).start()
        return job.id

    def open(self, slug=None, *, session_id=None, accelerator="cpu", internet=False, persistence=None, mode="auto", wait=2):
        _number(wait, 0, 20, "wait")
        if mode not in ("auto", "connect", "create"):
            raise ValueError("mode must be auto/connect/create")
        normalize_accelerator(accelerator)
        if session_id is not None:
            _number(session_id, 1, 10**15, "session_id")
            if not isinstance(session_id, int):
                raise ValueError("session_id must be an integer")
            if persistence is not None or accelerator != "cpu" or internet:
                raise ValueError("Reconnecting cannot change accelerator/internet/persistence")
        elif not slug:
            raise ValueError("Provide slug or session_id")
        normalized = self.client._normalize_slug(slug) if slug else ""
        if persistence is not None:
            from kaggle_extend_api.persistence import normalize_persistence
            persistence = normalize_persistence(persistence)
        options = {"accelerator": normalize_accelerator(accelerator), "enable_internet": internet, "persistence": persistence}
        with self._lock:
            for entry in reversed(tuple(self._sessions.values())):
                same = (session_id is not None and entry.value and entry.value.session_id == session_id) or (normalized and entry.slug == normalized)
                if same and entry.state not in ("stopped", "inactive"):
                    if session_id is None and entry.options != options:
                        raise AgentError("options_conflict", "This notebook is already managed with different options.", "Use its existing session, or stop it explicitly before reopening with changed options.")
                    if entry.state == "error" and session_id is None:
                        if entry.value is None and not entry.create_attempted:
                            entry.state = "inactive"  # Discovery failed before any allocation.
                            continue
                        raise AgentError("open_failed", "Previous open failed; compute may still exist.", "Inspect status and reconnect by numeric session_id, or stop the recorded session before creating another.")
                    if entry.state not in ("error", "uncertain"):
                        self._active = entry.handle
                        return {**self._summary(entry), "reused": True}
                    # Reattach explicitly after a readiness timeout. The old
                    # slot stays available for stop; no create is issued.
            handle = f"s{len(self._sessions) + 1}"
            entry = _Session(handle, normalized, options)
            self._sessions[handle] = entry
            self._active = handle

            def create():
                if session_id is None:
                    found = self.client.find_session(normalized) if mode != "create" else None
                    if found:
                        entry.value = found
                        if persistence is not None:
                            raise AgentError("existing_session", "Notebook already has a live session; its persistence was not changed.",
                                             "Reconnect without persistence, or stop explicitly before changing settings.")
                        entry.options = options
                    else:
                        if mode == "connect":
                            raise AgentError("no_live_session", "No live latest session was found for this notebook.", "Use open(slug, mode='create') if you want to allocate compute.")
                        entry.create_attempted = True
                        try:
                            entry.value = self.client.create_session(normalized, accelerator=accelerator, enable_internet=internet,
                                                                      persistence=persistence, wait=False)
                        except SessionError as exc:
                            response = getattr(exc.__cause__, "response", None)
                            if response is not None and response.status_code == 409:
                                entry.create_attempted = False  # Server explicitly rejected allocation.
                                raise AgentError("notebook_busy", "Kaggle reports an existing or terminating session for this notebook. No new session was created.",
                                                 "Discover/reconnect to its existing session, or wait for termination before explicitly retrying. Account-wide discovery may require web auth.") from None
                            raise
                else:
                    entry.value = KernelSession(session_id, f"operations/create-kernel-session/{session_id}", normalized)
                if entry.value.state != "ready":
                    self.client.wait_session(entry.value)
                with self._lock:
                    if entry.state == "stopped":
                        raise AgentError("session_stopped", "Session was stopped while opening.", "Open a new session when needed.")
                    entry.tools = entry.value.tools
                    entry.state = "ready"
                return {"session": entry.handle, "slug": entry.slug, "state": entry.state,
                        "session_id": entry.value.session_id,
                        "connection": "existing" if session_id is not None or (mode != "create" and found) else "created"}
            job_id = self._submit(entry, "open", create, wait)
        return self.job(job_id, wait=wait)

    def run(self, code, *, session=None, timeout=300, wait=2):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be nonempty")
        _number(timeout, 1, 86400, "timeout")
        with self._lock:
            entry = self._entry(session, ready=True, idle=True)
            def execute():
                reply = entry.tools.execute(code, timeout=timeout)
                if (reply.get("error") or {}).get("ename") == "KernelTimeout" and entry.state != "stopped":
                    entry.state = "uncertain"
                text = execution_text(reply)
                result = {"execution_status": reply.get("status", "error"),
                        "execution_count": reply.get("execution_count"),
                        "text": text[:1000000], "retention_truncated": len(text) > 1000000}
                if entry.state == "uncertain":
                    result["next_action"] = "Execution may still be running. Do not repeat code. Stop the session or reconnect by session_id before further operations."
                return result
            job_id = self._submit(entry, "run", execute, wait)
        return self.job(job_id, wait=wait)

    def job(self, id, *, wait=2, offset=0, max_chars=6000):
        _number(wait, 0, 20, "wait")
        page_text("", offset, max_chars)  # Validate even when job is running.
        with self._lock:
            job = self._jobs.get(id)
            if job is None:
                raise AgentError("job_not_found", "Job is unknown or its completed result was evicted.", "Use status. Do not rerun code just to recover output; results are in memory and bounded by max_jobs.")
        job.done.wait(wait)
        with self._lock:
            result = {"job": job.id, "session": job.session, "kind": job.kind,
                      "status": "running" if not job.done.is_set() else "error" if job.error else "done"}
            entry = self._sessions[job.session]
            if entry.value:
                result["session_id"] = entry.value.session_id
            if not job.done.is_set():
                result["next_action"] = f"Poll kaggle_job(id='{job.id}', wait=20); do not submit the operation again."
            elif job.error:
                result["error"] = job.error
            elif job.kind == "run":
                result.update({k: v for k, v in job.result.items() if k != "text"})
                result.update(page_text(job.result["text"], offset, max_chars))
            else:
                result["result"] = job.result
            return result

    def stop(self, *, session=None):
        with self._lock:
            entry = self._entry(session)
            if entry.state == "stopped":
                return {**self._summary(entry), "already_stopped": True}
            if entry.value is None:
                raise AgentError("session_opening", "The create request has not returned a session id yet.", "Poll the opening job before stopping.")
            self.client.stop_session(entry.value.session_id)
            for other in self._sessions.values():
                if other.value and other.value.session_id == entry.value.session_id:
                    other.state = "stopped"
            return self._summary(entry)

    def files(self, action="list", path="/", *, local=None, text=None, session=None, offset=0, limit=None):
        """Contents API paths relative to /kaggle/working, never Python execution."""
        if action not in ("list", "read", "write", "upload", "download", "delete"):
            raise ValueError("action must be list/read/write/upload/download/delete")
        limit = (6000 if action == "read" else 50) if limit is None else limit
        _number(offset, 0, 10**9, "offset")
        _number(limit, 1, 20000 if action == "read" else 200, "limit")
        if not isinstance(offset, int) or not isinstance(limit, int):
            raise ValueError("offset and limit must be integers")
        if action in ("upload", "download") and not local:
            raise ValueError("local is required for upload/download")
        if action == "write" and text is None:
            raise ValueError("text is required for write")
        with self._lock:
            entry = self._entry(session, ready=True, idle=True)
            tools = entry.tools
            if action == "list":
                model = tools.list_files(path)
                if model.get("type") != "directory":
                    raise ValueError("list requires a directory; use read/download for a file")
                items = model.get("content") or []
                result = {"items": [{key: item.get(key) for key in ("name", "path", "type", "size")}
                                    for item in items[offset:offset + limit]], "total": len(items)}
                if offset + limit < len(items):
                    result["next_offset"] = offset + limit
                return result
            if action == "read":
                return page_text(tools.read_text(path), offset, limit)
            if action == "write":
                tools.write_text(path, text)
            elif action == "upload":
                tools.put_file(local, path)
            elif action == "download":
                return {"saved": tools.get_file(path, local)}
            else:
                tools.delete_file(path)
            return {"action": action, "path": path}

    def notebook(self, action, path, *, index=None, source=None, cell_type="code", session=None, offset=0, limit=None):
        if action not in ("list", "read", "append", "replace", "delete"):
            raise ValueError("action must be list/read/append/replace/delete")
        limit = (6000 if action == "read" else 50) if limit is None else limit
        if action in ("read", "replace", "delete") and (not isinstance(index, int) or isinstance(index, bool) or index < 0):
            raise ValueError("index must be a nonnegative integer")
        if action in ("append", "replace") and source is None:
            raise ValueError("source is required for append/replace")
        if cell_type not in ("code", "markdown"):
            raise ValueError("cell_type must be code or markdown")
        page_text("", offset, limit)
        if action == "list" and limit > 200:
            raise ValueError("list limit must be at most 200 cells")
        with self._lock:
            tools = self._entry(session, ready=True, idle=True).tools
            if action == "list":
                cells = tools.list_cells(path)
                result = {"cells": [{**cell, "first_line": cell["first_line"][:160]} for cell in cells[offset:offset + limit]], "total": len(cells)}
                if offset + limit < len(cells):
                    result["next_offset"] = offset + limit
                return result
            if action == "read":
                return {"index": index, **page_text(tools.get_cell(path, index), offset, limit)}
            if action == "append":
                tools.append_cell(path, source, cell_type=cell_type)
            elif action == "replace":
                tools.set_cell(path, index, source)
            else:
                tools.delete_cell(path, index)
            return {"action": action, "path": path, **({"index": index} if index is not None else {})}
