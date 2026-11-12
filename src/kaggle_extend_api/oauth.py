"""CLI-compatible OAuth/PKCE login; no API key or cookie export required.

Shares kagglesdk's registered client, authorization builder and credential
format. Editor-only RPC web cookies are separate from this OAuth login.
"""

import base64
import hashlib
import hmac
import json
import math
import secrets
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import requests
from kagglesdk.kaggle_client import KaggleClient
from kagglesdk.kaggle_oauth import KaggleOAuth

from kaggle_extend_api import auth, accounts
from kaggle_extend_api.storage import atomic_json, file_lock
from kaggle_extend_api.errors import AuthenticationError, LoginRequired

SCOPES = ["resources.admin:*"]  # Same default scope as kaggle auth login.


def _open_authorization(url):
    # Prefer the user's normal Chrome profile, without a managed/test profile.
    from kaggle_extend_api.browser import open_existing_browser
    try:
        open_existing_browser("chrome", url)
        return True
    except AuthenticationError:
        return webbrowser.open(url)


def _save_credentials(data, account=None):
    account = accounts.account_name(account or "default")
    path = accounts.credential_path(account)
    with file_lock(path):
        if path.is_file():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous.get("username") != data.get("username"):
                raise AuthenticationError("Account alias belongs to a different Kaggle user; use a new alias")
        saved = accounts._metadata().get("profiles", {}).get(account, {}).get("username")
        if saved and saved != data.get("username"):
            raise AuthenticationError("Account alias is bound to another Kaggle identity; choose a new account name")
        atomic_json(path, data)
        accounts.register(account, data["username"], activate=False)


class OAuthLogin:
    """One login at a time; callback server binds loopback only."""

    def __init__(self, account=None):
        self.account = accounts.account_name(account or "default")
        self._lock = threading.RLock()
        self._done = threading.Event()
        self._state = "not_started"
        self._url = None
        self._username = None
        self._error = None
        self._thread = None
        self._opened = False

    def status(self):
        with self._lock:
            result = {"status": self._state, "account": self.account}
            if self._state == "pending":
                result.update({"authorization_url": self._url, "browser_opened": self._opened,
                               "next_action": "Complete Kaggle sign-in/consent in the browser, then poll kaggle_status. Do not copy any API key or token."})
            elif self._username:
                result.update({"mode": "oauth", "username": self._username})
            if self._error:
                result["error"] = self._error
            return result

    def start(self, *, timeout=300, launch_browser=True, opener=None):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 1 <= timeout <= 1800:
            raise ValueError("OAuth timeout must be 1..1800 seconds")
        with self._lock:
            if self._state != "not_started":
                return self.status()
            self._done.clear()
            self._error = None
            self._username = None
            self._opened = False
            state = secrets.token_urlsafe(32)
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            login = self

            class Handler(BaseHTTPRequestHandler):
                def setup(self):
                    self.request.settimeout(5)
                    super().setup()

                def log_message(self, *args):
                    pass  # Never log callback paths, codes or state.

                def do_GET(self):
                    parsed = urlsplit(self.path)
                    if parsed.path == "/favicon.ico":
                        self.send_response(204)
                        self.end_headers()
                        return
                    values = parse_qs(parsed.query)
                    received = values.get("state", [""])[0]
                    valid = parsed.path == "/" and hmac.compare_digest(received.encode("utf-8"), state.encode("ascii"))
                    if not valid or ("code" not in values and "error" not in values):
                        self.respond(400, "Invalid callback. Continue from the original Kaggle login page.")
                        return
                    if "error" in values:
                        login.fail("authorization_declined", "Kaggle authorization was declined. Run login again when ready.")
                        self.respond(400, "Authorization declined. You can close this window.")
                        return
                    try:
                        username = login.exchange(values["code"][0], verifier, redirect)
                    except Exception:
                        login.fail("oauth_exchange_failed", "Could not verify/save Kaggle login. Existing credentials were preserved; check connectivity and try again.")
                        self.respond(400, "Authentication failed. Return to Codex and try again.")
                        return
                    with login._lock:
                        if login._done.is_set():
                            self.respond(400, "Login was cancelled. Return to Codex.")
                            return
                        login._username = username
                        login._state = "authenticated"
                        login._done.set()
                    self.respond(200, "Kaggle authentication successful. Return to Codex; you can close this window.")

                def respond(self, code, message):
                    body = message.encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            server = HTTPServer(("127.0.0.1", 0), Handler)
            server.timeout = 0.25
            redirect = f"http://localhost:{server.server_address[1]}"
            try:
                self._url = KaggleClient(verbose=False).http_client().build_start_oauth_url(
                    client_id=KaggleOAuth.OAUTH_CLIENT_ID, redirect_uri=redirect, scope=SCOPES,
                    state=state, code_challenge=challenge)
            except Exception:
                server.server_close()
                raise AuthenticationError("Could not prepare Kaggle OAuth login") from None
            self._state = "pending"
            deadline = time.monotonic() + timeout

            def receive():
                try:
                    while not self._done.is_set():
                        if time.monotonic() >= deadline:
                            self.fail("login_timeout", "Login timed out. Run login again; no new credentials were saved.")
                            break
                        server.handle_request()
                finally:
                    server.server_close()

            self._thread = threading.Thread(target=receive, name="kaggle-oauth-callback", daemon=True)
            self._thread.start()  # Bind/listen before opening browser.
        if launch_browser:
            try:
                opened = bool((opener or _open_authorization)(self._url))
            except Exception:
                opened = False
            with self._lock:
                self._opened = opened
        return self.status()

    def exchange(self, code, verifier, redirect):
        with requests.Session() as http:
            response = http.post("https://www.kaggle.com/api/v1/oauth2/token", data={
                "grant_type": "authorization_code", "client_id": KaggleOAuth.OAUTH_CLIENT_ID,
                "redirect_uri": redirect, "code": code, "code_verifier": verifier}, timeout=(10, 30), allow_redirects=False)
            try:
                response.raise_for_status()
                data = response.json()
            finally:
                response.close()
            if not isinstance(data, dict):
                raise AuthenticationError("Invalid OAuth token response")
            access, refresh = data.get("access_token"), data.get("refresh_token")
            expires = data.get("expires_in")
            if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
                raise AuthenticationError("OAuth response did not contain refreshable credentials")
            if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires) or expires <= 0:
                raise AuthenticationError("OAuth response did not contain a valid expiry")
            response = http.post("https://www.kaggle.com/api/v1/oauth2/introspect", data={"token": access},
                                 timeout=(10, 30), allow_redirects=False)
            try:
                response.raise_for_status()
                identity = response.json()
            finally:
                response.close()
        if not isinstance(identity, dict):
            raise AuthenticationError("Invalid OAuth identity response")
        username = identity.get("username")
        if identity.get("active") is not True or not isinstance(username, str) or not username:
            raise AuthenticationError("OAuth login could not be verified")
        scope = data.get("scope")
        with self._lock:
            if self._done.is_set():
                raise AuthenticationError("Login cancelled")
            _save_credentials({"refresh_token": refresh, "access_token": access,
                           "access_token_expiration": (datetime.now(timezone.utc) + timedelta(seconds=expires)).isoformat(),
                           "username": username, "scopes": scope.split() if isinstance(scope, str) else SCOPES}, self.account)
        return username

    def cancel(self):
        self.fail("login_cancelled", "Login was cancelled; no further credentials will be saved.")

    def fail(self, code, message):
        with self._lock:
            self._state = "error"
            self._error = {"code": code, "message": message}
            self._done.set()

    def wait(self):
        self._done.wait()
        if self._thread:
            self._thread.join(timeout=2)
        return self.status()


def login(*, account=None, force=False, no_launch_browser=False, timeout=300):
    """Reuse CLI-compatible credentials, otherwise sign in once."""
    if not force:
        try:
            context, _ = auth.resolve_auth(**({"account": account} if account else {}))
            return {"status": "authenticated", "account": account or accounts.selected(), "mode": context.mode, "username": context.username, "reused": True}
        except LoginRequired:
            pass
    flow = OAuthLogin(account=account or accounts.selected())
    result = flow.start(timeout=timeout, launch_browser=not no_launch_browser)
    if result.get("authorization_url"):
        import sys
        print("Complete Kaggle login in your browser. No API key is needed.\n" + result["authorization_url"],
              file=sys.stderr, flush=True)
    result = flow.wait()
    if result["status"] != "authenticated":
        raise AuthenticationError(result["error"]["message"])
    return result
