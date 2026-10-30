"""Credential resolution that mirrors the kaggle CLI.

Resolution order (first hit wins), matching kagglesdk / kaggle CLI behaviour:

1. ``api_token`` passed explicitly to :class:`KaggleSessionClient`.
2. ``KAGGLE_API_TOKEN`` environment variable (bearer token).
3. ``~/.kaggle/credentials.json`` — OAuth credentials written by
   ``kaggle auth login`` (the new CLI). The access token is refreshed
   transparently from the refresh token and persisted back to the file.
4. ``~/.kaggle/kaggle.json`` — classic ``{"username", "key"}`` basic auth.
"""

import os
import json
from dataclasses import dataclass, field
from typing import Optional

from kagglesdk.kaggle_client import KaggleClient
from kagglesdk.kaggle_creds import KaggleCredentials

from kaggle_extend_api.errors import AuthenticationError

DEFAULT_CREDENTIALS_FILE = "~/.kaggle/credentials.json"
DEFAULT_KAGGLE_JSON = "~/.kaggle/kaggle.json"


@dataclass
class AuthContext:
    """Describes how authentication was resolved for this process."""

    mode: str  # "api-token" | "oauth" | "basic"
    username: Optional[str] = None
    credentials: Optional[KaggleCredentials] = None  # oauth, keeps refresh state
    api_token: Optional[str] = field(default=None, repr=False)

    def get_access_token(self) -> Optional[str]:
        """Return a live bearer token, refreshing it first when needed."""
        if self.credentials is not None:
            token = self.credentials.get_access_token()
            if token:
                return token
        return self.api_token


def resolve_auth(
    api_token: Optional[str] = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    verbose: bool = False,
) -> tuple:
    """Resolve credentials kaggle-CLI style.

    Returns ``(auth, client_factory_kwargs)`` where ``client_factory_kwargs``
    are ready to be passed to :class:`kagglesdk.kaggle_client.KaggleClient`.
    Raises :class:`AuthenticationError` when nothing usable is found.
    """

    def bearer(token: str) -> tuple:
        return AuthContext(mode="api-token", api_token=token), {"api_token": token, "verbose": verbose}

    if api_token:
        return bearer(api_token)

    env_token = os.environ.get("KAGGLE_API_TOKEN")
    if env_token:
        return bearer(env_token)

    if username and password:
        return AuthContext(mode="basic", username=username), {
            "username": username, "password": password, "verbose": verbose,
        }

    # OAuth credentials.json from `kaggle auth login` (new CLI).
    credentials_path = os.path.expanduser(DEFAULT_CREDENTIALS_FILE)
    if os.path.exists(credentials_path):
        # A bootstrap client is needed only to run the refresh call itself.
        bootstrap = KaggleClient(verbose=False)
        try:
            creds = KaggleCredentials.load(bootstrap, credentials_path)
        except (OSError, ValueError, TypeError, AttributeError):
            # The SDK assumes the decoded credentials JSON is an object.
            creds = None
    else:
        creds = None
    if creds is not None:
        token = None
        try:
            token = creds.get_access_token()  # refreshes + saves when expired
        except Exception:  # noqa: BLE001 - fall through to other auth modes
            token = None
        if token:
            return (
                AuthContext(mode="oauth", username=creds.get_username(), credentials=creds),
                {"api_token": token, "verbose": verbose},
            )

    # Classic kaggle.json (basic auth) or explicit username/password.
    kaggle_json = os.path.expanduser(DEFAULT_KAGGLE_JSON)
    if os.path.exists(kaggle_json):
        try:
            with open(kaggle_json, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("username") and data.get("key"):
                return AuthContext(mode="basic", username=data["username"]), {
                    "username": data["username"], "password": data["key"], "verbose": verbose,
                }
        except (OSError, ValueError):
            pass

    raise AuthenticationError(
        "No Kaggle credentials found. Provide KAGGLE_API_TOKEN, run `kaggle auth login` "
        "(writes ~/.kaggle/credentials.json), or place ~/.kaggle/kaggle.json "
        "(username/key)."
    )
