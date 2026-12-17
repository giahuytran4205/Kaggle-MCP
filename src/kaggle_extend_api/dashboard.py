"""Loopback dashboard. No endpoint creates or stops a Kaggle session."""
import argparse
import base64
import datetime
import http.client
import json
import mimetypes
import os
import re
import secrets
import signal
import sys
import threading
import time
import webbrowser
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import websocket

from . import accounts, journal, session_cache
from .client import KaggleSessionClient
from .shell import terminal
from .runtime import AccountRuntime
from .storage import atomic_json

WEB = Path(__file__).with_name("web")


def candidates():
    cache = session_cache._read()
    result = accounts.list_accounts()
    for profile in result["accounts"]:
        owner = profile["username"] or profile["account"]
        profile["sessions"] = [
            dict(id=sid, slug=key.partition(":")[2])
            for key, sid in reversed(cache.items()) if key.startswith(owner + ":") and isinstance(sid, int)
        ]
    return result


def resolve(account, sid):
    accounts.ensure_enabled(account)
    return KaggleSessionClient(account=account).connect_session(int(sid), timeout=12).tools


def kernels(tools):
    return [{key: k.get(key) for key in ("id", "name", "execution_state", "last_activity", "connections")}
            for k in tools.list_kernels()]


class Channel:
    def __init__(self, account, sid, kernel=None):
        self.account, self.sid, self.kernel = account, sid, kernel
        self.lock = threading.Lock()
        self.input_ready = threading.Event()
        self.output_ready = threading.Event()
        self.socket = None
        self.data = bytearray()
        self.output = bytearray()
        self.size = (28, 90)
        self.last = time.monotonic()
        self.state = "connecting"
        self.closed = False
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()

    def stopped(self):
        return self.closed or time.monotonic() - self.last > 25

    def connected(self):
        self.state = "connected"
        self.input_ready.set()
        self.output_ready.set()

    def emit(self, data):
        with self.lock:
            self.output.extend(data)
            del self.output[:-262144]
            self.output_ready.set()

    def take_input(self):
        if not self.input_ready.wait(1):
            if self.stopped():
                self.close()
            return None
        with self.lock:
            chunk = self.data[:8192]
            del self.data[:8192]
            if not self.data:
                self.input_ready.clear()
            return dict(bytes=base64.b64encode(chunk).decode(), rows=self.size[0], cols=self.size[1])

    def write(self, request):
        if self.kernel or self.stopped():
            raise ValueError("Channel is not writable")
        data = request.get("input", "").encode()
        size = tuple(max(2, min(int(request[k]), 500)) for k in ("rows", "cols"))
        with self.lock:
            if len(self.data) + len(data) > 262144:
                raise ValueError("Terminal input buffer full")
            self.last = time.monotonic()
            if data or self.size != size:
                self.size = size
                self.data.extend(data)
                self.input_ready.set()
        return {}

    def poll(self, request):
        self.last = time.monotonic()
        if not self.kernel and "rows" in request:
            self.write(request)
        if request.get("wait") and self.state not in ("failed", "closed"):
            self.output_ready.wait(6)
        with self.lock:
            payload = base64.b64encode(self.output).decode()
            self.output.clear()
            self.output_ready.clear()
            return dict(state=self.state, data=payload)

    def close(self):
        self.closed = True
        self.output_ready.set()
        self.input_ready.set()
        if self.socket:
            with suppress(OSError, websocket.WebSocketException):
                self.socket.abort()

    def work(self):
        try:
            remote = resolve(self.account, self.sid)
            if self.stopped():
                return
            if self.kernel:
                self.observe(remote)
            else:
                terminal(remote, self)
            self.state = "closed"
        except Exception:
            self.state = "closed" if self.closed else "failed"
        finally:
            self.output_ready.set()

    def observe(self, remote):
        if self.kernel not in {k["id"] for k in kernels(remote)}:
            raise ValueError("Unknown kernel")
        ws = websocket.create_connection(remote._ws_url(self.kernel), origin=remote.base_url, timeout=12)
        try:
            ws.settimeout(2)
            self.state = "connected"
            while not self.stopped():
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    break
                msg = json.loads(raw)
                if msg.get("channel") != "iopub":
                    continue
                content = msg["content"]
                kind = msg["header"]["msg_type"]
                text = content.get("text") or content.get("data", {}).get("text/plain", "")
                if kind == "execute_input":
                    text = f"\nIn [{content.get('execution_count')}]:\n{content.get('code')}\n"
                elif kind == "status":
                    text = f"\n[{content.get('execution_state')}]\n"
                elif kind == "error":
                    text = "\n".join(content.get("traceback", []))+"\n"
                if text:
                    self.emit(journal.clean("".join(text)).encode())
        finally:
            ws.close(timeout=1)


class Dashboard(ThreadingHTTPServer):
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), Handler)
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.key = secrets.token_urlsafe(32)
        self.channels = {}
        self.runtime = AccountRuntime()
        self.lock = threading.Lock()
        self.heartbeat = 0
        journal.prepare()

    def service_actions(self):
        if time.monotonic() - self.heartbeat > 5:
            self.heartbeat = time.monotonic()
            (journal.directory() / "live").touch()
            with self.lock:
                for key, channel in list(self.channels.items()):
                    if channel.stopped():
                        channel.close()
                        del self.channels[key]

    def account_action(self, args):
        action = args.get("action", "list")
        if action == "list":
            return candidates()
        account = accounts.account_name(args["account"])
        if accounts.credential_path(account) == accounts.root() / "accounts.json":
            raise ValueError("Reserved profile name")
        if action == "login":
            return self.runtime.login(account, force=args.get("force") is True, launch_browser=False)
        if action == "display_name":
            return accounts.set_display_name(account, args["display_name"])
        if action in ("status", "cancel"):
            with self.runtime.lock:
                flow = self.runtime.logins.get(account)
                if flow:
                    if action == "cancel" and flow.status()["status"] == "pending":
                        flow.cancel()
                    return flow.status()
            known = accounts.list_accounts()["accounts"]
            signed_in = any(p["account"] == account and p["logged_in"] for p in known)
            return {"status": "authenticated" if signed_in else "logged_out", "account": account}
        if action == "use":
            return accounts.use(account)
        if action == "logout" and args.get("confirm") is True:
            return self.runtime.logout(account)
        raise ValueError("Invalid account action")

    def action(self, path, args):
        if path == "/ping":
            return {"ok": True, "port": self.server_port, "pid": os.getpid()}
        if path == "/shutdown":
            threading.Thread(target=self.shutdown, daemon=True).start()
            return {"stopping": True, "port": self.server_port, "pid": os.getpid()}
        if path == "/accounts":
            return self.account_action(args)
        if path == "/cells":
            return journal.details(args["ids"])
        if path == "/events":
            events = journal.recent()
            if args.get("id"):
                return next(e for e in events if e["id"] == args["id"])
            return [dict({k:v for k,v in e.items() if k not in ("args","result")},
                         has_code=bool((e.get("args") or {}).get("code") or (e.get("args") or {}).get("source")))
                    for e in events]
        if path in ("/poll", "/close", "/input"):
            channel = self.channels[args["id"]]
            if path == "/input":
                return channel.write(args)
            if path == "/close":
                channel.close()
                return {}
            return channel.poll(args)
        account = accounts.account_name(args["account"])
        if path == "/quota":
            accounts.ensure_enabled(account)
            return KaggleSessionClient(account=account).quota()
        sid = int(args["sid"])
        if path == "/kernels":
            return kernels(resolve(account, sid))
        if path in ("/watch", "/terminal"):
            kernel = args["kernel"] if path == "/watch" else None
            if path == "/watch" and not kernel:
                raise ValueError()
            with self.lock:
                if sum(not c.stopped() for c in self.channels.values()) >= 8:
                    raise ValueError()
                key = secrets.token_hex(16)
                self.channels[key] = Channel(account, sid, kernel)
                return {"id":key,"duplex":True}
        raise ValueError()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b"", mime="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", mime+"; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return "http://" + self.headers.get("Host", "") == self.server.origin

    def do_GET(self):
        path = WEB / ("index.html" if self.path == "/" else self.path[1:])
        if not self.valid_host() or not path.resolve().is_relative_to(WEB.resolve()) or not path.is_file():
            return self.reply(404)
        self.reply(200, path.read_bytes(), mimetypes.guess_type(path.name)[0] or "text/plain")

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != self.server.origin
                or not secrets.compare_digest(self.headers.get("X-Dashboard-Key","").encode(), self.server.key.encode())):
            return self.reply(403)
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 131072:
                raise ValueError()
            data = self.server.action(self.path, json.loads(self.rfile.read(length)))
            response = json.dumps(data).encode()
        except Exception:
            return self.reply(400)
        self.reply(200, response)


def _local_post(port, path, key, body=b"{}", timeout=1.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        origin = f"http://127.0.0.1:{port}"
        conn.request(
            "POST",
            path,
            body=body,
            headers={
                "Host": f"127.0.0.1:{port}",
                "Origin": origin,
                "X-Dashboard-Key": key,
                "Content-Type": "application/json",
                "Content-Length": str(len(body)),
            },
        )
        response = conn.getresponse()
        raw = response.read()
        data = None
        if raw:
            with suppress(ValueError):
                data = json.loads(raw)
        return response.status, data
    finally:
        conn.close()


def _extract_port_arg(argv):
    for i, arg in enumerate(argv):
        if arg == "--port" and i + 1 < len(argv):
            with suppress(ValueError):
                return int(argv[i + 1])
        if arg.startswith("--port="):
            with suppress(ValueError):
                return int(arg.split("=", 1)[1])
    return 8791


def _matches_dashboard_argv(argv):
    if not argv:
        return False
    if Path(argv[0]).name in ("kaggle-dashboard", "kaggle-dashboard.exe"):
        return True
    if len(argv) > 1 and Path(argv[1]).name in ("kaggle-dashboard", "kaggle-dashboard.exe"):
        return True
    for i, arg in enumerate(argv):
        if arg == "-m" and i + 1 < len(argv) and argv[i + 1] == "kaggle_extend_api.dashboard":
            return True
        if arg == "-mkaggle_extend_api.dashboard":
            return True
    return False


def _find_legacy_pid(port):
    proc = Path("/proc")
    if not proc.is_dir():
        return None
    uid = os.getuid() if hasattr(os, "getuid") else None
    self_pid = os.getpid()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == self_pid:
            continue
        try:
            if uid is not None and entry.stat().st_uid != uid:
                continue
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
        if _matches_dashboard_argv(argv) and _extract_port_arg(argv) == port:
            return pid
    return None


def _parse_state_file(path):
    if not re.fullmatch(r"\d+", path.stem):
        return None
    port = int(path.stem)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    url = data.get("url")
    prefix = f"http://127.0.0.1:{port}/#"
    if not isinstance(url, str) or not url.startswith(prefix):
        return None
    key = url[len(prefix):]
    if not key:
        return None
    pid = data.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        pid = None
    started_at = data.get("started_at")
    if not isinstance(started_at, (int, float)) or isinstance(started_at, bool):
        with suppress(OSError):
            started_at = path.stat().st_mtime
    return {
        "port": port,
        "path": path,
        "url": url,
        "origin": f"http://127.0.0.1:{port}",
        "key": key,
        "pid": pid,
        "started_at": started_at if isinstance(started_at, (int, float)) else None,
    }


def probe_instance(path):
    port = int(path.stem) if re.fullmatch(r"\d+", path.stem) else None
    entry = _parse_state_file(path)
    if entry is None:
        return {"port": port, "path": path, "status": "stale", "supports_shutdown": False}
    try:
        status, data = _local_post(entry["port"], "/ping", entry["key"], timeout=1.0)
    except (OSError, http.client.HTTPException, ValueError):
        return {**entry, "status": "stale", "supports_shutdown": False}
    if status == 200 and isinstance(data, dict) and data.get("ok"):
        pid = data.get("pid")
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
            pid = entry["pid"]
        return {**entry, "pid": pid, "status": "running", "supports_shutdown": True}
    if status == 400:
        pid = entry["pid"] or _find_legacy_pid(entry["port"])
        return {**entry, "pid": pid, "status": "running", "supports_shutdown": False}
    return {**entry, "status": "stale", "supports_shutdown": False}


def list_instances(prune_stale=True):
    root = journal.directory()
    if not root.is_dir():
        return []
    files = sorted(
        (p for p in root.glob("*.json") if re.fullmatch(r"\d+", p.stem)),
        key=lambda p: int(p.stem),
    )
    instances = []
    for path in files:
        info = probe_instance(path)
        if info["status"] == "running":
            instances.append(info)
        elif prune_stale:
            path.unlink(missing_ok=True)
    return instances


def _public_info(info):
    return {
        "port": info["port"],
        "pid": info.get("pid"),
        "status": info["status"],
        "origin": info.get("origin"),
        "started_at": info.get("started_at"),
    }


def _pid_alive(pid):
    if not pid:
        return False
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        with suppress(OSError):
            text = stat_file.read_text(encoding="utf-8", errors="replace")
            rparen = text.rfind(")")
            if rparen != -1 and text[rparen + 2:rparen + 3] == "Z":
                return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _port_stopped(port, key):
    try:
        status, _ = _local_post(port, "/ping", key, timeout=0.4)
    except (OSError, http.client.HTTPException, ValueError):
        return True
    return status == 403


def _wait_stopped(port, key, pid, timeout):
    check_pid = bool(pid and pid != os.getpid())
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_stopped(port, key) and (not check_pid or not _pid_alive(pid)):
            return True
        time.sleep(0.08)
    return _port_stopped(port, key) and (not check_pid or not _pid_alive(pid))


def stop_instance(info, force=False, timeout=5.0):
    port = info["port"]
    pid = info.get("pid")
    if info["status"] != "running":
        info["path"].unlink(missing_ok=True)
        return {"port": port, "pid": pid, "status": "cleaned"}

    external_pid = pid if pid and pid != os.getpid() else None
    if info.get("supports_shutdown"):
        with suppress(OSError, http.client.HTTPException):
            _local_post(port, "/shutdown", info["key"], timeout=1.5)
    elif external_pid:
        sig = signal.SIGINT if os.name != "nt" else signal.SIGTERM
        with suppress(OSError):
            os.kill(external_pid, sig)
    else:
        return {
            "port": port,
            "pid": pid,
            "status": "failed",
            "error": f"Could not determine process ID for legacy dashboard on port {port}",
        }

    if _wait_stopped(port, info["key"], pid, timeout):
        info["path"].unlink(missing_ok=True)
        return {"port": port, "pid": pid, "status": "stopped"}

    if external_pid and os.name != "nt":
        with suppress(OSError):
            os.kill(external_pid, signal.SIGTERM)
        if _wait_stopped(port, info["key"], pid, 1.0):
            info["path"].unlink(missing_ok=True)
            return {"port": port, "pid": pid, "status": "stopped"}
        if force and hasattr(signal, "SIGKILL"):
            with suppress(OSError):
                os.kill(external_pid, signal.SIGKILL)
            if _wait_stopped(port, info["key"], pid, 1.0):
                info["path"].unlink(missing_ok=True)
                return {"port": port, "pid": pid, "status": "killed"}
    elif external_pid and force:
        with suppress(OSError):
            os.kill(external_pid, signal.SIGTERM)
        if _wait_stopped(port, info["key"], pid, 1.0):
            info["path"].unlink(missing_ok=True)
            return {"port": port, "pid": pid, "status": "killed"}

    return {
        "port": port,
        "pid": pid,
        "status": "failed",
        "error": f"Dashboard on port {port} did not stop",
    }


def _format_started(started_at):
    if not isinstance(started_at, (int, float)):
        return "-"
    return datetime.datetime.fromtimestamp(started_at).strftime("%Y-%m-%d %H:%M:%S")


def _print_instances(instances):
    if not instances:
        print("No running dashboards.")
        return
    rows = [
        (
            str(item["port"]),
            str(item["pid"]) if item.get("pid") is not None else "-",
            _format_started(item.get("started_at")),
            item["origin"],
        )
        for item in instances
    ]
    headers = ("PORT", "PID", "STARTED", "URL")
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    for row in rows:
        print(fmt.format(*row))


def _open_dashboard(port, parser):
    link = journal.directory() / f"{port}.json"
    if not link.is_file():
        parser.error(f"No running dashboard on port {port}. Start kaggle-dashboard first.")
    info = probe_instance(link)
    if info["status"] != "running":
        link.unlink(missing_ok=True)
        parser.error(f"Dashboard on port {port} is no longer running. Start kaggle-dashboard first.")
    webbrowser.open(info["url"])


def _serve(port, no_browser=False, replace=False):
    link = journal.directory() / f"{port}.json"
    if link.is_file():
        existing = probe_instance(link)
        if existing["status"] == "running":
            if not replace:
                pid_note = f" (PID {existing['pid']})" if existing.get("pid") else ""
                raise SystemExit(
                    f"Port {port} is already in use by a running dashboard{pid_note}. "
                    f"Use --open to open it, --replace to restart it, or 'kaggle-dashboard stop {port}'."
                )
            result = stop_instance(existing)
            if result["status"] == "failed":
                raise SystemExit(result["error"])
        else:
            link.unlink(missing_ok=True)

    try:
        server_cm = Dashboard(port)
    except OSError as exc:
        raise SystemExit(f"Could not bind 127.0.0.1:{port}: {exc}") from None

    with server_cm as server:
        url = server.origin + "/#" + server.key
        state_file = journal.directory() / f"{server.server_port}.json"
        atomic_json(
            state_file,
            {
                "url": url,
                "port": server.server_port,
                "pid": os.getpid(),
                "started_at": time.time(),
            },
        )
        print(f"Dashboard {server.origin} • Private launch link in {state_file}", flush=True)
        if not no_browser:
            webbrowser.open(url)
        previous_term = None
        can_signal = hasattr(signal, "SIGTERM") and threading.current_thread() is threading.main_thread()
        if can_signal:
            def _handle_term(signum, frame):
                threading.Thread(target=server.shutdown, daemon=True).start()

            previous_term = signal.signal(signal.SIGTERM, _handle_term)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if can_signal and previous_term is not None:
                signal.signal(signal.SIGTERM, previous_term)
            for channel in server.channels.values():
                channel.close()
            for channel in server.channels.values():
                channel.worker.join(timeout=5)
            state_file.unlink(missing_ok=True)


def _cmd_list(args):
    instances = list_instances(prune_stale=True)
    if args.json:
        print(json.dumps([_public_info(item) for item in instances], indent=2))
    else:
        _print_instances(instances)


def _cmd_stop(args, parser):
    requested_ports = []
    for port in [*args.ports, args.stop_port, args.port]:
        if port is not None and port not in requested_ports:
            requested_ports.append(port)

    if args.all and requested_ports:
        parser.error("Cannot combine --all with specific ports")

    results = []
    if args.all:
        targets = list_instances(prune_stale=True)
        if not targets:
            if args.json:
                print("[]")
            else:
                print("No running dashboards.")
            return
        results = [stop_instance(item, force=args.force) for item in targets]
    elif requested_ports:
        for port in requested_ports:
            path = journal.directory() / f"{port}.json"
            if not path.is_file():
                results.append({"port": port, "pid": None, "status": "not_running"})
                continue
            info = probe_instance(path)
            if info["status"] != "running":
                path.unlink(missing_ok=True)
                results.append({"port": port, "pid": info.get("pid"), "status": "not_running"})
                continue
            results.append(stop_instance(info, force=args.force))
    else:
        running = list_instances(prune_stale=True)
        if not running:
            if args.json:
                print("[]")
            else:
                print("No running dashboards.")
            return
        if len(running) > 1:
            if args.json:
                print(json.dumps({"error": "multiple_running", "instances": [_public_info(i) for i in running]}, indent=2))
            else:
                _print_instances(running)
                print(
                    "\nMultiple dashboards are running. Specify a port "
                    "(e.g. 'kaggle-dashboard stop 8791') or use '--all'.",
                    file=sys.stderr,
                )
            raise SystemExit(2)
        results = [stop_instance(running[0], force=args.force)]

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for item in results:
            pid_text = f" (PID {item['pid']})" if item.get("pid") is not None else ""
            if item["status"] in ("stopped", "killed", "cleaned"):
                print(f"Stopped dashboard on port {item['port']}{pid_text} [{item['status']}].")
            elif item["status"] == "not_running":
                print(f"No running dashboard on port {item['port']}.")
            else:
                print(item.get("error") or f"Failed to stop dashboard on port {item['port']}.", file=sys.stderr)

    if any(item["status"] in ("failed", "not_running") for item in results):
        raise SystemExit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=None, help="Port to bind or target (default: 8791)")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--open", action="store_true", help="Open an existing dashboard")
    parser.add_argument("--replace", action="store_true", help="Stop an existing dashboard on the port before starting")
    subparsers = parser.add_subparsers(dest="command")

    list_parser = subparsers.add_parser("list", aliases=["ls", "status"], help="List running local dashboards")
    list_parser.add_argument("--json", action="store_true", help="Print JSON output")

    stop_parser = subparsers.add_parser("stop", help="Stop running local dashboards")
    stop_parser.add_argument("ports", nargs="*", type=int, help="Dashboard ports to stop")
    stop_parser.add_argument("--port", dest="stop_port", type=int, default=None, help="Dashboard port to stop")
    stop_parser.add_argument("-a", "--all", action="store_true", help="Stop all running dashboards")
    stop_parser.add_argument("-f", "--force", action="store_true", help="Force kill if graceful shutdown times out")
    stop_parser.add_argument("--json", action="store_true", help="Print JSON output")

    open_parser = subparsers.add_parser("open", help="Open an existing dashboard in the browser")
    open_parser.add_argument("open_port", nargs="?", type=int, default=None, help="Dashboard port to open")
    open_parser.add_argument("--port", dest="open_port_opt", type=int, default=None, help="Dashboard port to open")

    start_parser = subparsers.add_parser("start", help="Start a local dashboard")
    start_parser.add_argument("--port", dest="start_port", type=int, default=None, help="Port to bind (default: 8791)")
    start_parser.add_argument("--no-browser", dest="start_no_browser", action="store_true")
    start_parser.add_argument("--replace", dest="start_replace", action="store_true", help="Stop an existing dashboard on the port before starting")

    args = parser.parse_args(argv)
    if args.command in ("list", "ls", "status"):
        _cmd_list(args)
        return
    if args.command == "stop":
        _cmd_stop(args, parser)
        return
    if args.command == "open":
        port = args.open_port if args.open_port is not None else args.open_port_opt
        if port is None:
            port = args.port
        if port is None:
            running = list_instances(prune_stale=True)
            port = running[0]["port"] if len(running) == 1 else 8791
        _open_dashboard(port, parser)
        return
    if args.command == "start":
        port = args.start_port if args.start_port is not None else args.port
        _serve(
            8791 if port is None else port,
            no_browser=args.start_no_browser or args.no_browser,
            replace=args.start_replace or args.replace,
        )
        return

    port = 8791 if args.port is None else args.port
    if args.open:
        _open_dashboard(port, parser)
        return
    _serve(port, no_browser=args.no_browser, replace=args.replace)


if __name__ == "__main__":
    main()
