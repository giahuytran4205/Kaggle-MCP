"""Default MCP: nine small tools, stateful sessions and bounded task replies."""

import json
import os
import threading
from functools import wraps
from typing import Any, Dict, Literal, Optional

from mcp.types import CallToolResult, TextContent, ToolAnnotations
from kaggle_extend_api.agent import KaggleAgent, error_detail
from kaggle_extend_api.errors import AuthenticationError
from kaggle_extend_api.oauth import OAuthLogin
try:
    from mcp.server.mcpserver import MCPServer
except ModuleNotFoundError as exc:
    if exc.name != "mcp.server.mcpserver":
        raise
    from mcp.server.fastmcp import FastMCP as MCPServer


mcp = MCPServer("kaggle-extend-api", instructions=(
    "Use kaggle_open(slug) to discover/reuse a live session or create CPU compute if none exists. "
    "Then kaggle_run(code) and kaggle_files; the active session is remembered, no URL needed. "
    "For running tasks poll kaggle_job(id, wait=20), never repeat the original mutation. "
    "Output is bounded; follow next_offset through kaggle_job without executing again. "
    "Code errors have execution_status=error even when the transport job is done. "
    "Use kaggle_stop when finished to release compute. All paths are relative to /kaggle/working. "
    "Jobs live in this process. Session ids are cached outside the repo; open(slug) reconnects after restart. "
    "If discovery cannot confirm absence, request mode=create explicitly to allocate. "
    "Missing SDK credentials automatically start browser OAuth; poll kaggle_status until login completes, then retry the original call. "
    "kaggle_status(login=true) also starts/reuses login. No manual API key is needed. "
    "Account-wide discovery and persistence writes may require separate web authentication."
))
agent = KaggleAgent()
_login = None
_login_lock = threading.Lock()


def _start_login():
    global _login
    with _login_lock:
        if _login is None or _login.status()["status"] != "pending":
            _login = OAuthLogin()
        return _login.start()


def tool(*, read_only=False, destructive=False):
    def register(function):
        @wraps(function)
        def call(*args, **kwargs):
            try:
                # One compact JSON text block, avoiding the SDK's duplicated
                # pretty text + structuredContent result wrapper.
                return json.dumps(function(*args, **kwargs), ensure_ascii=False, separators=(",", ":"))
            except Exception as exc:
                if (isinstance(exc, AuthenticationError) and agent._client_value is None
                        and os.environ.get("KAGGLE_EXT_AUTO_LOGIN", "1") != "0"):
                    try:
                        login = _start_login()
                        detail = {"code": "authentication_pending", "message": "Sign in to Kaggle in the browser; no manual API key is required.",
                                  "login": login, "next_action": "Poll kaggle_status, then retry this call after login is authenticated. No compute was created or code executed."}
                    except Exception:
                        detail = error_detail(exc)
                else:
                    detail = error_detail(exc)
                return CallToolResult(isError=True, content=[TextContent(type="text", text=json.dumps(
                    detail, ensure_ascii=False, separators=(",", ":")))])
        return mcp.tool(structured_output=False,
                        annotations=ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive,
                                                    openWorldHint=True))(call)
    return register


@tool()
def kaggle_status(discover: bool = False, login: bool = False) -> Dict[str, Any]:
    """Show active/local sessions and pending login. login=true reuses credentials or starts browser OAuth; no manual key. Poll this tool after consent, then retry the original call. discover=true lists account sessions via API; no compute."""
    login_result = None
    if login:
        from kaggle_extend_api.auth import resolve_auth
        try:
            context, _ = resolve_auth()
            login_result = {"status": "authenticated", "mode": context.mode, "username": context.username, "reused": True}
        except AuthenticationError:
            login_result = _start_login()
    elif _login is not None:
        login_result = _login.status()
    pending = login_result and login_result["status"] == "pending"
    result = agent.status(discover=discover and not pending)
    if login_result:
        result["login"] = login_result
    return result


@tool(read_only=True)
def kaggle_notebooks(search: Optional[str] = None, user: Optional[str] = None, page: int = 1, limit: int = 10) -> Dict[str, Any]:
    """Find existing notebooks. No search/user lists yours; returns compact refs for open(slug)."""
    return agent.notebooks(search, user, page, limit)


@tool(destructive=True)
def kaggle_settings(slug: Optional[str] = None,
                    persistence: Optional[Literal["none", "files", "variables", "variables_and_files"]] = None,
                    quota: bool = False) -> Dict[str, Any]:
    """Read native persistence for active notebook or slug; quota=true also reads GPU/TPU usage. Supply persistence to change and verify it. Disabling persistence may discard saved state. Web write auth may require one-time CLI setup; never opens a browser from MCP."""
    return agent.settings(slug=slug, persistence=persistence, quota=quota)


@tool()
def kaggle_open(slug: Optional[str] = None, session_id: Optional[int] = None, accelerator: str = "cpu",
                internet: bool = False, persistence: Optional[Literal["none", "files", "variables", "variables_and_files"]] = None,
                mode: Literal["auto", "connect", "create"] = "auto", wait: float = 2) -> Dict[str, Any]:
    """Fetch Jupyter URL internally and remember active session; no URL input/output. auto discovers latest session, creates CPU if closed/absent; connect never creates; create explicitly allocates. Or reconnect by session_id. Poll returned job. Options apply only to creation; omit persistence to preserve."""
    return agent.open(slug, session_id=session_id, accelerator=accelerator, internet=internet, persistence=persistence, mode=mode, wait=wait)


@tool(destructive=True)
def kaggle_run(code: str, session: Optional[str] = None, timeout: float = 300, wait: float = 2) -> Dict[str, Any]:
    """Run Python once in active session (or sN). Returns compact output or job id; poll job, never resubmit. timeout is execution deadline; wait=0..20 controls tool response. Variables persist between calls."""
    return agent.run(code, session=session, timeout=timeout, wait=wait)


@tool(read_only=True)
def kaggle_job(id: str, wait: float = 2, offset: int = 0, max_chars: int = 6000) -> Dict[str, Any]:
    """Wait/read existing task; no re-execution. wait=0..20, max_chars=1..20000. Use next_offset to read more output. Completed results retained for 64 jobs; running output is available after completion."""
    return agent.job(id, wait=wait, offset=offset, max_chars=max_chars)


@tool(destructive=True)
def kaggle_files(action: Literal["list", "read", "write", "upload", "download", "delete"] = "list", path: str = "/",
                 local: Optional[str] = None, text: Optional[str] = None, session: Optional[str] = None,
                 offset: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
    """Session files, paths relative to /kaggle/working. list/read paginate (default 50 items/6000 chars); read text <=2MB. write takes text; upload/download need absolute local path; delete removes remote path. Writes return acknowledgments only."""
    return agent.files(action, path, local=local, text=text, session=session, offset=offset, limit=limit)


@tool(destructive=True)
def kaggle_notebook(action: Literal["list", "read", "append", "replace", "delete"], path: str,
                    index: Optional[int] = None, source: Optional[str] = None, cell_type: Literal["code", "markdown"] = "code",
                    session: Optional[str] = None, offset: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
    """Edit session .ipynb cells without full JSON. read/replace/delete need zero-based index; append/replace need source. list/read paginate (default 50 cells/6000 chars); editing does not execute cells or Save Version."""
    return agent.notebook(action, path, index=index, source=source, cell_type=cell_type, session=session, offset=offset, limit=limit)


@tool(destructive=True)
def kaggle_stop(session: Optional[str] = None) -> Dict[str, Any]:
    """Stop active session (or sN) and release compute. Can cancel running code. Repeated stop is harmless."""
    return agent.stop(session=session)


def serve():
    mcp.run()


if __name__ == "__main__":
    serve()
