"""Small stateful API for agents; signed URLs stay inside this process.

Long operations run once in background threads. Poll their job id rather than
resubmitting code after a tool timeout. A server restart does not stop compute;
reattach with the numeric Kaggle session id returned by open/status.
"""

import ast
import math
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from kaggle_extend_api.accelerators import normalize_accelerator
from kaggle_extend_api.client import KaggleSessionClient
from kaggle_extend_api.errors import AuthenticationError, KaggleExtendError, SessionDiscoveryUnavailable, SessionError
from kaggle_extend_api.notebook_config import competition_slugs, rules_urls
from kaggle_extend_api.session import KernelSession
from kaggle_extend_api.session_probe import inspect_runtime
from kaggle_extend_api.tools import JupyterHTTPError
from kaggle_extend_api.transfer import TransferUncertain, relay_urls, remote_file, transfer


class AgentError(KaggleExtendError):
    def __init__(self, code, message, next_action):
        self.detail = {"code": code, "message": message, "next_action": next_action}
        super().__init__(message)


def error_detail(exc):
    if isinstance(exc, AgentError):
        return exc.detail
    if isinstance(exc, SessionDiscoveryUnavailable):
        return {"code": "session_discovery_unavailable", "message": str(exc),
                "next_action": "Connect by session_id or explicitly use mode='create' to allocate a session."}
    if isinstance(exc, AuthenticationError):
        return {"code": "authentication_required", "message": "Kaggle authentication is unavailable or rejected.",
                "next_action": "Use kaggle_accounts(action=login, account=...) for missing/revoked login. Temporary refresh/network failures keep credentials; retry without logging in again."}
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
    name: str = ""
    runtime: Optional[dict] = None


@dataclass
class _Job:
    id: str
    session: str
    kind: str
    done: threading.Event = field(default_factory=threading.Event)
    result: object = None
    error: object = None
    name: str = ""
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    text: str = ""
    base_offset: int = 0
    events: list = field(default_factory=list)
    execution: dict = field(default_factory=dict)
    streamed: bool = False
    changed: threading.Condition = field(default_factory=threading.Condition)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _label(value):
    value = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")[:48]
    return value or "task"


def _code_name(code):
    """Useful defaults without copying string literals/credentials into names."""
    try:
        statement = ast.parse(code).body[0]
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            function = statement.value.func
            return "run-" + (function.id if isinstance(function, ast.Name) else function.attr if isinstance(function, ast.Attribute) else "code")
        if isinstance(statement, (ast.Assign, ast.AnnAssign)):
            target = statement.targets[0] if isinstance(statement, ast.Assign) else statement.target
            return "assign-" + (target.id if isinstance(target, ast.Name) else "value")
        if isinstance(statement, (ast.Import, ast.ImportFrom)):
            return "import-" + (statement.module if isinstance(statement, ast.ImportFrom) and statement.module else statement.names[0].name)
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return "define-" + statement.name
        return "run-" + type(statement).__name__.lower()
    except (SyntaxError, IndexError):
        return "run-code"


class KaggleAgent:
    """Remember active session, reuse it, and keep long task results for polling.

    Scope one instance to one trusted agent/MCP connection. Credentials and
    live objects/jobs are not shared across processes; SDK session ids are
    cached outside the repository for reconnect. No operation automatically
    enables persistence, allocates GPU, retries code, or stops compute on exit.
    """

    def __init__(self, client=None, *, account=None, max_jobs=64):
        if isinstance(max_jobs, bool) or not isinstance(max_jobs, int) or max_jobs < 1:
            raise ValueError("max_jobs must be positive")
        from kaggle_extend_api import accounts
        self.account = accounts.account_name(account or accounts.selected())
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
                self._client_value = KaggleSessionClient(account=self.account)
            return self._client_value

    def _summary(self, entry):
        result = {"session": entry.handle, "name": entry.name, "account": self.account, "slug": entry.slug, "state": entry.state}
        if entry.value:
            result["session_id"] = entry.value.session_id
        if entry.busy:
            result["job"] = entry.busy
        if entry.runtime is not None:
            result["runtime"] = entry.runtime
        return result

    def status(self, *, discover=False, session=None, job=None):
        """Local status; optionally discover account sessions without URLs."""
        with self._lock:
            target = self._entry(session, job=job) if session or job else None
            selected_job = self._find_job(job) if job else None
            result = {"active_session": self._active,
                    "account": self.account,
                    "sessions": [self._summary(s) for s in self._sessions.values() if target is None or s is target],
                    "jobs": [self._job_summary(j) for j in self._jobs.values() if (target is None or j.session == target.handle) and (selected_job is None or j is selected_job)],
                    "usage": "open(slug) then run(code); omit session for active. Poll job(id) for running tasks. Files use paths relative to /kaggle/working. Stop explicitly when finished.",
                    "restart": "Jobs/logs are in memory. Session IDs are cached per account; reconnect by slug or session_id after restart."}
        if discover:
            try:
                remote = self.client.active_sessions()
            except SessionDiscoveryUnavailable as exc:
                result["remote_discovery"] = error_detail(exc)
            else:
                fields = ("kernelId", "kernelRunId", "type", "sourceType", "accelerator", "isInternetEnabled", "title")
                result["remote_sessions"] = [{key: row[key] for key in fields if key in row} for row in remote]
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

    def notebook_config(self, action, slug, **options):
        if action == "get":
            return self.client.notebook_config(action, slug, **options)
        with self._lock:
            ref = self.client._normalize_slug(slug).lower()
            if any(entry.slug.lower() == ref and entry.state not in ("stopped", "inactive")
                   and (entry.value or entry.busy) for entry in self._sessions.values()):
                raise AgentError(
                    "notebook_busy", "This notebook has an interactive session managed by this MCP.",
                    "Stop the session before saving a new notebook version.",
                )
            return self.client.notebook_config(action, ref, **options)

    def quota(self):
        return self.client.quota()

    def _entry(self, session=None, *, job=None, ready=False, idle=False):
        if ready:
            from kaggle_extend_api.accounts import ensure_enabled
            ensure_enabled(self.account)
        if job is not None:
            task = self._find_job(job)
            if session is not None and self._entry(session).handle != task.session:
                raise ValueError("session and job refer to different sessions")
            session = task.session
        handle = session or self._active
        entry = self._sessions.get(handle)
        if entry is None and session:
            matches = [s for s in self._sessions.values() if session in (s.name, s.slug, str(s.value.session_id) if s.value else None)]
            if len(matches) > 1:
                raise ValueError("Session name is ambiguous; use the full handle returned by status")
            entry = matches[0] if matches else None
        if entry is None:
            raise AgentError("session_not_found", "No matching managed session.", "Call open(slug) first, or pass a session handle returned by open/status.")
        if idle and entry.busy:
            raise AgentError("session_busy", "The session already has a running task.", f"Poll job {entry.busy}; do not resubmit the operation.")
        if ready and entry.state != "ready":
            raise AgentError("session_not_ready", f"Session state is {entry.state}.", "Poll its opening job, or reconnect using the numeric session_id. No new compute was allocated.")
        return entry

    def _submit(self, entry, kind, function, wait, name=None):
        _number(wait, 0, 20, "wait")
        with self._lock:
            self._entry(entry.handle, idle=True)
            if len(self._jobs) >= self._max_jobs:
                completed = next((key for key, job in self._jobs.items() if job.done.is_set()), None)
                if completed is None:
                    raise AgentError("job_limit", "All retained jobs are still running.", "Wait for a job to finish.")
                del self._jobs[completed]
            self._counter += 1
            label = _label(name or kind)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            job = _Job(f"{entry.handle}/{label}-{stamp}-{uuid.uuid4().hex[:6]}", entry.handle, kind,
                       name=name or kind, created_at=_now())
            self._jobs[job.id] = job
            entry.busy = job.id

            def work():
                job.started_at = _now()
                self._event(job, {"type": "started"})
                try:
                    job.result = function(job)
                except Exception as exc:
                    job.error = error_detail(exc)
                    if kind == "open" and entry.state != "stopped":
                        entry.state = "error"
                    elif (kind == "run" or isinstance(exc, TransferUncertain)) and entry.state != "stopped":
                        entry.state = "uncertain"
                finally:
                    with self._lock:
                        entry.busy = None
                        job.finished_at = _now()
                        job.done.set()
                        self._event(job, {"type": "finished", "status": "error" if job.error else "done"})
            threading.Thread(target=work, name=f"kaggle-{job.id}", daemon=True).start()
        return job.id

    def open(self, slug=None, *, session_id=None, name=None, accelerator="cpu", internet=False,
             mode="auto", wait=2, strict_accelerator=False, require_competitions=None):
        _number(wait, 0, 20, "wait")
        if mode not in ("auto", "connect", "create"):
            raise ValueError("mode must be auto/connect/create")
        shape = normalize_accelerator(accelerator)
        competitions = competition_slugs(require_competitions)
        if session_id is not None:
            _number(session_id, 1, 10**15, "session_id")
            if not isinstance(session_id, int):
                raise ValueError("session_id must be an integer")
            if (shape and not strict_accelerator) or internet:
                raise ValueError("Reconnecting cannot change accelerator/internet. Use strict_accelerator to verify existing hardware.")
        elif not slug:
            raise ValueError("Provide slug or session_id")
        normalized = self.client._normalize_slug(slug) if slug else ""
        options = {"accelerator": shape, "enable_internet": internet,
                   "strict_accelerator": strict_accelerator, "require_competitions": sorted(competitions)}
        with self._lock:
            for entry in reversed(tuple(self._sessions.values())):
                if session_id is not None:
                    same = entry.value is not None and entry.value.session_id == session_id
                else:
                    same = normalized and entry.slug == normalized
                if same and entry.state not in ("stopped", "inactive"):
                    if entry.state == "error" and entry.value is None and not entry.create_attempted:
                        entry.state = "inactive"  # Previous open failed before allocation.
                        continue
                    if session_id is None and entry.options != options:
                        raise AgentError("options_conflict", "This notebook is already managed with different options.", "Use its existing session, or stop it explicitly before reopening with changed options.")
                    if entry.state == "error" and session_id is None:
                        raise AgentError("open_failed", "Previous open failed; compute may still exist.", "Inspect status and reconnect by numeric session_id, or stop the recorded session before creating another.")
                    if entry.state not in ("error", "uncertain"):
                        result = {**self._summary(entry), "reused": True}
                        if session_id is not None and (strict_accelerator or competitions):
                            self._entry(entry.handle, ready=True, idle=True)
                            result["runtime"] = self._verify_runtime(entry, shape, strict_accelerator, competitions)
                        self._active = entry.handle
                        return result
                    # Reattach explicitly after a readiness timeout. The old
                    # slot stays available for stop; no create is issued.
            title = name or normalized.rsplit("/", 1)[-1] or f"session-{session_id}"
            handle = f"{self.account}/{_label(title)}-{uuid.uuid4().hex[:6]}"
            entry = _Session(handle, normalized, options, name=title)
            self._sessions[handle] = entry
            self._active = handle

            def create(task):
                allocated = False
                if session_id is None:
                    found = self.client.find_session(normalized) if mode != "create" else None
                    if found:
                        entry.value = found
                    else:
                        if mode == "connect":
                            raise AgentError("no_live_session", "No live latest session was found for this notebook.", "Use open(slug, mode='create') if you want to allocate compute.")
                        entry.create_attempted = True
                        try:
                            entry.value = self.client.create_session(normalized, accelerator=accelerator, enable_internet=internet,
                                                                      wait=False)
                            allocated = True
                        except SessionError as exc:
                            response = getattr(exc.__cause__, "response", None)
                            if response is not None and response.status_code == 409:
                                entry.create_attempted = False  # Server explicitly rejected allocation.
                                raise AgentError("notebook_busy", "Kaggle reports an existing or terminating session for this notebook. No new session was created.",
                                                 "Discover/reconnect to its existing session, or wait for termination before explicitly retrying. Account-wide discovery may require web auth.") from None
                            if response is not None and response.status_code in (403, 404):
                                entry.create_attempted = False
                                raise AgentError(
                                    "notebook_unavailable", "Kaggle rejected access to this notebook.",
                                    "Check the selected account and slug. Use kaggle_notebook_config(action='create') for a new notebook and accept any required competition rules.",
                                ) from None
                            raise
                else:
                    entry.value = KernelSession(session_id, f"operations/create-kernel-session/{session_id}", normalized)
                if entry.value.state != "ready":
                    self.client.wait_session(entry.value)
                entry.tools = entry.value.tools
                if strict_accelerator or competitions:
                    try:
                        entry.runtime = self._verify_runtime(entry, shape, strict_accelerator, competitions)
                    except AgentError as exc:
                        with self._lock:
                            if allocated and entry.state != "stopped":
                                try:
                                    self.client.stop_session(entry.value.session_id)
                                    entry.state = "stopped"
                                except KaggleExtendError:
                                    exc.detail["next_action"] += " Automatic stop failed. Use kaggle_stop with the returned session handle."
                            exc.detail["new_session_stopped"] = allocated and entry.state == "stopped"
                        raise
                with self._lock:
                    if entry.state == "stopped":
                        raise AgentError("session_stopped", "Session was stopped while opening.", "Open a new session when needed.")
                    entry.state = "ready"
                    result = self._summary(entry)
                    result.pop("job", None)
                    return {**result, "connection": "created" if allocated else "existing"}
            job_id = self._submit(entry, "open", create, wait, name="open-" + _label(title))
        return self.job(job_id, wait=wait)

    def _verify_runtime(self, entry, shape, strict_accelerator, competitions):
        try:
            report = inspect_runtime(entry.tools, shape, competitions)
        except (KaggleExtendError, ValueError, KeyError, IndexError):
            report = {"accelerator_matches": None, "missing_competitions": None}
        match = report["accelerator_matches"]
        missing = report["missing_competitions"]
        if (strict_accelerator and match is not True) or (competitions and (missing is None or missing)):
            error = AgentError(
                "runtime_requirements_unmet", "Kaggle did not provide or verify the requested hardware and competition inputs.",
                "Check accelerator eligibility and notebook inputs, then open a fresh session with the correct settings.",
            )
            error.detail.update(requested_accelerator=shape or "cpu", runtime=report,
                                rules_urls=rules_urls(missing if missing is not None else competitions))
            raise error
        return report

    def shell(self, command, *, session=None, job=None, timeout=30):
        from .shell import run_shell
        with self._lock:
            entry = self._entry(session, job=job, ready=True)
        return dict(run_shell(entry.tools, command, timeout), account=self.account,
                    session=entry.handle, session_id=entry.value.session_id)

    def run(self, code, *, session=None, job=None, name=None, timeout=300, wait=2):
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be nonempty")
        _number(timeout, 1, 86400, "timeout")
        with self._lock:
            entry = self._entry(session, job=job, ready=True, idle=True)
            def execute(task):
                from . import journal
                if journal.enabled():
                    task.cell = journal.Cell(code)
                def on_event(event):
                    if getattr(task, "cell", None):
                        task.cell.append(event)
                    self._event(task, {k: v for k, v in event.items() if not k.startswith("_")})
                reply = entry.tools.execute(code, timeout=timeout, on_event=on_event)
                if (reply.get("error") or {}).get("ename") == "KernelTimeout" and entry.state != "stopped":
                    entry.state = "uncertain"
                text = execution_text(reply)
                if not task.streamed:
                    self._event(task, {"type": "output", "text": text})
                elif reply.get("error") and not any(event["type"] == "error" for event in task.events):
                    self._event(task, {"type": "error", "text": execution_text({"error": reply["error"]})})
                result = {"execution_status": reply.get("status", "error"),
                        "execution_count": reply.get("execution_count"),
                        "text": text[:1000000], "retention_truncated": len(text) > 1000000}
                if entry.state == "uncertain":
                    result["next_action"] = "Execution may still be running. Do not repeat code. Stop the session or reconnect by session_id before further operations."
                return result
            job_id = self._submit(entry, "run", execute, wait, name=name or _code_name(code))
        return self.job(job_id, wait=wait)

    def _job_summary(self, task):
        return {"job": task.id, "name": task.name, "account": self.account, "session": task.session,
                "kind": task.kind, "status": "running" if not task.done.is_set() else "error" if task.error else "done",
                "created_at": task.created_at, "started_at": task.started_at, "finished_at": task.finished_at}

    def _find_job(self, selector):
        task = self._jobs.get(selector)
        if task is None:
            matches = [task for task in self._jobs.values() if task.name == selector]
            if len(matches) > 1:
                raise ValueError("Job name is ambiguous; use the full job id from list/trace")
            task = matches[0] if matches else None
        if task is None:
            raise AgentError("job_not_found", "Job is unknown or its completed result was evicted.", "Use kaggle_job(action='list'); do not rerun code to recover output.")
        return task

    def _event(self, task, event):
        with task.changed:
            text = event.get("text", "")
            start = task.base_offset + len(task.text)
            if text:
                task.streamed = True
                task.text += re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
                if len(task.text) > 1000000:
                    removed = len(task.text) - 1000000
                    task.text = task.text[removed:]
                    task.base_offset += removed
            if event.get("type") == "submitted":
                task.execution.update({k: event[k] for k in ("kernel_id", "message_id") if k in event})
            metadata = {key: value for key, value in event.items() if key != "text"}
            if text:
                metadata.update(offset=start, cursor=task.base_offset + len(task.text))
            task.events.append({"time": _now(), **metadata})
            task.events = task.events[-256:]
            task.changed.notify_all()
            from . import journal
            journal.progress(task, self._sessions[task.session], self.account)
            if task.done.is_set() and hasattr(task, "cell"):
                del task.cell

    def job(self, id=None, *, action="logs", session=None, wait=2, offset=0, max_chars=6000, limit=50):
        _number(wait, 0, 20, "wait")
        page_text("", offset, max_chars)
        if action not in ("list", "logs", "trace", "interrupt"):
            raise ValueError("action must be list/logs/trace/interrupt")
        with self._lock:
            if action == "list":
                _number(limit, 1, 200, "limit")
                if not isinstance(limit, int):
                    raise ValueError("limit must be an integer")
                tasks = [t for t in self._jobs.values() if not session or t.session == self._entry(session).handle]
                result = {"jobs": [self._job_summary(t) for t in tasks[offset:offset+limit]], "total": len(tasks)}
                if offset + limit < len(tasks):
                    result["next_offset"] = offset + limit
                return result
            task = self._find_job(id)
            entry = self._entry(session, job=id)
        if action == "interrupt":
            with task.changed:
                kernel = task.execution.get("kernel_id")
                if task.done.is_set():
                    return {**self._job_summary(task), "interrupt_requested": False}
                if not kernel:
                    raise ValueError("Job has not submitted code to a kernel yet; poll trace first")
                entry.tools.interrupt_kernel(kernel)
                self._event(task, {"type": "interrupt_requested"})
                return {**self._job_summary(task), "interrupt_requested": True}
        deadline = time.monotonic() + wait
        with task.changed:
            while not task.done.is_set() and task.base_offset + len(task.text) <= offset and time.monotonic() < deadline:
                task.changed.wait(max(0, deadline - time.monotonic()))
            result = self._job_summary(task)
            if entry.value:
                result["session_id"] = entry.value.session_id
            start = max(offset, task.base_offset)
            end = min(start + max_chars, task.base_offset + len(task.text))
            result.update(text=task.text[start-task.base_offset:end-task.base_offset],
                          offset=start, cursor=end, total_chars=task.base_offset + len(task.text))
            if offset < task.base_offset:
                result["dropped_chars"] = task.base_offset - offset
            if end < task.base_offset + len(task.text):
                result["next_offset"] = end
            if not task.done.is_set():
                result["next_action"] = f"Read kaggle_job(id='{task.id}', offset={end}, wait=20); do not resubmit code."
            if task.error:
                result["error"] = task.error
            elif task.done.is_set() and task.kind == "run":
                result.update({k: v for k, v in task.result.items() if k != "text"})
            elif task.done.is_set():
                result["result"] = task.result
            if action == "trace":
                result.update(execution=dict(task.execution), events=list(task.events))
            return result

    def stop(self, *, session=None, job=None):
        with self._lock:
            entry = self._entry(session, job=job)
            if entry.state == "stopped":
                return {**self._summary(entry), "already_stopped": True}
            if entry.value is None:
                raise AgentError("session_opening", "The create request has not returned a session id yet.", "Poll the opening job before stopping.")
            self.client.stop_session(entry.value.session_id)
            for other in self._sessions.values():
                if other.value and other.value.session_id == entry.value.session_id:
                    other.state = "stopped"
            return self._summary(entry)

    def transfer(self, direction, path, local, *, relay=None, session=None, job=None, timeout=900, wait=2):
        """Start a file transfer through Jupyter or an HTTPS relay."""
        if direction not in ("upload", "download"):
            raise ValueError("direction must be upload/download")
        if not local:
            raise ValueError("A local path is required")
        _number(timeout, 1, 86400, "timeout")
        _number(wait, 0, 20, "wait")
        path = remote_file(path)
        destination = Path(local).expanduser().absolute()
        if direction == "upload" and not destination.is_file():
            raise ValueError("Local upload source must be a regular file")
        urls = relay_urls(relay) if relay is not None else None
        with self._lock:
            entry = self._entry(session, job=job, ready=True, idle=True)

            def copy(task):
                return transfer(entry.tools, direction, path, destination, relay=urls, timeout=timeout,
                                on_event=lambda event: self._event(task, event))

            job_id = self._submit(entry, "transfer", copy, wait, name=f"{direction}-{destination.name}")
        return self.job(job_id, wait=wait)

    def files(self, action="list", path="/", *, local=None, text=None, session=None, job=None, offset=0, limit=None):
        """Manage files under /kaggle/working using the available Jupyter APIs."""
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
            entry = self._entry(session, job=job, ready=True, idle=action not in ("list", "read", "download"))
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
                try:
                    tools.put_file(local, path)
                except JupyterHTTPError as exc:
                    if exc.status != 413:
                        raise
                    try:
                        transfer(tools, "upload", remote_file(path), local, on_event=lambda _: None)
                    except TransferUncertain:
                        entry.state = "uncertain"
                        raise
            elif action == "download":
                return {"saved": tools.get_file(path, local)}
            else:
                tools.delete_file(path)
            return {"action": action, "path": path}

    def notebook(self, action, path, *, index=None, source=None, cell_type="code", session=None, job=None, offset=0, limit=None):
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
            tools = self._entry(session, job=job, ready=True, idle=action not in ("list", "read")).tools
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
