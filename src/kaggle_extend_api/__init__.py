"""Extended Kaggle API.

Interactive notebook sessions (edit + run, not "save & run all") on top of the
official Kaggle public API, with the live Jupyter server URL the session runs
behind. Authentication mirrors the kaggle CLI:

* ``KAGGLE_API_TOKEN`` environment variable (bearer token),
* ``~/.kaggle/credentials.json`` (OAuth, auto-refreshed),
* ``~/.kaggle/kaggle.json`` (classic username/key basic auth).

Example:
    >>> from kaggle_extend_api import KaggleSessionClient
    >>> client = KaggleSessionClient()
    >>> session = client.create_session("username/my-notebook", wait=True)
    >>> print(session.jupyter_url)
    >>> reply = session.tools.execute("print('hello')")
    >>> client.stop_session(session.session_id)
"""

from kaggle_extend_api.auth import AuthContext, resolve_auth
from kaggle_extend_api.client import KaggleSessionClient
from kaggle_extend_api.errors import (
    KaggleExtendError,
    AuthenticationError,
    SessionError,
    ToolError,
)
from kaggle_extend_api.session import KernelSession
from kaggle_extend_api.tools import JupyterTools, parse_channels_url
from kaggle_extend_api.agent import KaggleAgent
from kaggle_extend_api.oauth import login
from kaggle_extend_api.accounts import logout, list_accounts, use as use_account

__all__ = [
    "KaggleSessionClient",
    "KaggleAgent",
    "login",
    "logout",
    "list_accounts",
    "use_account",
    "KernelSession",
    "JupyterTools",
    "parse_channels_url",
    "AuthContext",
    "resolve_auth",
    "KaggleExtendError",
    "AuthenticationError",
    "SessionError",
    "ToolError",
]
