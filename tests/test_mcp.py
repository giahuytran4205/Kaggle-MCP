"""Exercise MCP stdio with the legacy wire protocol used by desktop clients."""

import json
import queue
import subprocess
import sys
import threading

import pytest


class StdioClient:
    def __init__(self, command):
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
        self.responses = queue.Queue()
        self.next_id = 0
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        for line in self.process.stdout:
            self.responses.put(json.loads(line))

    def notify(self, method):
        self.process.stdin.write(json.dumps({'jsonrpc': '2.0', 'method': method}) + '\n')
        self.process.stdin.flush()

    def request(self, method, params):
        self.next_id += 1
        self.process.stdin.write(json.dumps({'jsonrpc': '2.0', 'id': self.next_id, 'method': method, 'params': params}) + '\n')
        self.process.stdin.flush()
        while True:
            result = self.responses.get(timeout=20)
            if result.get('id') == self.next_id:
                assert 'error' not in result, result
                return result['result']

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.reader.join(timeout=5)
        self.process.stdout.close()


@pytest.fixture
def stdio_client():
    client = StdioClient([sys.executable, '-m', 'kaggle_extend_api.cli', 'mcp'])
    try:
        initialized = client.request('initialize', {
            'protocolVersion': '2024-11-05', 'capabilities': {},
            'clientInfo': {'name': 'regression-tests', 'version': '1.0'},
        })
        assert initialized['serverInfo']['name'] == 'kaggle-extend-api'
        client.notify('notifications/initialized')
        yield client
    finally:
        client.close()


def test_stdio_discovery_and_validation(stdio_client):
    tools = stdio_client.request('tools/list', {})['tools']
    assert len(tools) == 26
    names = {t['name'] for t in tools}
    assert {'kaggle_exec', 'kaggle_session_create', 'kaggle_notebook_save', 'kaggle_raw',
            'kaggle_persistence_get', 'kaggle_persistence_set'} <= names
    create = next(t for t in tools if t['name'] == 'kaggle_session_create')
    assert 'wait' in create['inputSchema']['properties']
    assert 'persistence' in create['inputSchema']['properties']
    invalid = stdio_client.request('tools/call', {'name': 'kaggle_exec', 'arguments': {'url': 'invalid'}})
    assert invalid['isError']
    error = stdio_client.request('tools/call', {'name': 'kaggle_kernels_list', 'arguments': {'url': 'invalid'}})
    assert error['isError']
    assert '/proxy' in error['content'][0]['text']


def test_stdio_error_does_not_break_followup_calls(stdio_client):
    result = stdio_client.request('tools/call', {'name': 'kaggle_raw', 'arguments': {'service_method': 'invalid'}})
    assert result['isError']
    assert len(stdio_client.request('tools/list', {})['tools']) == 26


def test_mcp_logs_zero_does_not_open_stream(monkeypatch):
    from kaggle_extend_api import mcp_server as server
    monkeypatch.setattr(server, '_client', lambda: pytest.fail('must not authenticate for limit=0'))
    assert server.kaggle_logs('alice/demo', limit=0) == []


def test_mcp_logs_closes_stream_at_limit(monkeypatch):
    from types import SimpleNamespace
    from kaggle_extend_api import mcp_server as server
    closed = []
    def events():
        try:
            yield {'data': 'first'}
            yield {'data': 'second'}
        finally:
            closed.append(True)
    monkeypatch.setattr(server, '_client', lambda: SimpleNamespace(logs_stream=lambda slug, **kw: events()))
    assert server.kaggle_logs('alice/demo', limit=1) == [{'data': 'first'}]
    assert closed == [True]
