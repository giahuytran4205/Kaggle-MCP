"""Real loopback callbacks with synthetic OAuth tokens; no external login."""

import base64
import hashlib
import json
import socket
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
import requests

from kaggle_extend_api import auth, cli, mcp_server, oauth
from kaggle_extend_api.agent import KaggleAgent
from kaggle_extend_api.errors import AuthenticationError
from test_mcp import StdioClient


@pytest.fixture
def login_files(monkeypatch, tmp_path):
    saved = tmp_path / "outside-repo/credentials.json"
    monkeypatch.delenv("KAGGLE_API_TOKEN", raising=False)
    monkeypatch.setattr(auth, "DEFAULT_CREDENTIALS_FILE", str(saved))
    monkeypatch.setattr(auth, "DEFAULT_KAGGLE_JSON", str(tmp_path / "missing.json"))
    return saved


def callback(started, **values):
    query = parse_qs(urlsplit(started["authorization_url"]).query)
    # Avoid requests' slow IPv6 localhost fallback on Windows. The registered
    # redirect_uri used for token exchange remains the original localhost URL.
    local = query["redirect_uri"][0].replace("http://localhost:", "http://127.0.0.1:")
    return local + "/?" + urlencode({"state": query["state"][0], **values})


def response(data, code=200):
    result = requests.Response()
    result.status_code = code
    result._content = json.dumps(data).encode()
    result.headers["Content-Type"] = "application/json"
    result.close = Mock()
    return result


def fake_exchange(monkeypatch, *, token=None, identity=None):
    token_response = response(token if token is not None else {
        "access_token": "SYNTHETIC_ACCESS_ONLY", "refresh_token": "SYNTHETIC_REFRESH_ONLY", "expires_in": 3600})
    identity_response = response(identity if identity is not None else {"active": True, "username": "alice"})
    post = Mock(side_effect=[token_response, identity_response])
    monkeypatch.setattr(requests.Session, "post", post)
    return post, token_response, identity_response


def test_callback_exchange_saves_cli_compatible_credentials_and_pkce(login_files, monkeypatch, capsys):
    post, token_response, identity_response = fake_exchange(monkeypatch)
    flow = oauth.OAuthLogin()
    opened = Mock(return_value=True)
    started = flow.start(opener=opened, timeout=5)
    url = callback(started, code="SYNTHETIC_CODE_ONLY")
    reply = requests.get(url, timeout=5)
    assert reply.status_code == 200
    assert flow.wait() == {"status": "authenticated", "account": "default", "mode": "oauth", "username": "alice"}
    saved = json.loads(login_files.read_text())
    assert saved["refresh_token"] == "SYNTHETIC_REFRESH_ONLY"
    assert saved["access_token"] == "SYNTHETIC_ACCESS_ONLY"
    assert saved["scopes"] == oauth.SCOPES
    creds = auth.KaggleCredentials.load(auth.KaggleClient(), str(login_files))
    assert creds.get_username() == "alice"
    assert creds.get_access_token() == "SYNTHETIC_ACCESS_ONLY"
    request = post.call_args_list[0]
    assert request.args[0] == "https://www.kaggle.com/api/v1/oauth2/token"
    fields = request.kwargs["data"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(fields["code_verifier"].encode()).digest()).decode().rstrip("=")
    query = parse_qs(urlsplit(started["authorization_url"]).query)
    assert challenge == query["code_challenge"][0]
    assert fields["client_id"] == query["client_id"][0] == "kagglesdk"
    assert fields["redirect_uri"] == query["redirect_uri"][0]
    assert request.kwargs["allow_redirects"] is False and request.kwargs["timeout"] == (10, 30)
    assert token_response.close.called and identity_response.close.called
    text = capsys.readouterr()
    assert "SYNTHETIC_" not in text.out + text.err + reply.text + json.dumps(flow.status())
    opened.assert_called_once_with(started["authorization_url"])
    host = urlsplit(fields["redirect_uri"])
    with socket.socket() as connection:
        assert connection.connect_ex(("127.0.0.1", host.port)) != 0


def test_wrong_state_and_favicon_do_not_end_login(login_files, monkeypatch):
    flow = oauth.OAuthLogin()
    exchange = Mock(return_value="alice")
    monkeypatch.setattr(flow, "exchange", exchange)
    started = flow.start(launch_browser=False, timeout=5)
    url = callback(started, code="synthetic")
    prefix = url.split("/?")[0]
    assert requests.get(prefix + "/favicon.ico", timeout=2).status_code == 204
    assert requests.get(prefix + "/?state=wrong&code=synthetic", timeout=2).status_code == 400
    assert flow.status()["status"] == "pending" and not exchange.called
    assert requests.get(url, timeout=2).status_code == 200
    assert flow.wait()["status"] == "authenticated"


def test_declined_consent_preserves_existing_credentials(login_files):
    login_files.parent.mkdir(parents=True)
    login_files.write_text("existing file")
    flow = oauth.OAuthLogin()
    started = flow.start(launch_browser=False, timeout=5)
    assert requests.get(callback(started, error="access_denied"), timeout=2).status_code == 400
    assert flow.wait()["error"]["code"] == "authorization_declined"
    assert login_files.read_text() == "existing file"


def test_failed_introspection_does_not_replace_credentials_or_expose_tokens(login_files, monkeypatch):
    login_files.parent.mkdir(parents=True)
    login_files.write_text("existing file")
    fake_exchange(monkeypatch, identity={"active": False, "username": "alice"})
    flow = oauth.OAuthLogin()
    started = flow.start(launch_browser=False, timeout=5)
    reply = requests.get(callback(started, code="synthetic"), timeout=5)
    assert reply.status_code == 400
    assert flow.wait()["error"]["code"] == "oauth_exchange_failed"
    assert login_files.read_text() == "existing file"
    assert "SYNTHETIC_" not in json.dumps(flow.status())


def test_login_timeout_closes_listener_without_writing_file(login_files):
    flow = oauth.OAuthLogin()
    flow.start(launch_browser=False, timeout=1)
    assert flow.wait()["error"]["code"] == "login_timeout"
    assert not login_files.exists()


def test_browser_failure_still_returns_clickable_login_link(login_files, monkeypatch):
    flow = oauth.OAuthLogin()
    started = flow.start(opener=Mock(side_effect=OSError("synthetic")), timeout=5)
    assert started["browser_opened"] is False
    assert started["authorization_url"].startswith("https://www.kaggle.com/api/v1/oauth2/authorize?")
    requests.get(callback(started, error="access_denied"), timeout=2)
    flow.wait()


def test_repeated_start_reuses_single_pending_flow(login_files):
    flow = oauth.OAuthLogin()
    first = flow.start(launch_browser=False, timeout=5)
    assert flow.start(launch_browser=False)["authorization_url"] == first["authorization_url"]
    requests.get(callback(first, error="access_denied"), timeout=2)
    flow.wait()


@pytest.mark.parametrize("remaining", [-1, 60, 240])
def test_sdk_token_refreshes_before_expiry(remaining):
    refresh = Mock()
    credentials = SimpleNamespace(_access_token_expiration=datetime.now(timezone.utc) + timedelta(seconds=remaining),
                                  refresh_access_token=refresh, get_access_token=lambda: "synthetic")
    context = auth.AuthContext(mode="oauth", credentials=credentials)
    assert context.get_access_token() == "synthetic"
    refresh.assert_called_once()


def test_long_lived_token_does_not_refresh():
    credentials = SimpleNamespace(_access_token_expiration=datetime.now(timezone.utc) + timedelta(hours=1),
                                  refresh_access_token=Mock(), get_access_token=lambda: "synthetic")
    assert auth._access_token(credentials) == "synthetic"
    credentials.refresh_access_token.assert_not_called()


def test_login_reuses_existing_credentials_without_browser(monkeypatch):
    monkeypatch.setattr(auth, "resolve_auth", lambda: (SimpleNamespace(mode="oauth", username="alice"), {}))
    opener = Mock(side_effect=AssertionError("browser must not open"))
    monkeypatch.setattr(oauth.OAuthLogin, "start", opener)
    assert oauth.login()["reused"]
    assert not opener.called


def test_cli_login_delegates_options_and_never_prints_token(monkeypatch, capsys):
    login = Mock(return_value={"status": "authenticated", "username": "alice"})
    monkeypatch.setattr(oauth, "login", login)
    assert cli.main(["auth", "login", "--force", "--no-launch-browser", "--timeout", "25"]) == 0
    login.assert_called_once_with(account=None, force=True, no_launch_browser=True, timeout=25)
    assert json.loads(capsys.readouterr().out)["username"] == "alice"


def test_oauth_opens_existing_chrome_profile(monkeypatch):
    from kaggle_extend_api import browser as web_login
    opened = Mock()
    monkeypatch.setattr(web_login, "open_existing_browser", opened)
    assert oauth._open_authorization("https://www.kaggle.com/test-authorize")
    opened.assert_called_once_with("chrome", "https://www.kaggle.com/test-authorize")


def test_oauth_falls_back_to_default_browser_when_chrome_unavailable(monkeypatch):
    from kaggle_extend_api import browser as web_login
    monkeypatch.setattr(web_login, "open_existing_browser", Mock(side_effect=AuthenticationError("Chrome unavailable")))
    fallback = Mock(return_value=True)
    monkeypatch.setattr(oauth.webbrowser, "open", fallback)
    assert oauth._open_authorization("https://www.kaggle.com/test-authorize")
    fallback.assert_called_once()
