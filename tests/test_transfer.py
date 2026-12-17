import base64
from contextlib import nullcontext, redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import importlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kaggle_extend_api import _transfer_http
from kaggle_extend_api._transfer_http import TransferFailure, download
from kaggle_extend_api.tools import JupyterHTTPError, JupyterTools
from kaggle_extend_api.transfer import relay_urls, remote_file, transfer


@pytest.fixture
def http_relay():
    objects = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_PUT(self):
            assert self.headers.get("Transfer-Encoding") is None
            objects["payload"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
            objects["request_path"] = self.path
            data = objects.get("payload", b"")
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", objects
        finally:
            server.shutdown()
            thread.join()


def test_relay_round_trip_does_not_emit_urls_or_kernel_output(http_relay, tmp_path, monkeypatch):
    module = importlib.import_module("kaggle_extend_api.transfer")
    root = tmp_path / "working"
    root.mkdir()
    monkeypatch.setattr(module, "_REMOTE", module._REMOTE.replace('Path("/kaggle/working")', f"Path({str(root)!r})"))
    url, _ = http_relay
    put_url = url + "/put?signature=sample-secret"
    get_url = url + "/get?signature=sample-secret"

    class Kernel:
        def execute(self, code, *, store_history, on_event, timeout):
            assert not store_history
            on_event({"type": "submitted", "kernel_id": "test", "message_id": "test"})
            on_event({"type": "stream", "text": code})
            with redirect_stdout(io.StringIO()) as stdout:
                exec(code, {})
            return {"status": "ok", "stdout": stdout.getvalue()}

    source = tmp_path / "source.bin"
    data = bytes(range(256)) * (8192 + 1)
    source.write_bytes(data)
    events = []
    sent = transfer(Kernel(), "upload", "nested/data.bin", source, relay=(put_url, get_url), on_event=events.append)
    assert (root / "nested/data.bin").read_bytes() == data
    received = transfer(Kernel(), "download", "nested/data.bin", tmp_path / "received.bin",
                        relay=(put_url, get_url), on_event=events.append)
    assert (tmp_path / "received.bin").read_bytes() == data
    assert sent["sha256"] == received["sha256"] == sha256(data).hexdigest()
    for result in (sent, received):
        assert result["throughput_mib_s"] > 0
        assert result["put_seconds"] >= 0 and result["get_seconds"] >= 0
    assert "sample-secret" not in json.dumps([events, sent, received])


def test_relay_upload_preserves_empty_files(http_relay, tmp_path):
    url, objects = http_relay
    source = tmp_path / "empty.bin"
    source.touch()
    result = _transfer_http.upload(url, source, 5)
    assert objects["payload"] == b""
    assert result == {"bytes": 0, "sha256": sha256(b"").hexdigest()}


def test_relay_upload_fails_if_source_shrinks_between_chunks(tmp_path, monkeypatch):
    source = tmp_path / "file"
    source.write_bytes(b"x" * (_transfer_http._CHUNK_SIZE + 1))

    def put(_url, *, data, headers, **_kwargs):
        assert headers["Content-Length"] == str(len(data))
        body = iter(data)
        assert len(next(body)) == _transfer_http._CHUNK_SIZE
        source.write_bytes(b"")
        next(body)

    monkeypatch.setattr(_transfer_http.requests, "put", put)
    with pytest.raises(TransferFailure, match="Source file changed"):
        _transfer_http.upload("https://storage.example/test", source, 5)


def test_verified_download_keeps_existing_destination_on_corruption(http_relay, tmp_path):
    url, objects = http_relay
    objects["payload"] = b"bad"
    destination = tmp_path / "file"
    destination.write_bytes(b"previous")
    with pytest.raises(TransferFailure, match="SHA-256"):
        download(url, destination, 5, {"bytes": 3, "sha256": sha256(b"new").hexdigest()})
    assert destination.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [destination]


def test_direct_download_streams_via_jupyter(http_relay, tmp_path):
    url, objects = http_relay
    objects["payload"] = b"payload"
    tools = JupyterTools(url + "/proxy")
    result = transfer(tools, "download", "space dir/data.bin", tmp_path / "file", on_event=lambda _: None)
    assert result["transport"] == "jupyter"
    assert result["sha256"] == sha256(objects["payload"]).hexdigest()
    assert objects["request_path"] == "/proxy/files/space%20dir/data.bin?download=1"
    assert tools.get_file("space dir/data.bin", str(tmp_path / "fallback-name")) == str(tmp_path / "fallback-name")
    assert (tmp_path / "fallback-name").read_bytes() == objects["payload"]


def test_relay_validates_descriptor_and_remote_paths(tmp_path):
    for value in ("../input", "/kaggle/input/file", "/kaggle/working/../../file", r"nested\file"):
        with pytest.raises(ValueError):
            remote_file(value)
    assert remote_file("/kaggle/working/nested/file") == "nested/file"
    descriptor = tmp_path / "relay.json"
    descriptor.write_text(json.dumps({"put_url": "http://relay", "get_url": "https://relay"}))
    with pytest.raises(ValueError, match="HTTPS"):
        relay_urls(descriptor)


def test_kaggle_contents_delete_falls_back_only_for_known_proxy_error(monkeypatch):
    tools = JupyterTools("https://proxy.example/k/1/test/proxy")
    request = Mock(side_effect=JupyterHTTPError("DELETE", "/api/contents/test.txt", 400, "not found"))
    execute = Mock(return_value={"status": "ok"})
    monkeypatch.setattr(tools, "_req", request)
    monkeypatch.setattr(tools, "execute", execute)
    tools.delete_file("nested/test.txt")
    assert "nested/test.txt" in execute.call_args.args[0]
    assert execute.call_args.kwargs["store_history"] is False

    execute.reset_mock()
    request.side_effect = JupyterHTTPError("DELETE", "/api/contents/test.txt", 403, "forbidden")
    with pytest.raises(JupyterHTTPError):
        tools.delete_file("test.txt")
    execute.assert_not_called()


def test_contents_upload_streams_one_sized_json_request(http_relay, tmp_path):
    url, objects = http_relay
    tools = JupyterTools(url + "/proxy")
    source = tmp_path / "source.bin"
    payload = bytes(range(255)) * 4000 + b"x"
    source.write_bytes(payload)
    assert tools.put_file(str(source), "destination.bin") == "destination.bin"
    model = json.loads(objects["payload"])
    assert model["format"] == "base64"
    assert base64.b64decode(model["content"], validate=True) == payload


@pytest.mark.parametrize("path", ["source.bin", "source.ipynb"])
def test_file_download_preserves_contents_fallback_and_notebooks(tmp_path, monkeypatch, path):
    tools = JupyterTools("https://proxy.example/k/1/test/proxy")
    direct = Mock(side_effect=_transfer_http.DownloadHTTPError(404))
    monkeypatch.setattr(tools, "download_file", direct)
    notebook = {"cells": []}
    model = {"type": "notebook", "content": notebook} if path.endswith(".ipynb") else {
        "type": "file", "format": "base64", "content": "ZmlsZQ==",
    }
    monkeypatch.setattr(tools, "_req", Mock(return_value=SimpleNamespace(json=lambda: model)))
    destination = tmp_path / path
    tools.get_file(path, str(destination))
    if path.endswith(".ipynb"):
        direct.assert_not_called()
        assert destination.read_text() == json.dumps(notebook, indent=1)
    else:
        direct.assert_called_once()
        assert destination.read_bytes() == b"file"


def test_jupyter_upload_retries_smaller_chunks_only_for_size_rejection(tmp_path, monkeypatch):
    module = importlib.import_module("kaggle_extend_api.transfer")
    monkeypatch.setattr(module, "_JUPYTER_CHUNK_BYTES", 8)
    monkeypatch.setattr(module, "_JUPYTER_FALLBACK_BYTES", 3)
    source = tmp_path / "file"
    data = b"abcdefghij"
    source.write_bytes(data)
    events = []
    put = Mock(side_effect=[
        JupyterHTTPError("PUT", "", 413, "too large"),
        *(nullcontext(SimpleNamespace(status_code=201)) for _ in range(4)),
    ])
    tools = SimpleNamespace(_req=put, _contents_path=lambda path: path, timeout=10, delete_file=Mock())
    commit = Mock(side_effect=lambda *args, **_kw: args[5])
    monkeypatch.setattr(module, "_run_remote", commit)
    expected = {"bytes": len(data), "sha256": sha256(data).hexdigest()}
    assert module._upload_jupyter(tools, source, "file", 10, events.append) == expected
    rejected, *accepted = put.call_args_list
    assert rejected.args[1] != accepted[0].args[1]
    assert [call.kwargs["json"]["chunk"] for call in accepted] == [1, 2, 3, -1]
    assert b"".join(base64.b64decode(call.kwargs["json"]["content"]) for call in accepted) == data
    assert events[0] == {"type": "jupyter_chunk_retry", "chunk_bytes": 3}
    assert commit.call_count == 1
    tools.delete_file.assert_not_called()
