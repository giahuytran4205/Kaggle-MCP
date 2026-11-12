import json
import threading
from unittest.mock import Mock

import pytest

from kaggle_extend_api import KaggleAgent
from kaggle_extend_api.agent import AgentError
from test_agent import FakeClient, complete
from test_regressions import FakeWebSocket
from kaggle_extend_api.tools import JupyterTools


def test_live_job_output_trace_and_targeted_interrupt_before_completion():
    client = FakeClient()
    client.tools.interrupt_kernel = Mock()
    agent = KaggleAgent(client, account="research")
    opened = agent.open("demo", name="train-detector", wait=1)
    emitted, release = threading.Event(), threading.Event()
    def execute(code, *, timeout, on_event):
        on_event({"type": "submitted", "kernel_id": "kernel-training", "message_id": "request-training"})
        on_event({"type": "stream", "stream": "stdout", "text": "epoch=1 loss=0.5\n"})
        emitted.set()
        assert release.wait(5)
        on_event({"type": "stream", "stream": "stderr", "text": "warning=example\n"})
        return {"status": "ok", "stdout": "epoch=1 loss=0.5\n", "stderr": "warning=example\n"}
    client.tools.execute.side_effect = execute
    task = agent.run("train()", name="train-epoch", session=opened["session"], wait=0)
    try:
        assert emitted.wait(1)
        assert task["job"].startswith("research/train-detector-")
        assert "/train-epoch-" in task["job"]
        live = agent.job(task["job"], action="trace", wait=0)
        assert live["status"] == "running"
        assert live["text"] == "epoch=1 loss=0.5\n"
        assert live["execution"] == {"kernel_id": "kernel-training", "message_id": "request-training"}
        assert any(e["type"] == "stream" and e["stream"] == "stdout" for e in live["events"])
        assert live["created_at"] and live["started_at"] and not live["finished_at"]
        assert agent.files("read", "progress.txt", job=task["job"])["text"] == "abcdef"
        with pytest.raises(AgentError, match="running task"):
            agent.files("write", "x", text="unsafe", job=task["job"])
        assert agent.job(task["job"], action="interrupt")["interrupt_requested"]
        client.tools.interrupt_kernel.assert_called_once_with("kernel-training")
    finally:
        release.set()
    final = complete(agent, agent.job(task["job"], wait=1, offset=live["cursor"]))
    assert final["text"] == "warning=example\n"
    assert final["finished_at"]
    assert client.tools.execute.call_count == 1


def test_job_list_alias_and_selector_mismatch():
    client = FakeClient()
    agent = KaggleAgent(client, account="research")
    first = agent.open("a", name="first", wait=1)
    second = agent.open("b", name="second", wait=1)
    task = complete(agent, agent.run("first()", name="prepare", session="first", wait=1))
    assert agent.job("prepare", action="trace", wait=0)["session"] == first["session"]
    jobs = agent.job(action="list", session="first", limit=1)
    assert jobs["total"] == 2 and jobs["next_offset"] == 1
    with pytest.raises(ValueError, match="different sessions"):
        agent.files("list", session=second["session"], job=task["job"])
    complete(agent, agent.run("again()", name="prepare", session="first", wait=1))
    with pytest.raises(ValueError, match="ambiguous"):
        agent.job("prepare", wait=0)


def test_rolling_log_offsets_and_trace_are_bounded():
    client = FakeClient()
    agent = KaggleAgent(client)
    agent.open("demo", wait=1)
    def execute(code, *, timeout, on_event):
        on_event({"type": "stream", "stream": "stdout", "text": "x" * 1000100})
        for _ in range(300):
            on_event({"type": "kernel_status", "state": "busy"})
        return {"status": "ok", "stdout": "x" * 1000100}
    client.tools.execute.side_effect = execute
    task = agent.run("print_big()", wait=0)
    agent._jobs[task["job"]].done.wait(2)
    page = agent.job(task["job"], action="trace", wait=0, max_chars=10)
    assert page["dropped_chars"] == 100
    assert page["offset"] == 100 and page["cursor"] == 110 and page["text"] == "x" * 10
    assert len(page["events"]) <= 256
    assert page["total_chars"] == 1000100


def test_websocket_events_only_from_requested_execution(monkeypatch):
    ws = FakeWebSocket([
        ("iopub", "stream", {"name": "stdout", "text": "foreign"}, "other-request"),
        ("iopub", "stream", {"name": "stdout", "text": "first"}, "self"),
        ("iopub", "stream", {"name": "stderr", "text": "warning"}, "self"),
        ("iopub", "status", {"execution_state": "idle"}, "self"),
        ("shell", "execute_reply", {"status": "ok", "execution_count": 1}, "self"),
    ])
    tools = JupyterTools("https://example.invalid/k/test/proxy")
    tools._ensure_kernel = lambda: "kernel-selected"
    events = []
    monkeypatch.setattr("kaggle_extend_api.tools.websocket.create_connection", lambda *a, **kw: ws)
    result = tools.execute("print('first')", timeout=2, on_event=events.append)
    assert result["status"] == "ok"
    assert [e["text"] for e in events if e["type"] == "stream"] == ["first", "warning"]
    assert events[0]["kernel_id"] == "kernel-selected"
    assert "foreign" not in json.dumps(events)


def test_default_job_name_does_not_copy_argument_literals():
    agent = KaggleAgent(FakeClient())
    agent.open("demo", wait=1)
    task = complete(agent, agent.run("print('SYNTHETIC_CREDENTIAL_LITERAL')", wait=1))
    assert task["name"] == "run-print"
    assert "SYNTHETIC_CREDENTIAL_LITERAL" not in task["job"]


def test_removed_persistence_and_cookie_commands_cannot_be_invoked():
    from kaggle_extend_api import cli, KaggleSessionClient
    from kaggle_extend_api.discovery import DiscoveryMixin
    from inspect import signature
    assert "persistence" not in signature(KaggleSessionClient.create_session).parameters
    assert not hasattr(KaggleSessionClient, "set_persistence")
    for argv in (["auth", "web-auto"], ["auth", "web-login"], ["session", "persistence", "--slug", "owner/demo"]):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(argv)
    with pytest.raises(ValueError, match="removed"):
        DiscoveryMixin._post_web_rpc(None, "UpdateKernelPersistence", {})
