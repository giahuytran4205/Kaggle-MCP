"""Additional checks of previously failing auth and log-stream paths."""

import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api.auth import resolve_auth
from kaggle_extend_api.client import KaggleSessionClient
from kaggle_extend_api.errors import SessionError
from test_mcp import StdioClient


@contextmanager
def sse_server(payload, keep_open=False, status=200):
    release = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(payload.encode('utf-8'))
            self.wfile.flush()
            if keep_open:
                release.wait(timeout=5)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_live_http_sse_small_event_arrives_before_server_closes():
    with sse_server('data: {"data":"tiáº¿ng Viá»‡t"}\n\n', keep_open=True) as endpoint:
        client = KaggleSessionClient(api_token='fake-test-token')
        client._sdk.http_client()._endpoint = endpoint
        stream = client.logs_stream('alice/demo', timeout=0.3)
        try:
            assert next(stream) == {'data': 'tiáº¿ng Viá»‡t'}
        finally:
            stream.close()


@pytest.mark.parametrize('newline', ['\n', '\r\n', '\r'])
def test_live_http_sse_multiline_event_is_one_log(newline):
    payload = ': keepalive\nevent: log\ndata: {"data":\ndata: "hello"}\n\ndata: END_OF_LOG\n\n'
    payload = payload.replace('\n', newline)
    with sse_server(payload) as endpoint:
        client = KaggleSessionClient(api_token='fake-test-token')
        client._sdk.http_client()._endpoint = endpoint
        assert list(client.logs_stream('alice/demo', timeout=1)) == [{'data': 'hello'}]


@pytest.mark.parametrize('status', [200, 400])
def test_mcp_stdio_reads_live_http_log_or_preserves_error(status):
    with sse_server('data: {"data":"tiáº¿ng Viá»‡t"}\n\n', keep_open=status == 200, status=status) as endpoint:
        bootstrap = f'''
from kaggle_extend_api import KaggleSessionClient
from kaggle_extend_api import mcp_server as server
def client():
    c = KaggleSessionClient(api_token="fake-test-token")
    c._sdk.http_client()._endpoint = {endpoint!r}
    return c
server._client = client
server.serve()
'''
        mcp_client = StdioClient([sys.executable, '-c', bootstrap])
        try:
            mcp_client.request('initialize', {
                'protocolVersion': '2024-11-05', 'capabilities': {},
                'clientInfo': {'name': 'sse-regression', 'version': '1'},
            })
            mcp_client.notify('notifications/initialized')
            result = mcp_client.request('tools/call', {
                'name': 'kaggle_logs',
                'arguments': {'slug': 'alice/demo', 'limit': 1, 'timeout': 0.3},
            })
            if status == 200:
                assert not result.get('isError', False)
                assert 'tiáº¿ng Viá»‡t' in ''.join(c['text'] for c in result['content'])
            else:
                assert result['isError']
                assert '400' in result['content'][0]['text']
            assert len(mcp_client.request('tools/list', {})['tools']) == 26
        finally:
            mcp_client.close()


@pytest.mark.parametrize('data', [[], 'credentials', 123, None])
def test_malformed_oauth_shape_falls_back_to_basic(monkeypatch, tmp_path, data):
    oauth = tmp_path / 'credentials.json'
    oauth.write_text(json.dumps(data))
    basic = tmp_path / 'kaggle.json'
    basic.write_text(json.dumps({'username': 'alice', 'key': 'fake-test-key'}))
    monkeypatch.delenv('KAGGLE_API_TOKEN', raising=False)
    monkeypatch.setattr('kaggle_extend_api.auth.DEFAULT_CREDENTIALS_FILE', str(oauth))
    monkeypatch.setattr('kaggle_extend_api.auth.DEFAULT_KAGGLE_JSON', str(basic))
    auth, kwargs = resolve_auth()
    assert auth.mode == 'basic'
    assert kwargs['username'] == 'alice'


def test_logs_error_body_timeout_is_wrapped_and_closed(monkeypatch):
    client = KaggleSessionClient(api_token='fake-test-token')
    http = client._sdk.http_client()
    http._init_session()
    class Response:
        status_code = 400
        close = Mock()

        @property
        def text(self):
            raise requests.ConnectionError('log error body timed out')
    response = Response()
    monkeypatch.setattr(http._session, 'send', lambda *a, **k: response)
    with pytest.raises(SessionError, match='400'):
        list(client.logs_stream(session_id=123, timeout=0.1))
    response.close.assert_called_once()
