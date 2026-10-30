"""Opt-in live regression for the default agent MCP, compatible with SDK 1/2.

Creates one CPU session on the specified TEST notebook; uses unique temporary
files, never changes persistence, and stops its session in finally. No signed
URL or credentials are printed or written. Run from an installed checkout.
"""

import argparse
import json
import queue
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from kaggle_extend_api import KaggleSessionClient


class Wire:
    def __init__(self):
        self.process = subprocess.Popen([sys.executable, "-m", "kaggle_extend_api.cli", "mcp"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, encoding="utf-8")
        self.responses = queue.Queue()
        self.number = 0
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "agent-live-smoke", "version": "1"}})
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def read(self):
        for line in self.process.stdout:
            self.responses.put(json.loads(line))

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, method, params):
        self.number += 1
        self.send({"jsonrpc": "2.0", "id": self.number, "method": method, "params": params})
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline:
            result = self.responses.get(timeout=max(0.01, deadline - time.monotonic()))
            if result.get("id") == self.number:
                if "error" in result:
                    raise RuntimeError("MCP protocol failure")
                return result["result"]
        raise TimeoutError("MCP tool response deadline exceeded")

    def call(self, name, **args):
        print("CALL", name, flush=True)
        response = self.request("tools/call", {"name": name, "arguments": args})
        if response.get("isError"):
            raise RuntimeError(name + ": " + response["content"][0]["text"])
        return json.loads(response["content"][0]["text"])

    def finish(self, result):
        deadline = time.monotonic() + 300
        while result.get("status") == "running" and time.monotonic() < deadline:
            result = self.call("kaggle_job", id=result["job"], wait=20)
        if result.get("status") != "done":
            raise RuntimeError("Job failed or exceeded smoke deadline: " + json.dumps(result))
        return result

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            else:
                self.process.terminate()
            self.process.wait(timeout=5)
        self.reader.join(timeout=5)
        if not self.reader.is_alive():
            self.process.stdout.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug", help="existing notebook dedicated to tests")
    args = parser.parse_args()
    wire = Wire()
    session_id = None
    prefix = "kea_agent_" + uuid.uuid4().hex[:10]
    try:
        tools = wire.request("tools/list", {})["tools"]
        print("Agent tools:", len(tools), "schema chars:", len(json.dumps(tools, ensure_ascii=False)), flush=True)
        assert wire.call("kaggle_status")["sessions"] == []
        owner = args.slug.split("/")[0]
        assert wire.call("kaggle_notebooks", user=owner, limit=2)["items"]
        pending = wire.call("kaggle_open", slug=args.slug, mode="create", wait=0)
        try:
            ready = wire.finish(pending)
        finally:
            state = wire.call("kaggle_status")
            session_id = next((s.get("session_id") for s in state["sessions"] if s.get("session_id")), None)
        assert ready["result"]["connection"] == "created"
        print("Created CPU session:", session_id, flush=True)
        assert wire.call("kaggle_open", slug=args.slug)["reused"]
        # Fresh client must independently discover its id/URL without create.
        fresh = KaggleSessionClient(auto_web_auth=False)
        discovered = fresh.find_session(args.slug, timeout=30)
        assert discovered and discovered.session_id == session_id
        assert discovered.tools.server_info()
        print("PASS cross-client session/URL discovery", flush=True)
        try:
            settings = wire.call("kaggle_settings", quota=True)
            assert settings["persistence"] in ("none", "files", "variables", "variables_and_files")
        except RuntimeError as exc:
            if "authentication_required" not in str(exc):
                raise
            print("PASS settings reports web authentication requirement (private notebook)", flush=True)
        code = (
            "from pathlib import Path as _kea_path\nimport json as _kea_json\n"
            f"_kea_path({prefix!r}).mkdir()\n"
            f"_kea_path({(prefix+'/test.ipynb')!r}).write_text(_kea_json.dumps({{'nbformat':4,'nbformat_minor':5,'metadata':{{}},'cells':[]}}))\n"
            "del _kea_path, _kea_json\nprint('KEA_AGENT_READY')"
        )
        assert "KEA_AGENT_READY" in wire.finish(wire.call("kaggle_run", code=code))["text"]
        path = prefix + "/text.txt"
        wire.call("kaggle_files", action="write", path=path, text="hello Kaggle agent")
        assert wire.call("kaggle_files", action="read", path=path, limit=100)["text"] == "hello Kaggle agent"
        assert len(wire.call("kaggle_files", path=prefix)["items"]) == 2
        with tempfile.TemporaryDirectory(prefix="kea_agent_download_") as tmp:
            local = Path(tmp) / "download.txt"
            wire.call("kaggle_files", action="download", path=path, local=str(local))
            assert local.read_text() == "hello Kaggle agent"
            wire.call("kaggle_files", action="upload", path=prefix + "/upload.txt", local=str(local))
            wire.call("kaggle_files", action="delete", path=prefix + "/upload.txt")
        nb = prefix + "/test.ipynb"
        wire.call("kaggle_notebook", action="append", path=nb, source="print(1)")
        assert len(wire.call("kaggle_notebook", action="list", path=nb)["cells"]) == 1
        wire.call("kaggle_notebook", action="replace", path=nb, index=0, source="print(2)")
        assert wire.call("kaggle_notebook", action="read", path=nb, index=0)["text"] == "print(2)"
        wire.call("kaggle_notebook", action="delete", path=nb, index=0)
        long = wire.finish(wire.call("kaggle_run", code="print('x'*7000)"))
        assert long["next_offset"] == 6000
        rest = wire.call("kaggle_job", id=long["job"], offset=6000, wait=0)
        assert long["text"] + rest["text"] == "x" * 7000 + "\n"
        error = wire.finish(wire.call("kaggle_run", code="raise ValueError('KEA_EXPECTED')"))
        assert error["execution_status"] == "error" and "KEA_EXPECTED" in error["text"]
        print("PASS all 9 agent tools, files/notebook CRUD, paged output, code error", flush=True)
    finally:
        if session_id:
            try:
                cleanup = f"import shutil as _kea_shutil\n_kea_shutil.rmtree({prefix!r}, ignore_errors=True)\ndel _kea_shutil"
                wire.finish(wire.call("kaggle_run", code=cleanup))
            finally:
                try:
                    wire.call("kaggle_stop")
                    print("Stopped CPU session:", session_id, flush=True)
                except Exception:
                    KaggleSessionClient().stop_session(session_id)
                    print("Stopped CPU session through fallback:", session_id, flush=True)
        wire.close()


if __name__ == "__main__":
    main()
