"""Errors for kaggle_extend_api."""


class KaggleExtendError(Exception):
    """Base error for all kaggle_extend_api failures."""


class AuthenticationError(KaggleExtendError):
    """No usable Kaggle credentials were found."""


class LoginRequired(AuthenticationError):
    """Missing/revoked refresh credentials; a new browser consent is needed."""


class SessionError(KaggleExtendError):
    """A kernel-session lifecycle call failed (create/stop/poll/quota/...)."""


class SessionDiscoveryUnavailable(SessionError):
    """Kaggle's editor did not provide an authenticated session listing."""


class ToolError(KaggleExtendError):
    """A Jupyter tool call against the live session server failed."""
