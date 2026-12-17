import json
import os
import runpy
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api import dashboard, journal, shell
from kaggle_extend_api.agent import AgentError
from kaggle_extend_api.errors import ToolError
from kaggle_extend_api.runtime import AccountRuntime
from test_agent import opened


def test_busy_shell_does_not_take_job_slot(monkeypatch):
    agent, client = opened()
    entered, release = threading.Event(), threading.Event()

    def train(*args, **kwargs):
        entered.set()
        release.wait(5)
        return {"status": "ok", "stdout": "trained"}

    client.tools.execute.side_effect = train
    client.tools.base_url = "https://example.invalid/proxy"
    remote = Mock()
    remote.list_kernels.return_value = [{"id": "train"}]
    remote.start_kernel.return_value = {"id": "aux"}
    remote.execute.return_value = {"status": "ok", "stdout": '{"exit_code":0,"output":"hello"}'}
    monkeypatch.setattr(shell, "JupyterTools", lambda *a, **kw: remote)
    task = agent.run("train()", wait=0)
    try:
        assert entered.wait(2)
        assert agent.shell("echo hello", job=task["job"])["output"] == "hello"
        assert remote.execute.call_args.kwargs["kernel_id"] == "aux"
        remote.kill_kernel.assert_called_once_with("aux")
        assert agent.status()["sessions"][0]["job"] == task["job"]
        with pytest.raises(AgentError):
            agent.run("x")
        remote.start_kernel.return_value = {"id": "train"}
        with pytest.raises(ToolError):
            agent.shell("pwd")
        remote.kill_kernel.assert_called_once_with("aux")
    finally:
        release.set()
    assert agent.job(task["job"], wait=2)["text"] == "trained"


def test_cleanup_on_shell_error(monkeypatch):
    remote = Mock()
    remote.list_kernels.return_value = []
    remote.start_kernel.return_value = {"id": "new"}
    remote.execute.side_effect = ToolError("offline")
    monkeypatch.setattr(shell, "JupyterTools", lambda *a, **kw: remote)
    with pytest.raises(ToolError):
        shell.run_shell(Mock(), "date", 10)
    remote.kill_kernel.assert_called_once_with("new")


def test_terminal_uses_live_comm_on_old_ipykernel(monkeypatch):
    class DummyComm:
        pass

    comm = ModuleType("comm")
    comm.DummyComm = DummyComm
    comm.create_comm = Mock(return_value=DummyComm())
    ipython = ModuleType("IPython")
    ipython.get_ipython = Mock()
    legacy = ModuleType("ipykernel.comm")
    legacy.Comm = Mock()
    monkeypatch.setitem(sys.modules, "comm", comm)
    monkeypatch.setitem(sys.modules, "IPython", ipython)
    monkeypatch.setitem(sys.modules, "ipykernel.comm", legacy)

    bootstrap = runpy.run_path(str(Path(shell.__file__).with_name("_pty_remote.py")))
    kernel = object()
    assert bootstrap["open_channel"](kernel) is legacy.Comm.return_value
    legacy.Comm.assert_called_once_with(target_name="kaggle_mcp.pty", kernel=kernel)

    legacy.Comm.reset_mock()
    comm.create_comm.return_value = object()
    assert bootstrap["open_channel"](kernel) is comm.create_comm.return_value
    legacy.Comm.assert_not_called()


def test_journal_jobs_and_redaction(monkeypatch):
    assert not journal.enabled()
    journal.prepare()
    agent, _ = opened()
    runtime = AccountRuntime()
    runtime.agents[agent.account] = agent
    event = journal.start("kaggle_run", {"code": "api_key = 'PRIVATE'","account":agent.account},runtime)
    result = agent.run("print(1)", wait=2)
    journal.finish(event, dict(result, token="PRIVATE", text="https://host/PRIVATE Bearer PRIVATE"))
    journal._queue.join()
    records = journal.recent()
    assert "PRIVATE" not in json.dumps(records)
    assert any(e["tool"] == "job.run" and e["state"] == "done" for e in records)
    assert event["session_id"] == 101
    monkeypatch.setenv("KAGGLE_EXT_AUDIT", "0")
    assert not journal.enabled()


def test_dashboard_requires_local_origin_and_key():
    with dashboard.Dashboard(0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = server.origin + "/events"
            headers = {"X-Dashboard-Key":server.key, "Origin":server.origin}
            for override in [{"Origin":"https://example.org"}, {"Host":"example.org"}, {"X-Dashboard-Key":""}]:
                assert requests.post(url, json={}, headers={**headers, **override}, timeout=2).status_code == 403
            assert requests.post(url,json={},headers=headers,timeout=2).json()==[]
            assert requests.get(server.origin+"/",timeout=2).status_code==200
            assert requests.get(server.origin+"/dashboard.py",timeout=2).status_code==404
        finally:
            server.shutdown()
            worker.join()


def test_cell_mime_is_local_and_ordered(monkeypatch):
    from kaggle_extend_api.tools import JupyterTools
    from test_regressions import FakeWebSocket

    journal.prepare()
    agent, client = opened()
    remote = JupyterTools("https://example.invalid/k/test/proxy")
    remote._ensure_kernel = lambda: "notebook"
    client.tools.execute.side_effect = remote.execute
    ws = FakeWebSocket([
        ("iopub", "stream", {"name": "stdout", "text": "first\n"}, "self"),
        ("iopub", "display_data", {"data": {"text/html": "<b>initial</b>"},
                                   "transient": {"display_id": "item"}}, "self"),
        ("iopub", "update_display_data", {"data": {"text/html": "<b>final</b>"},
                                          "transient": {"display_id": "item"}}, "self"),
        ("iopub", "stream", {"name": "stderr", "text": "warn"}, "self"),
        ("iopub", "status", {"execution_state": "idle"}, "self"),
        ("shell", "execute_reply", {"status": "ok", "execution_count": 7}, "self"),
    ])
    monkeypatch.setattr("kaggle_extend_api.tools.websocket.create_connection", lambda *a, **kw: ws)
    result = agent.run("password = 'PRIVATE'", wait=2)
    trace = agent.job(result["job"], action="trace")
    journal._queue.join()
    assert "_mime" not in json.dumps(trace)
    assert "<b>" not in json.dumps([trace, result, journal.recent()])
    record, = journal.details([result["job"]])
    assert "PRIVATE" not in json.dumps(record)
    assert record["cell"]["outputs"] == [
        {"format": "stdout", "value": "first\n"},
        {"format": "text/html", "value": "<b>final</b>"},
        {"format": "stderr", "value": "warn"},
    ]
    assert record["result"]["summary"]["execution_count"] == 7
    with pytest.raises(ValueError):
        journal.details(["a"] * 17)


def test_bounded_clear_output_and_images():
    import xml.etree.ElementTree as ET
    cell = journal.Cell("chart()")
    cell.append({"type": "stream", "text": "test"})
    cell.append({"type": "clear_output", "wait": True})
    assert cell.outputs
    cell.append({"type": "display_data", "_mime": {"image/png": "invalid!"}})
    cell.append({"type": "display_data", "_mime": {
        "image/svg+xml": '<svg xmlns="http://www.w3.org/2000/svg"><text>abc</text></svg>'}})
    preview = json.loads(journal.serialize_cell(cell.snapshot()))
    assert preview["truncated"]
    svg, = preview["outputs"]
    assert ET.fromstring(svg["value"]).tag == "{http://www.w3.org/2000/svg}svg"
    cell.append({"type": "clear_output", "wait": False})
    assert not cell.outputs and cell.captured
    for i in range(80):
        cell.append({"type": "execute_result", "_mime": {"text/plain": "a" * 20000}})
    assert cell.used <= cell.limit and cell.truncated


def test_account_browser_flow_and_quota(monkeypatch):
    from kaggle_extend_api import accounts, oauth
    from test_oauth import callback

    def exchange(self, code, verifier, redirect):
        oauth._save_credentials({"username": "test", "refresh_token": "SYNTHETIC"}, self.account)
        return "test"

    monkeypatch.setattr(oauth.OAuthLogin, "exchange", exchange)
    client = Mock()
    client.return_value.quota.return_value = {"gpu": {"time_used": "0:10:30"}}
    monkeypatch.setattr(dashboard, "KaggleSessionClient", client)
    with dashboard.Dashboard(0) as server:
        def action(name, **params):
            return server.action("/accounts", dict(action=name, account="research", **params))

        login = action("login")
        assert login["status"] == "pending" and not login["browser_opened"]
        assert requests.get(callback(login, code="test"), timeout=3).status_code == 200
        assert action("status")["status"] == "authenticated"
        assert action("use")["active_account"] == "research"
        assert action("display_name", display_name=" Nhóm thị giác ") == {
            "account": "research", "display_name": "Nhóm thị giác"}
        assert action("login", force=True)["status"] == "pending"
        assert accounts.credential_path("research").exists()
        retry = action("status")
        assert requests.get(callback(retry, code="test"), timeout=3).status_code == 200
        assert action("list")["accounts"][0]["display_name"] == "Nhóm thị giác"
        assert action("list")["active_account"] == "research"
        with pytest.raises(ValueError):
            action("display_name", display_name="invalid\nname")
        action("display_name", display_name="")
        assert "display_name" not in action("list")["accounts"][0]
        assert "SYNTHETIC" not in json.dumps(action("list"))
        assert server.action("/quota", {"account": "research"})["gpu"]["time_used"] == "0:10:30"
        client.assert_called_once_with(account="research")
        with pytest.raises(ValueError):
            action("logout")
        assert accounts.credential_path("research").exists()
        assert not action("logout", confirm=True)["remote_sessions_stopped"]
        assert not accounts.credential_path("research").exists()
        assert action("login")["status"] == "pending"
        assert action("cancel")["error"]["code"] == "login_cancelled"
        with pytest.raises(ValueError):
            server.action("/accounts", dict(action="logout", account="accounts", confirm=True))


def test_duplex_channel_writes_and_idle_cleanup(monkeypatch):
    monkeypatch.setattr(dashboard.Channel, "work", lambda self: None)
    with dashboard.Dashboard(0) as server:
        reply = server.action("/terminal", {"account": "research", "sid": 7})
        assert reply["duplex"]
        key = reply["id"]
        channel = server.channels[key]
        channel.socket = Mock()
        channel.connected()
        server.action("/input", dict(id=key, input="abc", cols=99, rows=24))
        assert channel.take_input() == {"bytes": "YWJj", "cols": 99, "rows": 24}
        channel.emit(b"xyz")
        assert server.action("/poll", {"id": key, "wait": True})["data"] == "eHl6"
        channel.last -= 26
        server.service_actions()
        channel.socket.abort.assert_called_once()
        assert key not in server.channels


def _write_state(server):
    journal.prepare()
    path = journal.directory() / f"{server.server_port}.json"
    dashboard.atomic_json(
        path,
        {
            "url": f"{server.origin}/#{server.key}",
            "port": server.server_port,
            "pid": os.getpid(),
            "started_at": time.time(),
        },
    )
    return path


def test_dashboard_ping_and_shutdown_require_auth():
    with dashboard.Dashboard(0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            headers = {"X-Dashboard-Key": server.key, "Origin": server.origin}
            assert requests.post(server.origin + "/ping", json={}, headers={"Origin": server.origin}, timeout=2).status_code == 403
            assert requests.post(server.origin + "/shutdown", json={}, headers={"Origin": "https://example.org", "X-Dashboard-Key": server.key}, timeout=2).status_code == 403
            ping = requests.post(server.origin + "/ping", json={}, headers=headers, timeout=2)
            assert ping.status_code == 200
            assert ping.json() == {"ok": True, "port": server.server_port, "pid": os.getpid()}
            stop = requests.post(server.origin + "/shutdown", json={}, headers=headers, timeout=2)
            assert stop.status_code == 200
            assert stop.json()["stopping"] is True
            worker.join(timeout=3)
            assert not worker.is_alive()
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_dashboard_list_prunes_stale_and_hides_key(capsys):
    journal.prepare()
    stale = journal.directory() / "59999.json"
    stale.write_text('{"url": "http://127.0.0.1:59999/#dead"}', encoding="utf-8")
    with dashboard.Dashboard(0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            state = _write_state(server)
            dashboard.main(["list", "--json"])
            out = capsys.readouterr().out
            assert server.key not in out
            assert not stale.exists()
            items = json.loads(out)
            assert len(items) == 1
            assert items[0]["port"] == server.server_port
            assert items[0]["pid"] == os.getpid()
            assert items[0]["origin"] == server.origin
            assert "url" not in items[0]

            dashboard.main(["list"])
            table = capsys.readouterr().out
            assert server.key not in table
            assert str(server.server_port) in table
            assert str(os.getpid()) in table
            assert state.exists()
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_dashboard_stop_single_multiple_and_all(capsys):
    with dashboard.Dashboard(0) as s1, dashboard.Dashboard(0) as s2:
        w1 = threading.Thread(target=s1.serve_forever, daemon=True)
        w2 = threading.Thread(target=s2.serve_forever, daemon=True)
        w1.start()
        w2.start()
        try:
            p1 = _write_state(s1)
            p2 = _write_state(s2)

            with pytest.raises(SystemExit) as exc:
                dashboard.main(["stop"])
            assert exc.value.code == 2
            capsys.readouterr()

            dashboard.main(["stop", str(s1.server_port)])
            capsys.readouterr()
            w1.join(timeout=3)
            assert not w1.is_alive()
            assert not p1.exists()
            assert p2.exists()

            dashboard.main(["stop"])
            capsys.readouterr()
            w2.join(timeout=3)
            assert not w2.is_alive()
            assert not p2.exists()
        finally:
            s1.shutdown()
            s2.shutdown()
            w1.join(timeout=3)
            w2.join(timeout=3)

    with dashboard.Dashboard(0) as s1, dashboard.Dashboard(0) as s2:
        w1 = threading.Thread(target=s1.serve_forever, daemon=True)
        w2 = threading.Thread(target=s2.serve_forever, daemon=True)
        w1.start()
        w2.start()
        try:
            p1 = _write_state(s1)
            p2 = _write_state(s2)
            dashboard.main(["stop", "--all", "--json"])
            result = json.loads(capsys.readouterr().out)
            assert {r["status"] for r in result} == {"stopped"}
            w1.join(timeout=3)
            w2.join(timeout=3)
            assert not p1.exists() and not p2.exists()
        finally:
            s1.shutdown()
            s2.shutdown()
            w1.join(timeout=3)
            w2.join(timeout=3)


def test_dashboard_replace_and_conflict():
    journal.prepare()
    env = {**os.environ, "PYTHONPATH": str(Path(dashboard.__file__).resolve().parents[1])}
    old_proc = subprocess.Popen(
        [sys.executable, "-m", "kaggle_extend_api.dashboard", "--port", "0", "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    new_thread = None
    state_file = None
    try:
        line = old_proc.stdout.readline()
        assert "127.0.0.1:" in line
        files = list(journal.directory().glob("*.json"))
        assert len(files) == 1
        state_file = files[0]
        old_info = dashboard.probe_instance(state_file)
        port = old_info["port"]
        assert old_info["status"] == "running"

        with pytest.raises(SystemExit) as exc:
            dashboard.main(["--port", str(port), "--no-browser"])
        assert "already in use" in str(exc.value)

        def run_replace():
            dashboard.main(["--port", str(port), "--no-browser", "--replace"])

        new_thread = threading.Thread(target=run_replace, daemon=True)
        new_thread.start()
        assert old_proc.wait(timeout=5) == 0

        deadline = time.monotonic() + 5
        new_info = None
        while time.monotonic() < deadline:
            if state_file.exists():
                probed = dashboard.probe_instance(state_file)
                if probed["status"] == "running" and probed["key"] != old_info["key"]:
                    new_info = probed
                    break
            time.sleep(0.05)
        assert new_info is not None
        assert dashboard.stop_instance(new_info)["status"] == "stopped"
        new_thread.join(timeout=5)
        assert not new_thread.is_alive()
        assert not state_file.exists()
    finally:
        if old_proc.poll() is None:
            old_proc.kill()
            old_proc.wait(timeout=5)
        if state_file is not None:
            state_file.unlink(missing_ok=True)


def test_legacy_instance_probe_and_sigint_stop(monkeypatch):
    journal.prepare()
    with dashboard.Dashboard(0) as server:
        port = server.server_port
        path = journal.directory() / f"{port}.json"
        dashboard.atomic_json(path, {"url": f"{server.origin}/#{server.key}"})
        monkeypatch.setattr(dashboard, "_local_post", lambda p, ep, k, **kw: (400, None))
        monkeypatch.setattr(dashboard, "_find_legacy_pid", lambda p: 424242 if p == port else None)

        info = dashboard.probe_instance(path)
        assert info["status"] == "running"
        assert info["supports_shutdown"] is False
        assert info["pid"] == 424242

        signals = []
        monkeypatch.setattr(dashboard.os, "kill", lambda pid, sig: signals.append((pid, sig)))
        monkeypatch.setattr(dashboard, "_wait_stopped", lambda p, k, pid, t: True)
        res = dashboard.stop_instance(info)
        assert res["status"] == "stopped"
        assert signals[0][0] == 424242
        assert not path.exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX SIGTERM check")
def test_dashboard_subprocess_sigterm_cleanup():
    journal.prepare()
    proc = subprocess.Popen(
        [sys.executable, "-m", "kaggle_extend_api.dashboard", "--port", "0", "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(dashboard.__file__).resolve().parents[1])},
    )
    try:
        line = proc.stdout.readline()
        assert "127.0.0.1:" in line
        files = list(journal.directory().glob("*.json"))
        assert len(files) == 1
        state = json.loads(files[0].read_text(encoding="utf-8"))
        assert state["pid"] == proc.pid

        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=5) == 0
        assert not files[0].exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
