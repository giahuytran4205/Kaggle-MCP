"""Optional, bounded local timeline shared by dashboard and stdio processes."""
import base64
import json
import os
import queue
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing

from . import accounts

_queue = queue.Queue(256)
_lock = threading.Lock()
_worker = None
_secret = re.compile(r"(?i)(token|password|cookie|authorization|secret|api[_-]?key|credential|relay|url)")
_assignment = re.compile(r"""(?i)([\w-]{0,60}(?:token|password|secret|api[_-]?key|authorization|cookie)[\w-]{0,60}["']?\s*[:=]\s*)("[^"\n]*"|'[^'\n]*'|[^,\n;]+)""")


def directory():
    return accounts.root() / "dashboard"


def enabled():
    try:
        return os.getenv("KAGGLE_EXT_AUDIT") != "0" and time.time() - (directory() / "live").stat().st_mtime < 20
    except OSError:
        return False


def clean(value, limit=32768):
    if isinstance(value, dict):
        return {k: "[hidden]" if _secret.search(k) else clean(v) for k, v in list(value.items())[:100]}
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value[:100]]
    if isinstance(value, str):
        text = re.sub(r"""(?:https?|wss?)://[^\s'"<>]+|(?i:Bearer)\s+\S+|1//[\w-]+""", "[hidden]", value[:limit])
        return _assignment.sub(r"\1[hidden]", text) + ("… [truncated]" if len(value) > limit else "")
    return value


def connect():
    return sqlite3.connect(directory() / "events.db", timeout=2)


class Cell:
    """Bounded, ordered IOPub preview separate from agent logs and tool replies."""
    limit = 512 * 1024
    formats = ("text/html", "image/png", "image/jpeg", "image/svg+xml",
               "text/markdown", "application/json", "text/plain")

    def __init__(self, code):
        self.code = code[:32768]
        self.outputs = []
        self.clear_next = False
        self.truncated = len(code) > 32768
        self.used = 0
        self.captured = False

    def append(self, event):
        # Preview errors must never interfere with notebook execution.
        try:
            self._append(event)
        except Exception:
            self.truncated = True

    def _append(self, event):
        kind = event["type"]
        if kind == "clear_output":
            self.clear_next = True
            if event.get("wait"):
                return
        elif kind not in ("stream", "error", "display_data", "execute_result", "update_display_data"):
            return
        self.captured = True
        if self.clear_next:
            self.outputs.clear()
            self.clear_next = False
            self.used = 0
            if kind == "clear_output":
                return
        if kind in ("stream", "error"):
            fmt = "stderr" if kind == "error" or event.get("stream") == "stderr" else "stdout"
            value = event["text"]
            if self.outputs and self.outputs[-1]["format"] == fmt:
                prior = self.outputs.pop()["value"]
                self.used -= len(prior)
                value = prior + value[-32768:]
                if len(value) > 32768 or len(event["text"]) > 32768:
                    self.truncated = True
                value = value[-32768:]
        else:
            data = event.get("_mime") or {}
            for fmt in self.formats:
                if fmt not in data:
                    continue
                value = data[fmt]
                if fmt == "application/json":
                    value = json.dumps(value, indent=2, ensure_ascii=False)
                elif isinstance(value, list):
                    value = "".join(value)
                if isinstance(value, str) and len(value) <= (self.limit if fmt.startswith("image/") else 32768):
                    break
                self.truncated = True
            else:
                fmt, value = "text/plain", event.get("text", "")
        display = event.get("_display")
        if kind == "update_display_data":
            for i, prev in enumerate(self.outputs):
                if display and prev.get("display") == display:
                    size = self.used - len(prev["value"]) + len(value)
                    if size <= self.limit:
                        self.outputs[i] = dict(format=fmt, value=value, display=display)
                        self.used = size
                    else:
                        self.truncated = True
            return
        if len(value) > 32768 and not fmt.startswith("image/"):
            value = value[-32768:]
            self.truncated = True
        if len(value) > self.limit:
            self.truncated = True
            return
        while self.outputs and (len(self.outputs) >= 64 or self.used + len(value) > self.limit):
            self.used -= len(self.outputs.pop(0)["value"])
            self.truncated = True
        self.used += len(value)
        self.outputs.append(dict(format=fmt, value=value, display=display))

    def snapshot(self):
        return dict(code=self.code, captured=self.captured, outputs=list(self.outputs), truncated=self.truncated)


def serialize_cell(cell):
    safe = dict(code=clean(cell["code"]), captured=cell["captured"], truncated=cell["truncated"], outputs=[])
    for item in cell["outputs"]:
        fmt, value = item["format"], item["value"]
        if fmt in ("image/png", "image/jpeg"):
            try:
                value = "".join(value.split())
                base64.b64decode(value, validate=True)
            except ValueError:
                safe["truncated"] = True
                continue
        elif fmt == "image/svg+xml":
            # SVG namespace URIs are identifiers, not external resources.
            value = re.sub(r"""http://www\.w3\.org/(?:2000/svg|1999/xlink)(?=['"])""",
                           lambda match: match.group().replace("http:", "http&#58;"), value)
            value = clean(value, Cell.limit)
        else:
            value = clean(value)
        safe["outputs"].append(dict(format=fmt, value=value))
    return json.dumps(safe, ensure_ascii=False)


def details(ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 16 or not all(isinstance(k,str) for k in ids):
        raise ValueError("Invalid selection")
    marks = ",".join("?" for _ in ids)
    with closing(connect()) as db:
        rows = db.execute(f"SELECT e.data,c.data FROM events e LEFT JOIN cells c ON c.id=e.id WHERE e.id IN ({marks})", ids)
        return [dict(json.loads(event), cell=json.loads(cell) if cell else None) for event, cell in rows]


def prepare():
    directory().mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(connect()) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, updated REAL, data TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS cells (id TEXT PRIMARY KEY, data TEXT)")
    (directory() / "live").touch()


def recent():
    with closing(connect()) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT data FROM events ORDER BY updated DESC LIMIT 500")]


def _write():
    while True:
        key, event = _queue.get()
        try:
            cell = event.pop("_cell", None)
            preview = serialize_cell(cell) if cell else None
            data = json.dumps(clean(event), ensure_ascii=False)
            if len(data) > 100000:
                event["result"] = data[:64000] + "… [truncated]"
                data = json.dumps(clean(event), ensure_ascii=False)
            with closing(connect()) as db, db:
                db.execute("INSERT OR REPLACE INTO events VALUES (?,?,?)", (key, time.time(), data))
                db.execute("DELETE FROM events WHERE id IN (SELECT id FROM events ORDER BY updated DESC LIMIT -1 OFFSET 500)")
                if preview:
                    db.execute("INSERT OR REPLACE INTO cells VALUES (?,?)", (key, preview))
                db.execute("DELETE FROM cells WHERE id NOT IN (SELECT id FROM events)")
        except Exception:
            pass  # Diagnostics must never break a tool call.
        finally:
            _queue.task_done()


def publish(event):
    global _worker
    try:
        if enabled():
            with _lock:
                if _worker is None:
                    _worker = threading.Thread(target=_write, daemon=True)
                    _worker.start()
            _queue.put_nowait((event["id"], event.copy()))
    except Exception:
        pass


def start(tool, args, runtime):
    try:
        if not enabled():
            return None
        job = args.get("job") or args.get("id")
        account = runtime.target(args.get("account"), args.get("session"), job)
        event = dict(id=uuid.uuid4().hex, time=time.time(), tool=tool, account=account,
                     session=args.get("session"), job=job, args=args, state="running", pid=os.getpid())
        if tool in {"kaggle_files", "kaggle_notebook", "kaggle_stop", "kaggle_run", "kaggle_shell", "kaggle_transfer", "kaggle_job"}:
            agent = runtime.agents.get(account)
            if agent:
                try:
                    with agent._lock:
                        entry = agent._entry(args.get("session"), job=job)
                        event.update(session=entry.handle, session_id=getattr(entry.value, "session_id", None))
                except Exception:
                    pass
        publish(event)
        return event
    except Exception:
        return None


def finish(event, result, failed=False):
    if event:
        if not isinstance(result, dict):
            result = {"value": result}
        for field in ("session", "session_id", "job", "account"):
            if result.get(field):
                event[field] = result[field]
        failed = failed or result.get("status") == "error" or result.get("execution_status") == "error" or bool(result.get("exit_code"))
        event.update(result=result, state="error" if failed else "done", duration=time.time()-event["time"])
        publish(event)


def progress(task, entry, account):
    now = time.time()
    cell = getattr(task, "cell", None)
    first_cell = cell and not getattr(task, "_emitted_code", False)
    first_output = cell and cell.captured and not getattr(task, "_emitted_output", False)
    if not enabled() or (not first_cell and not first_output and not task.done.is_set() and now - getattr(task, "_last_emit", 0) < .5):
        return
    task._last_emit = now
    if first_cell:
        task._emitted_code = True
    if first_output:
        task._emitted_output = True
    failed = task.error or (task.result or {}).get("execution_status") == "error"
    publish(dict(id=task.id, job=task.id, account=account, session=task.session,
                 session_id=getattr(entry.value, "session_id", None), slug=entry.slug,
                 tool="job." + task.kind, time=now, pid=os.getpid(),
                 _cell=cell.snapshot() if cell else None,
                 state="running" if not task.done.is_set() else "error" if failed else "done",
                 result=dict(output=task.text[-24000:], execution=dict(task.execution),
                             events=task.events[-30:], error=task.error,
                             summary={k:v for k,v in (task.result or {}).items() if k!="text"})))
