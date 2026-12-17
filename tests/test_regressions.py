"""Regression coverage for authentication, SDK requests and Jupyter tools."""

import base64
from contextlib import nullcontext
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api.auth import resolve_auth
from kaggle_extend_api.client import KaggleSessionClient
from kaggle_extend_api.errors import ToolError, SessionError
from kaggle_extend_api.session import KernelSession
from kaggle_extend_api.tools import JupyterTools


def test_token_auth_can_normalize_bare_slug():
    payload = base64.urlsafe_b64encode(json.dumps({'preferred_username': 'alice'}).encode()).decode().rstrip('=')
    client = KaggleSessionClient(api_token=f'header.{payload}.signature')
    assert client._normalize_slug('demo') == 'alice/demo'
    assert 'signature' not in repr(client.auth)


def test_classic_auth_reads_username(monkeypatch, tmp_path):
    path = tmp_path / 'kaggle.json'
    path.write_text(json.dumps({'username': 'alice', 'key': 'secret'}))
    monkeypatch.delenv('KAGGLE_API_TOKEN', raising=False)
    monkeypatch.setattr('kaggle_extend_api.auth.DEFAULT_CREDENTIALS_FILE', str(tmp_path / 'missing'))
    monkeypatch.setattr('kaggle_extend_api.auth.DEFAULT_KAGGLE_JSON', str(path))
    auth, kwargs = resolve_auth()
    assert auth.username == 'alice'
    assert kwargs['username'] == 'alice'
    assert kwargs['password'] == 'secret'


def test_explicit_basic_auth_precedes_saved_oauth(monkeypatch):
    monkeypatch.delenv('KAGGLE_API_TOKEN', raising=False)
    auth, kwargs = resolve_auth(username='alice', password='secret')
    assert auth.mode == 'basic'
    assert kwargs['username'] == 'alice'


def test_oauth_refresh_updates_existing_sdk_session():
    client = KaggleSessionClient(api_token='old')
    client._sdk.http_client()._init_session()
    client.auth.credentials = SimpleNamespace(get_access_token=lambda: 'new')
    client.auth.mode = 'oauth'
    client._kernels = SimpleNamespace(get_kernel_session_status=lambda req: SimpleNamespace(status='complete', failure_message=''))
    client.session_status('alice', 'demo')
    prepared = requests.Request('GET', 'https://example.com').prepare()
    client._sdk.http_client()._session.auth(prepared)
    assert prepared.headers['Authorization'] == 'Bearer new'


def test_contents_path_encodes_special_characters():
    assert JupyterTools._contents_path('/kaggle/working/a #?%/c.csv', content='1') == '/api/contents/a%20%23%3F%25/c.csv?content=1'
    assert JupyterTools._contents_path('api/contents.csv') == '/api/contents/api/contents.csv'


def test_restore_creates_nested_directories(tmp_path, monkeypatch):
    (tmp_path / 'a' / 'b').mkdir(parents=True)
    (tmp_path / 'a' / 'b' / 'test.txt').write_text('hello')
    tools = JupyterTools('https://example.com/proxy')
    calls = []
    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return nullcontext(SimpleNamespace(status_code=201))

    monkeypatch.setattr(tools, '_req', request)
    assert tools.restore(str(tmp_path)) == ['a/b/test.txt']
    assert [(m, p) for m, p, k in calls] == [('PUT', '/api/contents/a'), ('PUT', '/api/contents/a/b'), ('PUT', '/api/contents/a/b/test.txt')]
    assert calls[0][2]['json'] == {'type': 'directory'}


def test_restore_missing_directory_fails(tmp_path):
    with pytest.raises(ToolError, match='directory'):
        JupyterTools('https://example.com/proxy').restore(str(tmp_path / 'missing'))


class FakeWebSocket:
    def __init__(self, events):
        self.events = iter(events)
        self.msg_id = None
        self.closed = False

    def send(self, data):
        self.msg_id = json.loads(data)['header']['msg_id']

    def settimeout(self, timeout):
        pass

    def recv(self):
        event = next(self.events, None)
        if event is None:
            return ''
        channel, kind, content, parent = event
        return json.dumps({'channel': channel, 'header': {'msg_type': kind}, 'parent_header': {'msg_id': self.msg_id} if parent == 'self' else {}, 'content': content})

    def close(self):
        self.closed = True


def execute_fake(monkeypatch, events):
    ws = FakeWebSocket(events)
    monkeypatch.setattr('kaggle_extend_api.tools.websocket.create_connection', lambda *a, **k: ws)
    result = JupyterTools('https://example.com/proxy').execute('1+1', kernel_id='kernel', timeout=1)
    assert ws.closed
    return result


def test_execute_ignores_unrelated_idle_and_waits_for_output(monkeypatch):
    result = execute_fake(monkeypatch, [
        ('iopub', 'status', {'execution_state': 'idle'}, None),
        ('shell', 'execute_reply', {'status': 'ok', 'execution_count': 1}, 'self'),
        ('iopub', 'stream', {'name': 'stdout', 'text': 'hello'}, 'self'),
        ('iopub', 'status', {'execution_state': 'idle'}, 'self'),
    ])
    assert result['status'] == 'ok'
    assert result['stdout'] == 'hello'


def test_execute_incomplete_iopub_is_error(monkeypatch):
    result = execute_fake(monkeypatch, [('shell', 'execute_reply', {'status': 'ok'}, 'self')])
    assert result['status'] == 'error'


def test_execute_idle_before_reply(monkeypatch):
    result = execute_fake(monkeypatch, [
        ('iopub', 'status', {'execution_state': 'idle'}, 'self'),
        ('shell', 'execute_reply', {'status': 'ok'}, 'self'),
    ])
    assert result['status'] == 'ok'


def test_execute_aborted_reply_is_error(monkeypatch):
    result = execute_fake(monkeypatch, [
        ('shell', 'execute_reply', {'status': 'aborted'}, 'self'),
        ('iopub', 'status', {'execution_state': 'idle'}, 'self'),
    ])
    assert result['status'] == 'error'


def test_wait_populates_session_id(monkeypatch):
    client = KaggleSessionClient(api_token='test')
    client._operations = SimpleNamespace(get_operation=lambda r: SimpleNamespace(to_dict=lambda: {
        'done': True, 'metadata': {'kernelSessionId': 123}, 'response': {'jupyterUrl': 'https://example.com/proxy'}}))
    session = KernelSession(0, 'operations/test', '')
    assert client.wait_session(session).session_id == 123


def test_wait_completed_operation_without_metadata_keeps_id():
    client = KaggleSessionClient(api_token='test')
    client._operations = SimpleNamespace(get_operation=lambda r: SimpleNamespace(to_dict=lambda: {
        'done': True, 'response': {'jupyterUrl': 'https://example.com/proxy'}}))
    session = KernelSession(0, 'operations/create-kernel-session/123', '')
    assert client.wait_session(session).session_id == 123


def test_raw_nested_request_fields():
    client = KaggleSessionClient(api_token='test')
    received = []
    original = client._sdk.datasets.dataset_api_client.create_dataset
    client._sdk.datasets.dataset_api_client.create_dataset = lambda request: received.append(request.to_dict()) or SimpleNamespace(to_dict=lambda: {})
    try:
        client.raw('datasets.dataset_api_client', 'create_dataset', {'files': [{'token': 'fake-upload-token', 'description': 'test'}]})
    finally:
        client._sdk.datasets.dataset_api_client.create_dataset = original
    assert received[0]['files'][0]['token'] == 'fake-upload-token'


@pytest.mark.parametrize('args', [[], 'abc', 42])
def test_raw_rejects_non_object_args(args):
    client = KaggleSessionClient(api_token='test')
    client._sdk.kernels.kernels_api_client.list_kernels = lambda request: pytest.fail('invalid args must not reach the API')
    with pytest.raises(SessionError, match='object'):
        client.raw('kernels.kernels_api_client', 'list_kernels', args)


def test_http_network_failure_has_tool_error(monkeypatch):
    tools = JupyterTools('https://example.com/proxy')
    monkeypatch.setattr(tools._http, 'request', Mock(side_effect=requests.ConnectionError('offline')))
    with pytest.raises(ToolError, match='offline'):
        tools.list_kernels()


@pytest.mark.parametrize('target,expected_path', [
    (123, '/v1/kernels.KernelsApiService/GetKernelSessionLogsStream'),
    ('alice/demo', '/v1/kernels/logs/stream/alice/demo'),
])
def test_logs_sse_uses_target_endpoint_and_closes(monkeypatch, target, expected_path):
    client = KaggleSessionClient(api_token='test')
    http = client._sdk.http_client()
    http._init_session()
    closed = Mock()
    response = SimpleNamespace(status_code=200, headers={'Content-Type': 'text/event-stream'}, encoding=None,
                               close=closed, iter_content=lambda **kw: iter([
                                   'event: message\n', 'data: {"data":"hello"}\n', '\n', 'data: END_OF_LOG\n', '\n',
                                   'data: {"data":"ignored"}\n', '\n']))
    get = Mock(return_value=response)
    monkeypatch.setattr(http._session, 'get', get)
    monkeypatch.setattr(http._session, 'send', get)
    assert list(client.logs_stream(target)) == [{'data': 'hello'}]
    request = get.call_args.args[0]
    if isinstance(target, int):
        assert request.url.endswith(expected_path)
        assert json.loads(request.body)['kernelSessionId'] == target
    else:
        assert request.endswith(expected_path)
    assert response.encoding == 'utf-8'
    closed.assert_called_once()


def test_logs_empty_persisted_body_is_valid(monkeypatch):
    client = KaggleSessionClient(api_token='test')
    http = client._sdk.http_client()
    http._init_session()
    response = SimpleNamespace(status_code=200, headers={'Content-Type': 'application/json'}, text='', close=Mock())
    monkeypatch.setattr(http._session, 'get', lambda *a, **kw: response)
    monkeypatch.setattr(http._session, 'send', lambda *a, **kw: response)
    assert list(client.logs_stream(session_id=123)) == []
    response.close.assert_called_once()


def test_raw_streamed_download_is_closed(tmp_path):
    client = KaggleSessionClient(api_token='test')
    response = SimpleNamespace(iter_content=lambda **kw: iter([b'abc', b'def']), close=Mock())
    client._sdk.kernels.kernels_api_client.download_kernel_output_zip = lambda request: response
    target = str(tmp_path / 'output.zip')
    assert client.raw('kernels.kernels_api_client', 'download_kernel_output_zip', {}, download_to=target) == {'downloaded': target}
    assert (tmp_path / 'output.zip').read_bytes() == b'abcdef'
    response.close.assert_called_once()
