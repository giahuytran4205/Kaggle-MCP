import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from kaggle_extend_api import accounts, auth, oauth, KaggleAgent, KaggleSessionClient
from kaggle_extend_api.credentials import RefreshCredentials
from kaggle_extend_api.errors import AuthenticationError, LoginRequired
from kaggle_extend_api.runtime import AccountRuntime
from kaggle_extend_api.storage import atomic_json
from test_agent import FakeClient, complete


def credentials(account, username, *, seconds=3600, token="SYNTHETIC_ACCESS", refresh="SYNTHETIC_REFRESH"):
    data = {"username": username, "access_token": token, "refresh_token": refresh,
            "access_token_expiration": (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(),
            "scopes": ["resources.admin:*"]}
    atomic_json(accounts.credential_path(account), data)
    accounts.register(account, username, activate=False)
    return accounts.credential_path(account)


@pytest.fixture
def profiles(monkeypatch, tmp_path):
    monkeypatch.delenv("KAGGLE_API_TOKEN", raising=False)
    monkeypatch.setattr(auth, "DEFAULT_CREDENTIALS_FILE", str(tmp_path / "cli/credentials.json"))
    monkeypatch.setattr(auth, "DEFAULT_KAGGLE_JSON", str(tmp_path / "no-legacy.json"))
    return tmp_path


def reply(payload, status=200):
    value = requests.Response()
    value.status_code = status
    value._content = json.dumps(payload).encode()
    value.close = Mock()
    return value


def test_named_accounts_are_isolated_from_environment_and_cli_login(profiles, monkeypatch):
    default = credentials("default", "alice")
    second = credentials("research", "bob")
    monkeypatch.setenv("KAGGLE_API_TOKEN", "SYNTHETIC_ENV")
    context, args = auth.resolve_auth(account="research")
    assert context.username == "bob" and args["api_token"] == "SYNTHETIC_ACCESS"
    assert auth.resolve_auth(account="default")[1]["api_token"] == "SYNTHETIC_ENV"
    assert default != second
    assert "SYNTHETIC_" not in json.dumps(accounts.list_accounts())
    accounts.use("research")
    assert auth.resolve_auth()[0].username == "bob"


def test_refresh_expired_token_saves_rotation_to_own_file(profiles, monkeypatch):
    default = credentials("default", "alice")
    path = credentials("research", "bob", seconds=-3600)
    original_default = default.read_bytes()
    response = reply({"access_token": "SYNTHETIC_NEW", "refresh_token": "SYNTHETIC_ROTATED", "expires_in": 10800})
    post = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "post", post)
    context, args = auth.resolve_auth(account="research")
    assert context.username == "bob" and args["api_token"] == "SYNTHETIC_NEW"
    saved = json.loads(path.read_text())
    assert saved["refresh_token"] == "SYNTHETIC_ROTATED"
    assert default.read_bytes() == original_default
    assert response.close.called
    assert post.call_args.kwargs["data"] == {"grant_type": "refresh_token", "refresh_token": "SYNTHETIC_REFRESH"}
    assert post.call_args.kwargs["allow_redirects"] is False
    assert post.call_count == 1
    # Subsequent process/client uses rotated data without prompting or refreshing again.
    assert auth.resolve_auth(account="research")[1]["api_token"] == "SYNTHETIC_NEW"
    assert post.call_count == 1


def test_old_client_reloads_newer_tokens_instead_of_refreshing_stale_grant(profiles, monkeypatch):
    path = credentials("research", "bob", seconds=-1)
    first = RefreshCredentials.load(auth.KaggleClient(), path)
    credentials("research", "bob", token="SYNTHETIC_FROM_OTHER_PROCESS", refresh="SYNTHETIC_ROTATED")
    post = Mock(side_effect=AssertionError("must reuse refreshed file"))
    monkeypatch.setattr(requests.Session, "post", post)
    assert first.get_access_token() == "SYNTHETIC_FROM_OTHER_PROCESS"
    assert not post.called


def test_concurrent_clients_share_one_refresh(profiles, monkeypatch):
    path = credentials("research", "bob", seconds=-1)
    left, right = (RefreshCredentials.load(auth.KaggleClient(), path) for _ in range(2))
    post = Mock(return_value=reply({"access_token": "SYNTHETIC_NEW", "refresh_token": "SYNTHETIC_ROTATED", "expires_in": 3600}))
    monkeypatch.setattr(requests.Session, "post", post)
    results, errors = [], []
    start = threading.Barrier(3)
    def work(value):
        start.wait()
        try:
            results.append(value.get_access_token())
        except Exception as exc:
            errors.append(exc)
    threads = [threading.Thread(target=work, args=(c,)) for c in (left, right)]
    for thread in threads:
        thread.start()
    start.wait()
    for thread in threads:
        thread.join(timeout=5)
    assert not errors
    assert results == ["SYNTHETIC_NEW"] * 2
    assert post.call_count == 1


def test_network_refresh_failure_preserves_grant_and_does_not_need_login(profiles, monkeypatch):
    path = credentials("research", "bob", seconds=-1)
    original = path.read_bytes()
    monkeypatch.setattr(requests.Session, "post", Mock(side_effect=requests.ConnectionError("SYNTHETIC_SECRET")))
    with pytest.raises(AuthenticationError) as error:
        auth.resolve_auth(account="research")
    assert not isinstance(error.value, LoginRequired)
    assert "SYNTHETIC_SECRET" not in str(error.value)
    assert path.read_bytes() == original


def test_still_valid_token_works_during_short_refresh_outage(profiles, monkeypatch):
    credentials("research", "bob", seconds=180)
    monkeypatch.setattr(requests.Session, "post", Mock(side_effect=requests.Timeout("offline")))
    assert auth.resolve_auth(account="research")[1]["api_token"] == "SYNTHETIC_ACCESS"


def test_revoked_refresh_grant_is_distinguished_from_token_expiry(profiles, monkeypatch):
    path = credentials("research", "bob", seconds=-1)
    monkeypatch.setattr(requests.Session, "post", Mock(return_value=reply({"error": "invalid_grant"}, 400)))
    with pytest.raises(LoginRequired, match="revoked"):
        auth.resolve_auth(account="research")
    assert path.exists()


def test_logout_one_account_does_not_affect_another_or_revoke_remote(profiles):
    default = credentials("default", "alice")
    research = credentials("research", "bob")
    stale = RefreshCredentials.load(auth.KaggleClient(), research)
    result = accounts.logout("research")
    assert result["status"] == "logged_out" and result["remote_sessions_stopped"] is False
    assert default.exists() and not research.exists()
    with pytest.raises(LoginRequired):
        stale.get_access_token()
    with pytest.raises(LoginRequired):
        auth.resolve_auth(account="research")
    assert auth.resolve_auth(account="default")[0].username == "alice"


def test_default_logout_blocks_environment_fallback(profiles, monkeypatch):
    credentials("default", "alice")
    accounts.logout("default")
    monkeypatch.setenv("KAGGLE_API_TOKEN", "SYNTHETIC_ENV")
    with pytest.raises(LoginRequired, match="logged out"):
        auth.resolve_auth(account="default")


def test_login_rejects_rebinding_account_alias_to_other_identity(profiles):
    path = credentials("research", "bob")
    before = path.read_bytes()
    with pytest.raises(AuthenticationError, match="different Kaggle user"):
        oauth._save_credentials({"username": "alice"}, account="research")
    assert path.read_bytes() == before
    accounts.logout("research")
    with pytest.raises(AuthenticationError, match="bound"):
        oauth._save_credentials({"username": "alice"}, account="research")
    assert not path.exists()


def test_selectors_pin_account_and_session_across_switches(profiles):
    credentials("left", "alice")
    credentials("right", "bob")
    runtime = AccountRuntime()
    runtime.agents["left"] = left = KaggleAgent(FakeClient(), account="left")
    runtime.agents["right"] = right = KaggleAgent(FakeClient(), account="right")
    a = left.open("demo", name="detector", wait=1)
    b = right.open("demo", name="detector", wait=1)
    assert a["session"] != b["session"]
    accounts.use("right")
    assert runtime.agent() is right
    assert runtime.agent(session=a["session"]) is left
    with pytest.raises(ValueError, match="does not own"):
        runtime.agent(account="right", session=a["session"])
    task = complete(left, left.run("print('left')", name="training", wait=1))
    assert runtime.agent(job=task["job"]) is left
    assert left.files("read", "result.txt", job=task["job"])["text"] == "abcdef"
    runtime.logout("left")
    assert left.job(task["job"], wait=0)["status"] == "done"
    with pytest.raises(LoginRequired):
        runtime.agent(session=a["session"])


def test_401_refresh_updates_http_bearer_and_retries_once(profiles, monkeypatch):
    credentials("research", "bob")
    client = KaggleSessionClient(account="research")
    client._sdk.http_client()._init_session()
    response = reply({"access_token": "SYNTHETIC_NEW", "expires_in": 3600})
    monkeypatch.setattr(requests.Session, "post", Mock(return_value=response))
    denied = reply({}, 401)
    function = Mock(side_effect=[requests.HTTPError(response=denied), "ok"])
    assert client._auth_call(function) == "ok"
    assert function.call_count == 2
    prepared = requests.Request("GET", "https://example.invalid").prepare()
    client._sdk.http_client()._session.auth(prepared)
    assert prepared.headers["Authorization"] == "Bearer SYNTHETIC_NEW"
    assert denied.close.called


def test_network_or_403_is_not_retried_as_mutation(profiles):
    credentials("research", "bob")
    client = KaggleSessionClient(account="research")
    for exc in (requests.Timeout("unknown effect"), requests.HTTPError(response=reply({}, 403))):
        function = Mock(side_effect=exc)
        with pytest.raises(type(exc)):
            client._auth_call(function)
        assert function.call_count == 1


def test_cached_session_auth_failure_keeps_typed_error(profiles):
    from kaggle_extend_api import session_cache
    credentials("research", "bob")
    client = KaggleSessionClient(account="research")
    session_cache.remember("owner/demo", 123, account="bob")
    client._operations = SimpleNamespace(get_operation=Mock(side_effect=LoginRequired("revoked")))
    with pytest.raises(LoginRequired, match="revoked"):
        client.find_session("owner/demo")


def test_login_during_network_refresh_outage_does_not_open_browser(profiles, monkeypatch):
    credentials("research", "bob", seconds=-1)
    monkeypatch.setattr(requests.Session, "post", Mock(side_effect=requests.ConnectionError("offline")))
    start = Mock(side_effect=AssertionError("do not start OAuth"))
    monkeypatch.setattr(oauth.OAuthLogin, "start", start)
    with pytest.raises(AuthenticationError) as error:
        oauth.login(account="research")
    assert not isinstance(error.value, LoginRequired) and not start.called


@pytest.mark.parametrize("name", ["../other", "a/b", "", "A" * 50, "a.b", " a"])
def test_account_names_cannot_escape_credential_root(name):
    with pytest.raises(ValueError):
        accounts.credential_path(name)
