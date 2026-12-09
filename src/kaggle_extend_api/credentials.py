"""Refresh tokens on demand; preserve rotation and the actual source path.

Reload after acquiring a process lock so multiple MCP/CLI processes reuse the
latest rotated credentials rather than overwriting them with stale state.
"""
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from kagglesdk.kaggle_creds import KaggleCredentials
from kagglesdk.security.types.oauth_service import ExchangeOAuthTokenRequest
from kaggle_extend_api.errors import AuthenticationError, LoginRequired
from kaggle_extend_api.storage import atomic_json, file_lock


class RefreshCredentials(KaggleCredentials):
    @classmethod
    def load(cls, client, file_path):
        path = Path(file_path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("refresh_token"), str) or not data["refresh_token"]:
            return None
        result = cls(client=client)
        result.path = path
        result._reload(data)
        return result

    def _reload(self, data):
        self._refresh_token = data["refresh_token"]
        self._access_token = data.get("access_token") or ""
        self._username = data.get("username")
        self._scopes = data.get("scopes") or []
        try:
            expiration = datetime.fromisoformat(data.get("access_token_expiration") or "")
            self._access_token_expiration = expiration if expiration.tzinfo else expiration.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            self._access_token_expiration = None

    def _refresh_oauth(self):
        with requests.Session() as http:
            response = http.post("https://www.kaggle.com/api/v1/oauth2/token", data={
                "grant_type": "refresh_token", "refresh_token": self._refresh_token,
            }, timeout=(10, 30), allow_redirects=False)
            try:
                if response.status_code not in (404, 405):
                    payload = response.json()
                    if (response.status_code in (400, 401) and isinstance(payload, dict)
                            and payload.get("error") in ("invalid_grant", "invalid_token")):
                        raise LoginRequired("Kaggle refresh grant expired or was revoked; sign in to this account again")
                    response.raise_for_status()
                    return payload
            finally:
                response.close()
        request = ExchangeOAuthTokenRequest()
        request.grant_type = "refresh_token"
        request.refresh_token = self._refresh_token
        grant = self._client.security.oauth_client.exchange_oauth_token(request)
        return {"access_token": grant.access_token, "refresh_token": grant.refresh_token,
                "expires_in": grant.expires_in}

    def get_access_token(self, force=False):
        try:
            with file_lock(self.path):
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if self._username and data.get("username") != self._username:
                    raise LoginRequired("Account identity changed; reconnect with the intended account")
                self._reload(data)
                now = datetime.now(timezone.utc)
                expiry = self._access_token_expiration
                if not force and self._access_token and expiry and expiry > now + timedelta(minutes=5):
                    return self._access_token
                try:
                    payload = self._refresh_oauth()
                    token = payload.get("access_token")
                    seconds = payload.get("expires_in")
                    if not isinstance(token, str) or not token or isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
                        raise ValueError("Invalid refresh response")
                    rotated = payload.get("refresh_token") or self._refresh_token
                    if not isinstance(rotated, str):
                        raise ValueError("Invalid refresh token")
                    data.update(access_token=token, refresh_token=rotated,
                                access_token_expiration=(now + timedelta(seconds=seconds)).isoformat())
                    atomic_json(self.path, data)
                    self._reload(data)
                    return token
                except LoginRequired:
                    raise
                except (requests.RequestException, ValueError, TypeError, AttributeError):
                    # Temporary connectivity problems should not force login.
                    if not force and self._access_token and expiry and expiry > datetime.now(timezone.utc) + timedelta(seconds=30):
                        return self._access_token
                    raise AuthenticationError("Kaggle token refresh is temporarily unavailable; retry when connectivity recovers. Credentials were kept; no new login is needed.") from None
        except FileNotFoundError:
            raise LoginRequired("This account was logged out; sign in again") from None
        except (OSError, ValueError, KeyError, TypeError):
            raise AuthenticationError("Cannot read or update OAuth credentials; check local file access. No browser login was started.") from None

    def refresh_access_token(self):
        return self.get_access_token(force=True)
