import json
import sys
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import kaggle_extend_api
from kaggle_extend_api import cli, web_auth, web_login
from kaggle_extend_api.errors import AuthenticationError
from test_persistence import fake_client, response


@pytest.fixture
def saved_auth(monkeypatch, tmp_path):
    monkeypatch.delenv("KAGGLE_WEB_COOKIES_FILE", raising=False)
    config = tmp_path / "user-profile" / "web-auth.json"
    monkeypatch.setattr(web_auth, "config_path", lambda: config)
    return config


def test_config_saves_location_only_and_env_takes_precedence(saved_auth, tmp_path, monkeypatch):
    cookies = tmp_path / "synthetic-cookies.json"
    cookies.write_text('[{"name":"sample","value":"synthetic-only"}]')
    web_auth.save_cookie_location(cookies)
    assert json.loads(saved_auth.read_text()) == {"cookies_file": str(cookies.resolve())}
    assert "synthetic-only" not in saved_auth.read_text()
    assert web_auth.configured_cookie_file() == str(cookies.resolve())
    monkeypatch.setenv("KAGGLE_WEB_COOKIES_FILE", "explicit-env.json")
    assert web_auth.configured_cookie_file() == "explicit-env.json"


def test_invalid_saved_config_is_actionable_without_content(saved_auth):
    saved_auth.parent.mkdir(parents=True)
    saved_auth.write_text('["sensitive-content"]')
    with pytest.raises(AuthenticationError, match="web-configure") as exc:
        web_auth.configured_cookie_file()
    assert "sensitive-content" not in str(exc.value)


def test_write_auth_check_does_not_skip_matching_mode():
    client = fake_client()
    client._web_session.post = Mock(side_effect=[
        response({"id": 123, "persistence": "PERSISTENCE_MODE_FILES"}),
        response({}), response({"id": 123, "persistence": "PERSISTENCE_MODE_FILES"})])
    assert client.check_persistence_auth("owner/book")["write_authenticated"]
    assert client._web_session.post.call_count == 3
    assert client._web_session.post.call_args_list[1].kwargs["json"]["persistence"] == "PERSISTENCE_MODE_FILES"


def test_failed_write_auth_does_not_save_configuration(saved_auth, tmp_path, monkeypatch, capsys):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text("[]")
    check = Mock(side_effect=AuthenticationError("not signed in"))
    monkeypatch.setattr(cli, "KaggleSessionClient", lambda **kwargs: SimpleNamespace(check_persistence_auth=check))
    assert cli.main(["auth", "web-configure", "--slug", "owner/book", "--cookies-file", str(cookie_file)]) == 1
    assert not saved_auth.exists()
    assert "not signed in" in capsys.readouterr().err


def test_cli_config_and_status_without_starting_session(saved_auth, tmp_path, monkeypatch, capsys):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text("[]")
    client = SimpleNamespace(check_persistence_auth=Mock(return_value={"write_authenticated": True}))
    monkeypatch.setattr(cli, "KaggleSessionClient", lambda **kwargs: client)
    assert cli.main(["auth", "web-configure", "--slug", "owner/book", "--cookies-file", str(cookie_file)]) == 0
    assert json.loads(capsys.readouterr().out)["write_authenticated"]
    assert cli.main(["auth", "web-status"]) == 0
    assert json.loads(capsys.readouterr().out)["file_exists"]


@pytest.mark.parametrize("auth_ok", [True, False])
def test_login_opens_only_login_page_and_saves_after_verified_write(saved_auth, tmp_path, monkeypatch, auth_ok):
    cookie_file = tmp_path / "user-profile" / "cookies.json"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_file)
    page = SimpleNamespace(goto=Mock())
    cookies = [{"domain": ".kaggle.com", "path": "/", "name": "XSRF-TOKEN",
                "value": "synthetic-only", "expires": -1, "secure": True}]
    context = SimpleNamespace(new_page=lambda: page, cookies=Mock(return_value=cookies))
    browser = SimpleNamespace(new_context=lambda: context, close=Mock())
    launch = Mock(return_value=browser)
    runtime = MagicMock()
    runtime.__enter__.return_value = SimpleNamespace(chromium=SimpleNamespace(launch=launch))
    module = ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: runtime
    module.Error = type("FakePlaywrightError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "playwright", ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    def client(**kwargs):
        assert kwargs["web_session"].cookies.get("XSRF-TOKEN") == "synthetic-only"
        check = Mock(return_value={"write_authenticated": True})
        if not auth_ok:
            check.side_effect = AuthenticationError("not signed in")
        return SimpleNamespace(check_persistence_auth=check)
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", client)
    if auth_ok:
        result = web_login.login_web("owner/book", prompt=lambda message: None, isolated=True)
        assert result["write_authenticated"]
        assert json.loads(cookie_file.read_text()) == {"cookies": cookies}
        assert "synthetic-only" not in saved_auth.read_text()
    else:
        with pytest.raises(AuthenticationError):
            web_login.login_web("owner/book", prompt=lambda message: None, isolated=True)
        assert not cookie_file.exists()
        assert not saved_auth.exists()
    page.goto.assert_called_once_with("https://www.kaggle.com/account/login", wait_until="domcontentloaded")
    launch.assert_called_once_with(channel="chrome", headless=False)
    assert browser.close.called


def test_saved_cookie_source_used_without_browser(saved_auth, tmp_path):
    cookies = tmp_path / "cookies.json"
    cookies.write_text(json.dumps([{"domain": ".kaggle.com", "name": "XSRF-TOKEN", "value": "synthetic"}]))
    web_auth.save_cookie_location(cookies)
    client = fake_client()
    client._web_session = None
    from kaggle_extend_api import persistence
    original = persistence.load_web_cookies
    # Intercept only HTTP, proving the real stored file is loaded automatically.
    from unittest.mock import patch
    def load(path):
        session = original(path)
        session.post = Mock(return_value=response({}))
        return session
    with patch.object(persistence, "load_web_cookies", side_effect=load):
        client._web_rpc("UpdateKernelPersistence", {})
    assert client._web_session.cookies.get("XSRF-TOKEN") == "synthetic"


@pytest.mark.parametrize("auth_ok", [True, False])
def test_managed_chrome_uses_dedicated_profile_and_verified_kaggle_cookies(saved_auth, tmp_path, monkeypatch, auth_ok):
    cookie_file = tmp_path / "user-profile/cookies.json"
    profile = tmp_path / "user-profile/auth-browser/chrome"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_file)
    monkeypatch.setattr(web_login, "managed_profile_path", lambda channel: profile)
    page = SimpleNamespace(goto=Mock())
    login_cookie = {"domain": ".kaggle.com", "path": "/", "name": "test-login",
                    "value": "synthetic-only", "expires": -1, "secure": True, "httpOnly": True}
    context = SimpleNamespace(new_page=lambda: page, cookies=Mock(return_value=[
        login_cookie, {**login_cookie, "domain": ".google.com"},
        {**login_cookie, "name": "expired", "expires": time.time() - 60}]), close=Mock())
    launch = Mock(return_value=context)
    runtime = MagicMock()
    runtime.__enter__.return_value = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    module = ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: runtime
    module.Error = type("FakePlaywrightError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "playwright", ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    def client(**kwargs):
        assert [(c.name, c.domain) for c in kwargs["web_session"].cookies] == [("test-login", ".kaggle.com")]
        check = Mock(return_value={"write_authenticated": True})
        if not auth_ok:
            check.side_effect = AuthenticationError("synthetic rejection")
        return SimpleNamespace(check_persistence_auth=check)
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", client)
    if auth_ok:
        result = web_login.login_web("owner/book", managed=True, prompt=lambda message: None)
        assert result["write_authenticated"]
        assert json.loads(cookie_file.read_text()) == {"cookies": [login_cookie]}
        assert "synthetic-only" not in saved_auth.read_text()
    else:
        with pytest.raises(AuthenticationError):
            web_login.login_web("owner/book", managed=True, prompt=lambda message: None)
        assert not cookie_file.exists()
        assert not saved_auth.exists()
    launch.assert_called_once_with(str(profile), channel="chrome", headless=False, chromium_sandbox=True)
    page.goto.assert_called_once_with("https://www.kaggle.com/account/login", wait_until="domcontentloaded")
    assert context.close.called


def test_login_does_not_repeatedly_probe_rejected_unchanged_cookies(saved_auth, tmp_path, monkeypatch):
    cookie_file = tmp_path / "user-profile/cookies.json"
    monkeypatch.setattr(web_login, "default_cookie_path", lambda: cookie_file)
    cookie = {"domain": ".kaggle.com", "path": "/", "name": "XSRF-TOKEN",
              "value": "synthetic-xsrf", "expires": -1, "secure": True}
    logged_in = {**cookie, "name": "test-login", "value": "synthetic-login"}
    page = SimpleNamespace(goto=Mock())
    context = SimpleNamespace(new_page=lambda: page, cookies=Mock(side_effect=[
        [cookie], [cookie], [cookie], [cookie, logged_in]]))
    browser = SimpleNamespace(new_context=lambda: context, close=Mock())
    runtime = MagicMock()
    runtime.__enter__.return_value = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kwargs: browser))
    module = ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: runtime
    module.Error = type("FakePlaywrightError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "playwright", ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    check = Mock(side_effect=[AuthenticationError("not signed in"), {"write_authenticated": True}])
    monkeypatch.setattr(kaggle_extend_api, "KaggleSessionClient", lambda **kwargs: SimpleNamespace(check_persistence_auth=check))
    monkeypatch.setattr(web_login.time, "sleep", Mock())
    assert web_login.login_web("owner/book", isolated=True)["write_authenticated"]
    assert check.call_count == 2
    assert browser.close.called


def test_cli_login_profile_modes_are_exclusive_and_timeout_validated(monkeypatch):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["auth", "web-login", "--slug", "owner/book",
                                      "--managed-profile", "--isolated-profile"])
    with pytest.raises(ValueError, match="positive"):
        web_login.login_web("owner/book", managed=True, timeout=0)
    with pytest.raises(ValueError, match="chrome or msedge"):
        web_login.login_web("owner/book", channel="firefox", managed=True)
