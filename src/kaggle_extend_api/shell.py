"""Independent, short-lived Jupyter kernels. Never borrow the training kernel."""
import base64
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import websocket

from .errors import ToolError
from .tools import JupyterTools


@contextmanager
def auxiliary(tools):
    # Use a separate HTTP pool, even when an agent owns the session.
    remote = JupyterTools(tools.base_url, timeout=20)
    existing = {k["id"] for k in remote.list_kernels()}
    kid = remote.start_kernel()["id"]
    if kid in existing or not re.fullmatch(r"[a-zA-Z0-9-]+", kid):
        raise ToolError("No independent kernel available")
    try:
        yield remote, kid
    finally:
        try:
            remote.kill_kernel(kid)
        except Exception:
            raise ToolError(f"Check auxiliary kernel {kid}. Cleanup failed. Do not repeat the command.") from None


def run_shell(tools, command, timeout):
    if not command.strip() or not 1 <= timeout <= 300:
        raise ValueError("Supply a nonempty command and timeout between 1 and 300 seconds")
    code = f"""
import os, signal, subprocess, tempfile, json
with tempfile.TemporaryFile() as log:
    process = subprocess.Popen(["/bin/bash", "-c", {command!r}], cwd="/kaggle/working",
        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    expired = False
    try:
        process.wait(timeout={int(timeout)})
    except subprocess.TimeoutExpired:
        expired = True
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
    log.seek(0)
    data = log.read(65537)
    print(json.dumps(dict(exit_code=process.returncode, timed_out=expired,
        truncated=len(data)>65536, output=data[:65536].decode("utf8","replace"))))
"""
    with auxiliary(tools) as (remote, kid):
        reply = remote.execute(code, kernel_id=kid, store_history=False, timeout=timeout + 30)
        if reply["status"] != "ok":
            raise ToolError("Shell execution uncertain. Check session before retrying.")
        return dict(json.loads(reply["stdout"]), kernel_id=kid)


def terminal(tools, channel):
    """Bridge a real PTY using only the Jupyter channels accepted by Kaggle."""
    code = Path(__file__).with_name("_pty_remote.py").read_text()
    with auxiliary(tools) as (remote, kid):
        ws = websocket.create_connection(remote._ws_url(kid), origin=remote.base_url, timeout=30)
        channel.socket = ws
        client = uuid.uuid4().hex

        def send(kind, channel, content, parent):
            header = dict(msg_id=uuid.uuid4().hex, msg_type=kind, version="5.3",
                          session=client, username="shell", date=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            ws.send(json.dumps(dict(header=header, parent_header=parent, channel=channel,
                                    content=content, metadata={}, buffers=[])))
            return header["msg_id"]

        finished = threading.Event()

        def forward(comm_id):
            try:
                while not finished.is_set() and not channel.stopped():
                    packet = channel.take_input()
                    if packet is not None:
                        send("comm_msg", "shell", {"comm_id": comm_id, "data": packet}, {})
            except Exception:
                if not finished.is_set():
                    ws.abort()

        thread = None
        comm_id = None
        try:
            mid = send("execute_request", "shell", dict(code=code, silent=False, store_history=False,
                       user_expressions={}, allow_stdin=False, stop_on_error=True), {})
            deadline = time.monotonic() + 10
            while not channel.stopped():
                if not comm_id:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ToolError("Terminal initialization timed out")
                    ws.settimeout(min(2, remaining))
                try:
                    raw = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue
                if not raw:
                    raise ToolError("Kernel connection closed")
                msg = json.loads(raw)
                kind = msg["header"]["msg_type"]
                content = msg["content"]
                if msg.get("parent_header", {}).get("msg_id") == mid:
                    if kind == "execute_reply" and content.get("status") != "ok":
                        raise ToolError("Terminal initialization failed")
                    if kind == "comm_open" and content.get("target_name") == "kaggle_mcp.pty" and not comm_id:
                        comm_id = content["comm_id"]
                        ws.settimeout(2)
                        channel.connected()
                        thread = threading.Thread(target=forward, args=(comm_id,), daemon=True)
                        thread.start()
                if comm_id and content.get("comm_id") == comm_id:
                    if kind == "comm_close":
                        return
                    if kind == "comm_msg":
                        channel.emit(base64.b64decode(content["data"]["bytes"], validate=True))
        finally:
            finished.set()
            channel.input_ready.set()
            if thread:
                thread.join(timeout=1)
            ws.close(timeout=1)
