import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api import KaggleSessionClient, cli
from kaggle_extend_api.errors import AuthenticationError, SessionError
from kaggle_extend_api.persistence import load_web_cookies, normalize_persistence


@pytest.mark.parametrize("given,expected", [
    ("none", "none"), ("files", "files"), ("vars", "variables"),
    ("Variables and Files", "variables_and_files"),
    ("filesAndVars", "variables_and_files"),
    ("PERSISTENCE_MODE_FILES_AND_VARS", "variables_and_files"),
])
def test_modes(given, expected):
    assert normalize_persistence(given) == expected


@pytest.mark.parametrize("value", [None, True, 4, "unspecified", "unknown"])
def test_unknown_modes(value):
    with pytest.raises(ValueError, match="persistence must"):
        normalize_persistence(value)


def fake_client():
    client = KaggleSessionClient.__new__(KaggleSessionClient)
    client._web_cookies_file = None
    client._web_session = requests.Session()
    client.auth = SimpleNamespace(username="owner")
    client.raw = Mock(return_value={"metadata": {"id": 123}})
    return client


def response(data, status=200):
    return SimpleNamespace(status_code=status, json=lambda: data, close=Mock())


def test_native_read_and_change_are_verified():
    client = fake_client()
    replies = [response({"id": 123, "persistence": "PERSISTENCE_MODE_FILES"}),
               response({}), response({"id": 123, "persistence": "PERSISTENCE_MODE_FILES_AND_VARS"})]
    client._web_session.post = Mock(side_effect=replies)
    result = client.set_persistence("owner/book", "variables_and_files")
    assert result == {"slug": "owner/book", "kernel_id": 123,
                      "persistence": "variables_and_files", "changed": True}
    args, kwargs = client._web_session.post.call_args_list[1]
    assert args[0] == "https://www.kaggle.com/api/i/kernels.KernelsService/UpdateKernelPersistence"
    assert kwargs["json"] == {"kernelId": 123, "persistence": "PERSISTENCE_MODE_FILES_AND_VARS"}
    assert kwargs["allow_redirects"] is False
    assert all(r.close.called for r in replies)


def test_matching_mode_does_not_write():
    client = fake_client()
    client._web_session.post = Mock(return_value=response({"id": 123, "persistence": "PERSISTENCE_MODE_FILES"}))
    assert client.set_persistence("owner/book", "files")["changed"] is False
    assert client._web_session.post.call_count == 1


@pytest.mark.parametrize("status", [401, 403])
def test_web_auth_error_never_starts_session(status):
    client = fake_client()
    client._kernels = SimpleNamespace(create_kernel_session=Mock())
    closed = response({}, status)
    client._web_session.post = Mock(side_effect=[
        response({"id": 123, "persistence": "PERSISTENCE_MODE_NONE"}), closed])
    with pytest.raises(AuthenticationError, match="API token/OAuth is insufficient"):
        client.create_session("owner/book", persistence="files", wait=False)
    assert not client._kernels.create_kernel_session.called
    assert closed.close.called


def test_unknown_mode_fails_before_network():
    client = fake_client()
    with pytest.raises(ValueError):
        client.create_session("owner/book", persistence="invalid", wait=False)
    assert not client.raw.called


def test_silently_ignored_update_is_error():
    client = fake_client()
    client._web_rpc = Mock(side_effect=[{"id": 123, "persistence": "PERSISTENCE_MODE_NONE"}, {},
                                       {"id": 123, "persistence": "PERSISTENCE_MODE_NONE"}])
    with pytest.raises(SessionError, match="did not apply"):
        client.set_persistence("owner/book", "files")


def test_create_applies_mode_before_official_request():
    client = fake_client()
    client._refresh_auth = Mock()
    order = []
    def set_mode(*args):
        order.append("persistence")
        return {"persistence": "files"}
    def create(req):
        order.append("create")
        # The official API ignores unknown fields; never put persistence here.
        assert "persistence" not in req.to_dict()
        return SimpleNamespace(to_dict=lambda: {"name": "operations/create-kernel-session/123",
                                                "metadata": {"kernelSessionId": 123}})
    client.set_persistence = set_mode
    client._kernels = SimpleNamespace(create_kernel_session=create)
    session = client.create_session("owner/book", persistence="files", wait=False)
    assert order == ["persistence", "create"]
    assert session.options["persistence"] == "files"


def test_json_cookies_filter_expired_and_other_domains(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text(json.dumps({"cookies": [
        {"domain": ".kaggle.com", "name": "XSRF-TOKEN", "value": "synthetic%20csrf"},
        {"domain": ".kaggle.com", "name": "expired", "value": "sample", "expires": time.time()-30},
        {"domain": "kaggle.com.evil.invalid", "name": "foreign", "value": "sample"},
    ]}))
    session = load_web_cookies(path)
    assert [c.name for c in session.cookies] == ["XSRF-TOKEN"]
    client = fake_client()
    client._web_session = session
    session.post = Mock(return_value=response({}))
    client._web_rpc("UpdateKernelPersistence", {})
    assert session.post.call_args.kwargs["headers"]["X-XSRF-TOKEN"] == "synthetic csrf"


def test_netscape_cookie_export(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n.kaggle.com\tTRUE\t/\tTRUE\t0\tXSRF-TOKEN\tsynthetic\n")
    assert load_web_cookies(path).cookies.get("XSRF-TOKEN") == "synthetic"


def test_bad_cookie_content_not_exposed(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text('{"secret": "do-not-display-this"}')
    with pytest.raises(AuthenticationError) as exc:
        load_web_cookies(path)
    assert "do-not-display-this" not in str(exc.value)


def test_cli_read_set_and_create_option(monkeypatch, capsys):
    client = SimpleNamespace(get_persistence=Mock(return_value={"persistence": "files"}),
                             set_persistence=Mock(return_value={"changed": True}))
    monkeypatch.setattr(cli, "KaggleSessionClient", lambda **kwargs: client)
    assert cli.main(["session", "persistence", "--slug", "owner/book"]) == 0
    assert json.loads(capsys.readouterr().out)["persistence"] == "files"
    assert cli.main(["session", "persistence", "--slug", "owner/book", "--mode", "variables"]) == 0
    client.set_persistence.assert_called_once_with("owner/book", "variables")
    args = cli.build_parser().parse_args(["session", "create", "owner/book", "--persistence", "files"])
    assert args.persistence == "files"


@pytest.mark.parametrize("data", [{"id": 999, "persistence": "PERSISTENCE_MODE_FILES"},
                                  {"id": 123, "persistence": "PERSISTENCE_MODE_UNSPECIFIED"}])
def test_invalid_native_response_is_not_reported_as_success(data):
    client = fake_client()
    client._web_rpc = Mock(return_value=data)
    with pytest.raises(SessionError):
        client.get_persistence("owner/book")


def test_mcp_persistence_tools_delegate(monkeypatch):
    from kaggle_extend_api import mcp_server, KaggleAgent
    client = SimpleNamespace(get_persistence=Mock(return_value={"persistence": "files"}),
                             set_persistence=Mock(return_value={"changed": False}))
    monkeypatch.setattr(mcp_server, "agent", KaggleAgent(client))
    assert json.loads(mcp_server.kaggle_settings(slug="owner/book")) == {"persistence": "files"}
    assert json.loads(mcp_server.kaggle_settings(slug="owner/book", persistence="files")) == {"changed": False}
    client.set_persistence.assert_called_once_with("owner/book", "files")
