import json
import sys
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

import kaggle_extend_api
from kaggle_extend_api import browser_auth, web_auth, web_login
from kaggle_extend_api.errors import AuthenticationError, SessionError
from test_persistence import fake_client, response


def candidate(value="synthetic"):
    session = requests.Session()
    session.cookies.set("XSRF-TOKEN", value, domain=".kaggle.com")
    return session


def automatic_client(monkeypatch, sdk_response):
    client = fake_client()
    client._web_session = None
    client._web_auth_explicit = False
    client._auto_web_auth = True
    client._refresh_auth = Mock()
    sdk = requests.Session()
    sdk.post = Mock(return_value=sdk_response)
    client._sdk = SimpleNamespace(http_client=lambda: SimpleNamespace(_session=sdk))
    monkeypatch.setattr("kaggle_extend_api.persistence.configured_cookie_file", lambda: None)
    return client, sdk


def test_sdk_success_never_reads_browser(monkeypatch):
    client, sdk = automatic_client(monkeypatch, response({"ok": True}))
    loader = Mock(side_effect=AssertionError("browser not needed"))
    monkeypatch.setattr(browser_auth, "browser_sessions", loader)
    assert client._web_rpc("GetKernel", {}) == {"ok": True}
    assert client._web_auth_source == "sdk"
    assert not loader.called


def test_sdk_rejection_uses_browser_then_caches_session(monkeypatch):
    client, sdk = automatic_client(monkeypatch, response({}, 401))
    browser = candidate()
    browser.post = Mock(return_value=response({"ok": True}))
    loader = Mock(return_value=iter([(browser, "chrome")]))
    monkeypatch.setattr(browser_auth, "browser_sessions", loader)
    assert client._web_rpc("UpdateKernelPersistence", {"kernelId": 123}) == {"ok": True}
    assert client._web_auth_source == "chrome"
    assert client._web_rpc("GetKernel", {}) == {"ok": True}
    assert sdk.post.call_count == 1
    assert loader.call_count == 1


def test_rejected_browser_closed_and_next_candidate_used(monkeypatch):
    client, sdk = automatic_client(monkeypatch, response({}, 401))
    rejected, accepted = candidate(), candidate()
    rejected.post = Mock(return_value=response({}, 401))
    rejected.close = Mock()
    accepted.post = Mock(return_value=response({"ok": True}))
    monkeypatch.setattr(browser_auth, "browser_sessions", lambda *a, **k: iter([(rejected, "chrome"), (accepted, "edge")]))
    client._web_rpc("UpdateKernelPersistence", {})
    assert rejected.close.called
    assert client._web_auth_source == "edge"
    assert client._web_auth_failures == [{"source": "chrome", "reason": "web_auth_rejected"}]


def test_explicit_session_rejection_does_not_change_identity(monkeypatch):
    client = fake_client()
    client._web_auth_explicit = True
    client._web_session.post = Mock(return_value=response({}, 403))
    loader = Mock()
    monkeypatch.setattr(browser_auth, "browser_sessions", loader)
    with pytest.raises(AuthenticationError):
        client._web_rpc("UpdateKernelPersistence", {})
    assert not loader.called


def test_disable_auto_web_auth_and_network_errors_do_not_discover(monkeypatch):
    client, sdk = automatic_client(monkeypatch, response({}, 401))
    loader = Mock()
    monkeypatch.setattr(browser_auth, "browser_sessions", loader)
    client._auto_web_auth = False
    with pytest.raises(AuthenticationError):
        client._web_rpc("UpdateKernelPersistence", {})
    client._auto_web_auth = True
    sdk.post.return_value = response({}, 500)
    with pytest.raises(SessionError):
        client._web_rpc("UpdateKernelPersistence", {})
    assert not loader.called


def test_browser_filters_domains_expiry_and_disables_shadowcopy(monkeypatch):
    module = ModuleType("browser_cookie3")
    original = object()
    module.shadowcopy = original
    jar = candidate().cookies
    jar.set("foreign", "synthetic", domain="kaggle.com.evil.invalid")
    jar.set("expired", "synthetic", domain=".kaggle.com", expires=int(time.time()) - 60)
    def read(**kwargs):
        assert kwargs == {"domain_name": "kaggle.com"}
        assert module.shadowcopy is None
        return jar
    module.chrome = read
    monkeypatch.setitem(sys.modules, "browser_cookie3", module)
    monkeypatch.setattr(browser_auth, "browser_sources", lambda name: iter([("chrome", None, None)]))
    session, source = next(browser_auth.browser_sessions("chrome"))
    assert source == "chrome"
    assert [c.name for c in session.cookies] == ["XSRF-TOKEN"]
    assert module.shadowcopy is original


def test_browser_errors_never_contain_exception_secrets(monkeypatch):
    module = ModuleType("browser_cookie3")
    module.chrome = Mock(side_effect=ValueError("SECRET_EXAMPLE"))
    monkeypatch.setitem(sys.modules, "browser_cookie3", module)
    monkeypatch.setattr(browser_auth, "browser_sources", lambda name: iter([("chrome", None, None)]))
    failures = []
    assert list(browser_auth.browser_sessions(failures=failures)) == []
    assert "SECRET_EXAMPLE" not in str(browser_auth.auth_failure(failures))


def test_windows_discovers_multiple_profiles(monkeypatch, tmp_path):
    monkeypatch.setattr(browser_auth.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "Google/Chrome/User Data"
    for profile in ("Default", "Profile 2", "Unrelated"):
        path = root / profile / "Network/Cookies"
        path.parent.mkdir(parents=True)
        path.touch()
    sources = list(browser_auth.browser_sources("chrome"))
    assert len(sources) == 2
    assert all(s[2] == root / "Local State" for s in sources)


def test_auto_setup_saves_verified_browser_only(monkeypatch, tmp_path):
    http = candidate()
    http.close = Mock()
    client = SimpleNamespace(check_persistence_auth=Mock(return_value={"write_authenticated": True}),
                             _web_auth_source="chrome", _web_session=http)
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", lambda **kwargs: client)
    cookie_path = tmp_path / "user-profile/cookies.json"
    config = tmp_path / "user-profile/config.json"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_path)
    monkeypatch.setattr(web_auth, "config_path", lambda: config)
    result = web_auth.auto_web_auth("owner/book", interactive=False)
    assert result["auth_source"] == "chrome"
    assert json.loads(cookie_path.read_text())["cookies"][0]["value"] == "synthetic"
    assert "synthetic" not in config.read_text()
    assert http.close.called


def test_setup_falls_back_to_login_only_when_allowed(monkeypatch):
    client = SimpleNamespace(check_persistence_auth=Mock(side_effect=AuthenticationError("no usable login")))
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", lambda **kwargs: client)
    login = Mock(return_value={"write_authenticated": True})
    monkeypatch.setattr(web_login, "login_web", login)
    with pytest.raises(AuthenticationError):
        web_auth.auto_web_auth("owner/book", interactive=False)
    assert not login.called
    result = web_auth.auto_web_auth("owner/book", browser="edge")
    login.assert_called_once_with("owner/book", channel="msedge", managed=True)
    assert result["auth_source"] == "managed_browser_login"


def test_missing_optional_cookie_dependency(monkeypatch):
    monkeypatch.setitem(sys.modules, "browser_cookie3", None)
    failures = []
    assert not list(browser_auth.browser_sessions(failures=failures))
    assert failures == [{"source": "browser", "reason": "optional_dependency_missing"}]


def test_normal_login_uses_existing_browser_and_verified_cookies(monkeypatch, tmp_path):
    http = candidate()
    http.close = Mock()
    monkeypatch.setattr(browser_auth, "browser_sessions", lambda *a, **k: iter([(http, "chrome")]))
    client = SimpleNamespace(check_persistence_auth=Mock(return_value={"write_authenticated": True}))
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", lambda **kwargs: client)
    cookie_path, config = tmp_path / "cookies.json", tmp_path / "config.json"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_path)
    monkeypatch.setattr(web_auth, "config_path", lambda: config)
    opener = Mock()
    result = web_login.login_web("owner/book", opener=opener)
    opener.assert_called_once_with("chrome", "https://www.kaggle.com/account/login")
    assert result["auth_source"] == "chrome"
    assert http.close.called
    assert json.loads(cookie_path.read_text())["cookies"][0]["value"] == "synthetic"


def test_normal_login_accepts_export_when_browser_read_is_blocked(monkeypatch, tmp_path):
    cookie_path, config = tmp_path / "cookies.json", tmp_path / "config.json"
    cookie_path.write_text(json.dumps({"cookies": browser_auth.cookie_records(candidate())}))
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_path)
    monkeypatch.setattr(web_auth, "config_path", lambda: config)
    monkeypatch.setattr(browser_auth, "browser_sessions", lambda *a, **k: iter([]))
    client = SimpleNamespace(check_persistence_auth=Mock(return_value={"write_authenticated": True}))
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", lambda **kwargs: client)
    result = web_login.login_web("owner/book", opener=Mock())
    assert result["auth_source"] == "cookie_file"
    assert config.exists()


def test_normal_login_failure_never_saves_auth(monkeypatch, tmp_path):
    cookie_path, config = tmp_path / "cookies.json", tmp_path / "config.json"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_path)
    monkeypatch.setattr(web_auth, "config_path", lambda: config)
    monkeypatch.setattr(browser_auth, "browser_sessions", lambda *a, **k: iter([]))
    with pytest.raises(AuthenticationError, match="No credentials were saved"):
        web_login.login_web("owner/book", opener=Mock(), prompt=lambda message: None)
    assert not cookie_path.exists()
    assert not config.exists()


def test_existing_windows_chrome_launch_has_no_profile_or_debugging_flags(monkeypatch, tmp_path):
    monkeypatch.setattr(web_login.sys, "platform", "win32")
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    executable = tmp_path / "Google/Chrome/Application/chrome.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    launch = Mock()
    monkeypatch.setattr(web_login.subprocess, "Popen", launch)
    web_login.open_existing_browser("chrome", "https://www.kaggle.com/account/login")
    assert launch.call_args.args[0] == [str(executable), "https://www.kaggle.com/account/login"]
