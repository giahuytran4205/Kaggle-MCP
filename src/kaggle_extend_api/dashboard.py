"""Loopback dashboard. No endpoint creates or stops a Kaggle session."""
import argparse
import base64
import json
import mimetypes
import secrets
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8791)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--open", action="store_true", help="Open an existing dashboard")
    args = parser.parse_args()
    if args.open:
        link = journal.directory() / f"{args.port}.json"
        if not link.is_file():
            parser.error("Start kaggle-dashboard first")
        url = json.loads(link.read_text())["url"]
        if not url.startswith(f"http://127.0.0.1:{args.port}/#"):
            parser.error("Invalid local dashboard link")
        webbrowser.open(url)
        return
    with Dashboard(args.port) as server:
        url = server.origin + "/#" + server.key
        from .storage import atomic_json
        atomic_json(journal.directory() / f"{server.server_port}.json", {"url":url})
        print(f"Dashboard {server.origin} • Private launch link in {journal.directory()}/{server.server_port}.json", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            for channel in server.channels.values():
                channel.close()
            for channel in server.channels.values():
                channel.worker.join(timeout=5)
            (journal.directory() / f"{server.server_port}.json").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
