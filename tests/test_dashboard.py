import json
import runpy
import sys
import threading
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
