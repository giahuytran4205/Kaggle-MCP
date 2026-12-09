from contextlib import redirect_stdout
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import importlib
import json
import threading

import pytest

from kaggle_extend_api._transfer_http import TransferFailure, download
from kaggle_extend_api.transfer import relay_urls, remote_file, transfer


@pytest.fixture
def http_relay():
    objects = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_PUT(self):
            objects["payload"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()

        def do_GET(self):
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
    assert "sample-secret" not in json.dumps([events, sent, received])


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
    tools = type("Tools", (), {"base_url": url})()
    result = transfer(tools, "download", "space dir/data.bin", tmp_path / "file", on_event=lambda _: None)
    assert result["transport"] == "jupyter"
    assert result["sha256"] == sha256(objects["payload"]).hexdigest()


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
    from unittest.mock import Mock
    from kaggle_extend_api.tools import JupyterHTTPError, JupyterTools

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
