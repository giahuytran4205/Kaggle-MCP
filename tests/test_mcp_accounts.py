import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api import accounts, auth, mcp_server
from kaggle_extend_api.runtime import AccountRuntime
from kaggle_extend_api.errors import AuthenticationError, LoginRequired
from test_mcp import StdioClient
from test_oauth import callback


def initialize(client):
    client.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "multi-account-tests", "version": "1"}})
    client.notify("notifications/initialized")


def call(client, tool_name, **args):
    result = client.request("tools/call", {"name": tool_name, "arguments": args})
    return result, json.loads(result["content"][0]["text"])


def test_stdio_account_login_callback_and_logout_without_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("KAGGLE_EXT_AUTO_LOGIN", "1")
    bootstrap = '''
import sys
from datetime import datetime, timedelta, timezone
sys.path.insert(0, sys.argv[1])
from test_agent import FakeClient
from kaggle_extend_api import auth, oauth, mcp_server
from kaggle_extend_api.agent import KaggleAgent
auth.DEFAULT_CREDENTIALS_FILE = sys.argv[2]
auth.DEFAULT_KAGGLE_JSON = sys.argv[2]+'.missing'
import kaggle_extend_api.runtime as runtime_module
class LocalLogin(oauth.OAuthLogin):
    def start(self, **kwargs):
        return super().start(launch_browser=False)
    def exchange(self, code, verifier, redirect):
        oauth._save_credentials({'username':'alice','access_token':'SYNTHETIC_ACCESS','refresh_token':'SYNTHETIC_REFRESH',
            'access_token_expiration':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
            'scopes':oauth.SCOPES}, self.account)
        return 'alice'
runtime_module.OAuthLogin = LocalLogin
import kaggle_extend_api.agent as agent_module
def make_client(account=None):
    auth.resolve_auth(account=account)
    return FakeClient()
agent_module.KaggleSessionClient = make_client
mcp_server.serve()
'''
    client = StdioClient([sys.executable, "-c", bootstrap, str(Path(__file__).parent), str(tmp_path / "default.json")])
    try:
        initialize(client)
        _, first = call(client, "kaggle_notebooks", account="research")
        assert first["code"] == "authentication_pending" and first["account"] == "research"
        _, duplicate = call(client, "kaggle_notebooks", account="research")
        assert duplicate["login"]["authorization_url"] == first["login"]["authorization_url"]
        assert requests.get(callback(first["login"], code="synthetic"), timeout=3).status_code == 200
        _, status = call(client, "kaggle_accounts", action="status", account="research")
        assert status["status"] == "authenticated" and status["username"] == "alice"
        result, listed = call(client, "kaggle_notebooks", account="research")
        assert not result.get("isError") and listed["items"]
        _, out = call(client, "kaggle_accounts", action="logout", account="research")
        assert out["status"] == "logged_out"
        _, status = call(client, "kaggle_accounts", action="status", account="research")
        assert status["status"] == "logged_out"
        assert not accounts.credential_path("research").exists()
        tools = client.request("tools/list", {})["tools"]
        assert len(tools) == 10
        for tool in tools:
            fields = tool["inputSchema"].get("properties", {})
            assert "account" in fields
            assert "persistence" not in fields and "url" not in fields
        assert "kaggle_settings" not in {t["name"] for t in tools}
    finally:
        client.close()


def test_mcp_live_logs_are_readable_before_remote_execution_finishes():
    bootstrap = '''
import sys, threading
sys.path.insert(0, sys.argv[1])
from test_agent import FakeClient
from kaggle_extend_api import mcp_server
from kaggle_extend_api.agent import KaggleAgent
left, right = FakeClient(), FakeClient()
release = threading.Event()
def execute(code, *, timeout, on_event):
    on_event({'type':'submitted','kernel_id':'training-kernel','message_id':'training-request'})
    on_event({'type':'stream','stream':'stdout','text':'epoch=1\\n'})
    release.wait(5)
    on_event({'type':'stream','stream':'stdout','text':'epoch=2\\n'})
    return {'status':'ok','stdout':'epoch=1\\nepoch=2\\n'}
left.tools.execute.side_effect = execute
left.tools.interrupt_kernel = lambda kernel: release.set()
mcp_server.runtime.agents['left'] = KaggleAgent(left, account='left')
mcp_server.runtime.agents['right'] = KaggleAgent(right, account='right')
mcp_server.serve()
'''
    client = StdioClient([sys.executable, "-c", bootstrap, str(Path(__file__).parent)])
    try:
        initialize(client)
        _, opened = call(client, "kaggle_open", account="left", slug="demo", name="detector", wait=1)
        session = opened["session"]
        assert session.startswith("left/detector-")
        _, opened_right = call(client, "kaggle_open", account="right", slug="demo", name="other", wait=1)
        _, task = call(client, "kaggle_run", session=session, name="training", code="train()", wait=0)
        _, live = call(client, "kaggle_job", id=task["job"], action="trace", wait=1)
        assert live["status"] == "running" and live["text"] == "epoch=1\n"
        assert live["account"] == "left" and live["execution"]["kernel_id"] == "training-kernel"
        _, files = call(client, "kaggle_files", job=task["job"], action="read", path="progress.txt")
        assert files["text"] == "abcdef"
        mismatch, _ = call(client, "kaggle_files", session=opened_right["session"], job=task["job"])
        assert mismatch["isError"]
        _, interrupt = call(client, "kaggle_job", id=task["job"], action="interrupt")
        assert interrupt["interrupt_requested"]
        _, final = call(client, "kaggle_job", id=task["job"], offset=live["cursor"], wait=1)
        assert final["text"] == "epoch=2\n"
        _, status = call(client, "kaggle_status", job=task["job"])
        assert status["sessions"][0]["session"] == session
        assert len(status["jobs"]) == 1
    finally:
        client.close()


def test_refresh_outage_does_not_trigger_automatic_browser(monkeypatch):
    runtime = AccountRuntime()
    monkeypatch.setattr(mcp_server, "runtime", runtime)
    monkeypatch.setenv("KAGGLE_EXT_AUTO_LOGIN", "1")
    agent = runtime.agent("research")
    agent.notebooks = Mock(side_effect=AuthenticationError("temporary refresh outage"))
    runtime.login = Mock(side_effect=AssertionError("do not open browser"))
    error = mcp_server.kaggle_notebooks(account="research").model_dump(by_alias=True)
    assert error["isError"] and not runtime.login.called


def test_pending_consent_cancelled_by_logout(monkeypatch):
    runtime = AccountRuntime()
    fake = SimpleNamespace(status=lambda: {"status": "pending"}, cancel=Mock())
    runtime.logins["research"] = fake
    runtime.logout("research")
    fake.cancel.assert_called_once()
    assert "research" not in runtime.logins
    with pytest.raises(LoginRequired):
        runtime.agent("research")
