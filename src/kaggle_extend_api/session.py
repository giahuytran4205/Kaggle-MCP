"""KernelSession: a Kaggle interactive notebook session."""

import time
from typing import Any, Dict, Optional

from kaggle_extend_api.errors import SessionError

PENDING = "pending"
READY = "ready"
ERROR = "error"


class KernelSession:
    """State of one interactive session created via CreateKernelSession.

    Attributes:
        session_id: Kaggle kernel session id (used for stop/logs).
        operation_name: Long-running operation name to poll for readiness.
        slug: ``username/kernel-slug`` the session runs.
        options: Options the session was created with.
        jupyter_url: Signed proxy base URL of the live Jupyter server
            (``https://.../k/<id>/<jwt>/proxy``) once ready. Full jupyter
            REST/websocket API hangs off this URL and needs no extra auth.
        tokenized_url: Same server as a ``?token=`` URL (browser-friendly).
        state: ``pending`` | ``ready`` | ``error``.
        error: Error message when ``state == error``.
    """

    def __init__(
        self,
        session_id: int,
        operation_name: str,
        slug: str,
        options: Optional[Dict[str, Any]] = None,
    ):
        self.session_id = session_id
        self.operation_name = operation_name
        self.slug = slug
        self.options = options or {}
        self.jupyter_url: Optional[str] = None
        self.tokenized_url: Optional[str] = None
        self.state = PENDING
        self.error: Optional[str] = None
        self._tools = None

    # -- population -----------------------------------------------------

    def mark_ready(self, jupyter_url: str, tokenized_url: Optional[str] = None) -> None:
        self.jupyter_url = jupyter_url
        self.tokenized_url = tokenized_url
        self.state = READY
        self.error = None

    def mark_error(self, message: str) -> None:
        self.error = message
        self.state = ERROR

    # -- derived --------------------------------------------------------

    @property
    def username(self) -> str:
        return self.slug.split("/", 1)[0]

    @property
    def kernel_slug(self) -> str:
        return self.slug.split("/", 1)[1] if "/" in self.slug else self.slug

    @property
    def tools(self):
        """JupyterTools bound to this session's server (requires state == ready)."""
        if self.state != READY or not self.jupyter_url:
            raise SessionError(
                f"Session {self.session_id} is not ready (state={self.state}); "
                "call wait() / client.wait_session() first."
            )
        if self._tools is None:
            from kaggle_extend_api.tools import JupyterTools

            self._tools = JupyterTools(self.jupyter_url)
        return self._tools

    def wait(self, client, timeout: float = 600.0, poll_interval: float = 3.0) -> "KernelSession":
        """Poll the create operation until the server URL is available."""
        return client.wait_session(self, timeout=timeout, poll_interval=poll_interval)

    def stop(self, client) -> None:
        """Stop (cancel) this session."""
        client.stop_session(self.session_id)

    # -- serialization ----------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "operation_name": self.operation_name,
            "slug": self.slug,
            "state": self.state,
            "jupyter_url": self.jupyter_url,
            "tokenized_url": self.tokenized_url,
            "options": self.options,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "KernelSession":
        session = cls(
            session_id=int(data["session_id"]),
            operation_name=data["operation_name"],
            slug=data["slug"],
            options=data.get("options") or {},
        )
        session.jupyter_url = data.get("jupyter_url")
        session.tokenized_url = data.get("tokenized_url")
        session.state = data.get("state") or PENDING
        session.error = data.get("error")
        return session

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"KernelSession(id={self.session_id}, slug={self.slug!r}, "
            f"state={self.state})"
        )


def parse_operation(operation_dict: Dict[str, Any]) -> tuple:
    """Extract ``(kernel_session_id, operation_name)`` from a create response."""
    metadata = operation_dict.get("metadata") or {}
    session_id = metadata.get("kernelSessionId") or metadata.get("kernel_session_id")
    if not session_id:
        raise SessionError(
            "CreateKernelSession response has no kernelSessionId: "
            f"{operation_dict!r}"
        )
    return int(session_id), operation_dict.get("name", "")


def operation_result(operation_dict: Dict[str, Any]) -> tuple:
    """Return ``(jupyter_url, tokenized_url)`` for a done operation, or raise."""
    error = operation_dict.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise SessionError(f"Session failed to start: {message}")
    response = operation_dict.get("response") or {}
    jupyter_url = response.get("jupyterUrl") or response.get("jupyter_url")
    if not jupyter_url:
        raise SessionError(f"Operation done but no jupyterUrl in response: {operation_dict!r}")
    tokenized = response.get("tokenizedJupyterUrl") or response.get("tokenized_jupyter_url")
    return jupyter_url, tokenized
