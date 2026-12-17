"""Agent workflows: reuse, task polling, compact output and failure recovery."""

import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kaggle_extend_api import KaggleAgent, KernelSession
from kaggle_extend_api.agent import AgentError, error_detail
from kaggle_extend_api.errors import AuthenticationError, SessionDiscoveryUnavailable, SessionError, ToolError
from kaggle_extend_api.tools import JupyterTools
from test_mcp import StdioClient
from helpers import fake_client, response


class FakeClient:
    def __init__(self):
        self.created = 0
        self.stopped = []
        self.auth = SimpleNamespace(username="owner")
        self.tools = SimpleNamespace(
            execute=Mock(return_value={"status": "ok", "stdout": "hello\n", "stderr": "", "outputs": [], "error": None}),
            list_files=Mock(return_value={"type": "directory", "content": [
                {"name": f"f{i}", "path": f"f{i}", "type": "file", "size": i, "content": "omit"} for i in range(6)]}),
            read_text=Mock(return_value="abcdef"), write_text=Mock(),
            put_file=Mock(), get_file=Mock(return_value="C:/output.csv"), delete_file=Mock(),
            list_cells=Mock(return_value=[{"index": i, "type": "code", "first_line": "x" * 200} for i in range(4)]),
            get_cell=Mock(return_value="print('hello')"), append_cell=Mock(), set_cell=Mock(), delete_cell=Mock())
        self.find_session = Mock(return_value=None)
        self.active_sessions = Mock(return_value=[])
        self.raw = Mock(return_value={"kernels": [{"ref": "owner/demo", "title": "Demo", "extra": "omit"}]})

    def _normalize_slug(self, slug):
        return slug if "/" in slug else "owner/" + slug

    def create_session(self, slug, **kwargs):
        self.created += 1
        assert kwargs["wait"] is False
        return KernelSession(100 + self.created, f"operations/create-kernel-session/{100+self.created}", slug)

    def wait_session(self, session):
        session.mark_ready("https://example.invalid/k/1/SYNTHETIC_SIGNED_SECRET/proxy")
        session._tools = self.tools
        return session

    def stop_session(self, id):
        self.stopped.append(id)
        return {"session_id": id}



def complete(agent, result):
    text = result.get("text", "")
    while result.get("status") == "running":
        result = agent.job(result["job"], wait=1, offset=result.get("cursor", 0))
        text += result.get("text", "")
    result["text"] = text
    return result


def opened(client=None, **kwargs):
    client = client or FakeClient()
    agent = KaggleAgent(client, **kwargs)
    result = agent.open("demo", wait=1)
    assert result["status"] == "done", result
    return agent, client


def test_simple_workflow_remembers_session_reuses_and_hides_urls():
    agent, client = opened()
    assert agent.open("demo")["reused"]
    result = complete(agent, agent.run("print('hello')", wait=1))
    assert result["text"] == "hello\n"
    assert result["execution_status"] == "ok"
    assert client.created == 1
    assert "SYNTHETIC_SIGNED_SECRET" not in json.dumps(agent.status())
    assert "jupyter" not in json.dumps(result)
    assert agent.stop()["state"] == "stopped"
    assert agent.stop()["already_stopped"]
    assert client.stopped == [101]


def test_open_discovers_remote_session_without_creating():
    client = FakeClient()
    remote = client.wait_session(KernelSession(400, "operation", "owner/demo"))
    client.find_session.return_value = remote
    agent = KaggleAgent(client)
    result = agent.open("demo", wait=1)
    assert result["session_id"] == 400
    assert result["result"]["connection"] == "existing"
    assert client.created == 0
    assert complete(agent, agent.run("1+1", wait=1))["execution_status"] == "ok"


def test_resume_after_restart_never_creates():
    client = FakeClient()
    agent = KaggleAgent(client)
    result = agent.open(session_id=700, wait=1)
    assert result["session_id"] == 700
    assert client.created == 0
    assert not client.find_session.called


def test_discovery_error_is_not_mistaken_for_no_sessions():
    client = FakeClient()
    client.find_session.side_effect = AuthenticationError("synthetic failure")
    agent = KaggleAgent(client)
    result = agent.open("demo", wait=1)
    assert result["status"] == "error"
    assert result["error"]["code"] == "authentication_required"
    assert client.created == 0


def test_connect_only_does_not_allocate_and_create_mode_is_explicit():
    client = FakeClient()
    agent = KaggleAgent(client)
    assert agent.open("demo", mode="connect", wait=1)["error"]["code"] == "no_live_session"
    assert client.created == 0
    other = KaggleAgent(client)
    assert other.open("demo", mode="create", wait=1)["status"] == "done"
    assert client.created == 1
    assert client.find_session.call_count == 1


def test_pending_open_reused_and_stop_while_waiting():
    client = FakeClient()
    entered, release = threading.Event(), threading.Event()
    original = client.wait_session
    def wait(session):
        entered.set()
        assert release.wait(3)
        return original(session)
    client.wait_session = wait
    agent = KaggleAgent(client)
    result = agent.open("demo", wait=0)
    try:
        assert entered.wait(1)
        reused = agent.open("demo", wait=0)
        assert reused["reused"] and reused["job"] == result["job"]
        assert client.created == 1
        assert agent.stop()["state"] == "stopped"
    finally:
        release.set()
    assert agent.job(result["job"], wait=1)["status"] == "error"
    assert agent.status()["sessions"][0]["state"] == "stopped"


def test_busy_run_is_not_submitted_twice_and_polling_does_not_execute():
    agent, client = opened()
    entered, release = threading.Event(), threading.Event()
    def execute(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return {"status": "ok", "stdout": "done"}
    client.tools.execute.side_effect = execute
    result = agent.run("expensive()", wait=0)
    try:
        assert entered.wait(1)
        with pytest.raises(AgentError, match="running task"):
            agent.run("expensive()", wait=0)
        assert agent.job(result["job"], wait=0)["status"] == "running"
    finally:
        release.set()
    assert agent.job(result["job"], wait=1)["text"] == "done"
    assert client.tools.execute.call_count == 1


def test_long_output_is_paginated_without_duplicate_text_or_base64():
    agent, client = opened()
    client.tools.execute.return_value = {"status": "ok", "stdout": "a" * 7000, "outputs": [
        {"output_type": "stream", "text": "a" * 7000},
        {"output_type": "display_data", "data": {"text/plain": "figure", "image/png": "BASE64_NOT_FOR_CONTEXT"}}]}
    result = agent.run("display()", wait=1)
    assert len(result["text"]) == 6000
    assert result["next_offset"] == 6000
    following = agent.job(result["job"], offset=6000, wait=0)
    text = result["text"] + following["text"]
    assert text.count("a") < 7100
    assert "figure" in text and "image/png" in text and "BASE64_NOT_FOR_CONTEXT" not in text
    assert client.tools.execute.call_count == 1


def test_execution_timeout_blocks_followup_and_does_not_retry():
    agent, client = opened()
    client.tools.execute.return_value = {"status": "error", "error": {"ename": "KernelTimeout", "evalue": "deadline"}}
    result = complete(agent, agent.run("expensive()", wait=1))
    assert result["execution_status"] == "error" and "Do not repeat" in result["next_action"]
    with pytest.raises(AgentError, match="uncertain"):
        agent.run("expensive()", wait=0)
    assert client.tools.execute.call_count == 1
    agent.stop()


def test_jobs_bound_retention_and_recovery_error():
    agent, _ = opened(max_jobs=2)
    first = complete(agent, agent.run("1", wait=1))
    complete(agent, agent.run("2", wait=1))
    complete(agent, agent.run("3", wait=1))
    with pytest.raises(AgentError, match="evicted"):
        agent.job(first["job"], wait=0)


def test_files_notebook_reads_are_paged_writes_do_not_echo_input():
    agent, client = opened()
    files = agent.files(limit=2)
    assert len(files["items"]) == 2 and files["next_offset"] == 2
    assert "content" not in files["items"][0]
    assert agent.files("read", "f", limit=2)["text"] == "ab"
    written = agent.files("write", "f", text="long secret source")
    assert "long secret source" not in json.dumps(written)
    client.tools.write_text.assert_called_once_with("f", "long secret source")
    cells = agent.notebook("list", "n.ipynb", limit=2)
    assert len(cells["cells"]) == 2 and cells["next_offset"] == 2
    assert len(cells["cells"][0]["first_line"]) == 160
    assert agent.notebook("read", "n.ipynb", index=0, limit=5)["text"] == "print"
    assert "source" not in agent.notebook("replace", "n.ipynb", index=0, source="new source")
    with pytest.raises(ValueError, match="nonnegative"):
        agent.notebook("delete", "n.ipynb", index=-1)


@pytest.mark.parametrize("kwargs", [{"wait": 25}, {"wait": float("nan")}, {"accelerator": "bad"}, {"mode": "bad"}])
def test_invalid_open_options_never_allocate(kwargs):
    client = FakeClient()
    with pytest.raises(ValueError):
        KaggleAgent(client).open("demo", **kwargs)
    assert client.created == 0


def test_notebook_discovery_compact_errors_redact_and_status_needs_no_auth():
    client = FakeClient()
    agent = KaggleAgent(client)
    assert agent.notebooks()["items"] == [{"ref": "owner/demo", "title": "Demo"}]
    assert "extra" not in json.dumps(agent.notebooks())
    detail = error_detail(ToolError("Cannot connect https://proxy.invalid/k/SECRET/proxy/api"))
    assert "SECRET" not in json.dumps(detail)
    assert "SECRET" not in json.dumps(error_detail(ToolError("Cannot connect wss://proxy.invalid/k/SECRET/proxy/api/kernels")))
    assert error_detail(RuntimeError("SECRET"))["message"] == "Unexpected operation failure."
    assert KaggleAgent().status()["sessions"] == []


def test_latest_interactive_discovery_and_closed_operation():
    client = fake_client()
    client._web_rpc = Mock(return_value={"id": 123, "currentRunId": 999, "mostRecentRunId": 456})
    client.active_sessions = Mock(side_effect=SessionDiscoveryUnavailable("web discovery unavailable"))
    operation = Mock(return_value=SimpleNamespace(to_dict=lambda: {
        "done": True, "response": {"jupyterUrl": "https://proxy.invalid/k/secret/proxy"}}))
    client._refresh_auth = Mock()
    client._operations = SimpleNamespace(get_operation=operation)
    assert client.find_session("owner/demo").session_id == 456
    assert operation.call_args.args[0].name.endswith("/456")
    operation.return_value = SimpleNamespace(to_dict=lambda: {"done": True, "error": {"code": 1, "message": "The session has been closed/closing."}})
    with pytest.raises(SessionError, match="closed.*unavailable"):
        client.find_session("owner/demo")
    operation.side_effect = RuntimeError("404")
    with pytest.raises(SessionError, match="Cannot resolve"):
        client.find_session("owner/demo")


def test_account_discovery_rejects_anonymous_empty_success():
    client = fake_client()
    anonymous = response({"quotaLimits": {"cpuInteractive": 5}})
    identity = response({})
    http = SimpleNamespace(cookies=[], post=Mock(side_effect=[anonymous, identity]))
    with pytest.raises(SessionDiscoveryUnavailable, match="[Aa]nonymous empty"):
        client._post_web_rpc(http, "ListKernelSessions", {})
    assert identity.close.called and anonymous.close.called
    http.post = Mock(side_effect=[response({}), response({"id": 123})])
    assert client._post_web_rpc(http, "ListKernelSessions", {}) == {}
    client._web_rpc = Mock()
    client._web_rpc.return_value = {"sessions": [{"kernelId": 123, "kernelRunId": 456}]}
    assert client.active_sessions("owner/demo")[0]["kernelRunId"] == 456


def test_text_contents_checks_size_before_read_and_supports_direct_write():
    tools = JupyterTools("https://proxy.invalid/k/test/proxy")
    tools._req = Mock(side_effect=[SimpleNamespace(json=lambda: {"type": "file", "size": 4}),
                                   SimpleNamespace(json=lambda: {"format": "text", "content": "test"})])
    assert tools.read_text("space name.txt") == "test"
    assert "space%20name.txt" in tools._req.call_args.args[1]
    tools._req = Mock(return_value=SimpleNamespace(json=lambda: {"type": "file", "size": 3_000_000}))
    with pytest.raises(ToolError, match="limit"):
        tools.read_text("large.txt")
    assert tools._req.call_count == 1
    tools._req = Mock()
    tools.write_text("test.txt", "hello")
    assert tools._req.call_args.kwargs["json"] == {"type": "file", "format": "text", "content": "hello"}


def test_default_stdio_has_small_tools_and_actionable_validation():
    client = StdioClient([sys.executable, "-m", "kaggle_extend_api.cli", "mcp"])
    try:
        initialized = client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "agent-tests", "version": "1"}})
        assert "kaggle_open" in initialized["instructions"]
        client.notify("notifications/initialized")
        tools = client.request("tools/list", {})["tools"]
        assert len(tools) == 13
        assert all("url" not in t["inputSchema"].get("properties", {}) for t in tools)
        listed = client.request("tools/call", {"name": "kaggle_status", "arguments": {}})
        assert not listed.get("isError")
        error = client.request("tools/call", {"name": "kaggle_run", "arguments": {"code": "1"}})
        assert error["isError"] and "session_not_found" in error["content"][0]["text"]
        assert json.loads(error["content"][0]["text"])["code"] == "session_not_found"
        assert not listed.get("structuredContent")
        invalid = client.request("tools/call", {"name": "kaggle_files", "arguments": {"action": "invalid"}})
        assert invalid["isError"]
        assert len(client.request("tools/list", {})["tools"]) == 13
    finally:
        client.close()


def test_real_stdio_agent_workflow_without_urls():
    bootstrap = """
import sys
sys.path.insert(0, sys.argv[1])
from test_agent import FakeClient
from kaggle_extend_api import mcp_server as agent_mcp
from kaggle_extend_api import KaggleAgent
agent_mcp.runtime.agents["default"] = KaggleAgent(FakeClient())
agent_mcp.serve()
"""
    client = StdioClient([sys.executable, "-c", bootstrap, str(Path(__file__).parent)])
    def call(name, **args):
        result = client.request("tools/call", {"name": name, "arguments": args})
        assert not result.get("isError"), result
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        return json.loads(result["content"][0]["text"])
    try:
        client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "agent-workflow", "version": "1"}})
        client.notify("notifications/initialized")
        assert call("kaggle_notebooks")["items"][0]["ref"] == "owner/demo"
        opened = call("kaggle_open", slug="owner/demo", wait=1)
        assert opened["status"] == "done"
        assert call("kaggle_run", code="print('hello')", wait=1)["text"] == "hello\n"
        assert len(call("kaggle_files", limit=2)["items"]) == 2
        assert call("kaggle_notebook", action="read", path="n.ipynb", index=0)["text"] == "print('hello')"
        assert call("kaggle_stop")["state"] == "stopped"
    finally:
        client.close()


def test_persisted_id_reconnects_without_web_discovery_or_urls(tmp_path):
    from kaggle_extend_api import session_cache
    assert session_cache.remember("owner/demo", 456, account="owner")
    assert session_cache.lookup("owner/demo", account="owner") == 456
    assert json.loads(session_cache.cache_path().read_text()) == {"owner:owner/demo": 456}
    client = fake_client()
    client._refresh_auth = Mock()
    client._operations = SimpleNamespace(get_operation=Mock(return_value=SimpleNamespace(to_dict=lambda: {"done": False})))
    expected = KernelSession(456, "operation", "owner/demo")
    client.connect_session = Mock(return_value=expected)
    client.active_sessions = Mock(side_effect=AssertionError("must use cached id"))
    assert client.find_session("owner/demo") is expected
    client.connect_session.assert_called_once_with(456, slug="owner/demo", timeout=600)


def test_failed_discovery_can_retry_after_auth_is_fixed_without_restart():
    client = FakeClient()
    client.find_session.side_effect = AuthenticationError("unavailable")
    agent = KaggleAgent(client)
    assert agent.open("demo", wait=1)["status"] == "error"
    client.find_session.side_effect = None
    assert agent.open("demo", wait=1)["status"] == "done"
    assert client.created == 1


def test_ambiguous_failed_create_is_not_retried():
    client = FakeClient()
    client.create_session = Mock(side_effect=SessionError("timeout after submission"))
    agent = KaggleAgent(client)
    assert agent.open("demo", wait=1)["status"] == "error"
    with pytest.raises(AgentError, match="compute may still exist"):
        agent.open("demo", wait=1)
    assert client.create_session.call_count == 1


def test_known_server_conflict_does_not_poison_discovery_retries():
    import requests
    client = FakeClient()
    rejected = requests.Response()
    rejected.status_code = 409
    cause = requests.HTTPError(response=rejected)
    error = SessionError("Create failed")
    error.__cause__ = cause
    client.create_session = Mock(side_effect=error)
    agent = KaggleAgent(client)
    assert agent.open("demo", mode="create", wait=1)["error"]["code"] == "notebook_busy"
    remote = client.wait_session(KernelSession(456, "operation", "owner/demo"))
    client.find_session.return_value = remote
    assert agent.open("demo", wait=1)["status"] == "done"
    assert client.create_session.call_count == 1


def test_files_upload_falls_back_to_chunked_transfer_on_size_rejection(monkeypatch):
    from kaggle_extend_api.tools import JupyterHTTPError

    agent, client = opened()
    client.tools.put_file.side_effect = JupyterHTTPError("PUT", "/api/contents/model.bin", 413, "too large")
    copy = Mock()
    monkeypatch.setattr("kaggle_extend_api.agent.transfer", copy)
    assert agent.files("upload", "/kaggle/working/model.bin", local="model.bin") == {
        "action": "upload", "path": "/kaggle/working/model.bin",
    }
    assert copy.call_args.args == (client.tools, "upload", "model.bin", "model.bin")

    copy.reset_mock()
    client.tools.put_file.side_effect = JupyterHTTPError("PUT", "/api/contents/model.bin", 500, "server error")
    with pytest.raises(JupyterHTTPError):
        agent.files("upload", "model.bin", local="model.bin")
    copy.assert_not_called()
