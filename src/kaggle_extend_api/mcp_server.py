"""Compact account-aware MCP with named sessions/jobs and live log cursors."""
import json
import os
from functools import wraps
from typing import Any, Dict, Literal, Optional
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from kaggle_extend_api.agent import error_detail
from kaggle_extend_api.errors import LoginRequired
from kaggle_extend_api.runtime import AccountRuntime
from kaggle_extend_api import accounts, journal
import inspect
try:
    from mcp.server.mcpserver import MCPServer
except ModuleNotFoundError as exc:
    if exc.name != "mcp.server.mcpserver":
        raise
    from mcp.server.fastmcp import FastMCP as MCPServer

mcp = MCPServer("kaggle-extend-api", instructions=(
    "Use kaggle_accounts to list/login/use/logout accounts. OAuth refreshes automatically; "
    "access-token expiry needs no new consent. Missing/revoked refresh grants need login. "
    "Use kaggle_notebook_config to create notebooks or attach competitions. Use kaggle_open then kaggle_run. "
    "Use kaggle_shell for independent Bash commands even while kaggle_run is busy. "
    "Use kaggle_transfer for large files. Every operation accepts account "
    "and/or session/job selectors. Handles embed account; explicit selectors never change identity. "
    "Read kaggle_job(id,action=logs,offset=cursor,wait=20) DURING execution. trace shows timestamps, "
    "kernel/message IDs and events. No log files need syncing. action=list finds jobs; interrupt targets a job kernel. "
    "Never resubmit code to read logs. Code errors have execution_status=error. "
    "URLs stay internal. kaggle_stop releases compute. Paths are relative to /kaggle/working. "
    "Session IDs are cached per account; bounded job/log history lives in this MCP process only."
))
runtime = AccountRuntime()


def tool(*, read_only=False, destructive=False):
    def register(function):
        signature = inspect.signature(function)
        @wraps(function)
        def call(*args, **kwargs):
            event = journal.start(function.__name__, signature.bind_partial(*args, **kwargs).arguments, runtime)
            try:
                result = function(*args, **kwargs)
                journal.finish(event, result)
                return json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            except Exception as exc:
                detail = error_detail(exc)
                if isinstance(exc, LoginRequired) and os.environ.get("KAGGLE_EXT_AUTO_LOGIN", "1") != "0" and function.__name__ != "kaggle_accounts":
                    try:
                        name = runtime.target(kwargs.get("account"), kwargs.get("session"), kwargs.get("job") or (kwargs.get("id") if function.__name__ == "kaggle_job" else None))
                        login = runtime.login(name)
                        detail = {"code": "authentication_pending", "account": name, "login": login,
                                  "message": "Complete browser OAuth, poll kaggle_accounts(action='status'), then retry. No operation was automatically resubmitted."}
                    except Exception:
                        pass
                journal.finish(event, detail, failed=True)
                return CallToolResult(isError=True, content=[TextContent(type="text", text=json.dumps(detail, ensure_ascii=False, separators=(",", ":")))])
        return mcp.tool(structured_output=False, annotations=ToolAnnotations(
            readOnlyHint=read_only, destructiveHint=destructive, openWorldHint=True))(call)
    return register


@tool(destructive=True)
def kaggle_accounts(action: Literal["list", "login", "status", "use", "logout"] = "list", account: Optional[str] = None,
                    force: bool = False, launch_browser: bool = True) -> Dict[str, Any]:
    """Manage named accounts. login(account='research') saves OAuth separately; default shares Kaggle CLI login. use changes default only. logout removes local login/cancels pending consent, leaves compute running. status polls login. No tokens in replies."""
    if action == "list":
        return accounts.list_accounts()
    if action == "login":
        return runtime.login(account, force=force, launch_browser=launch_browser)
    if action == "use":
        return accounts.use(runtime.target(account))
    if action == "logout":
        return runtime.logout(account)
    name = runtime.target(account)
    flow = runtime.logins.get(name)
    if flow and flow.status()["status"] in ("pending", "error"):
        return flow.status()
    from kaggle_extend_api.auth import resolve_auth
    try:
        context, _ = resolve_auth(account=name)
        return {"account": name, "status": "authenticated", "username": context.username}
    except LoginRequired:
        return {"account": name, "status": "logged_out"}


@tool(read_only=True)
def kaggle_status(account: Optional[str] = None, session: Optional[str] = None, job: Optional[str] = None,
                  discover: bool = False) -> Dict[str, Any]:
    """Named sessions/jobs/login progress; select account, session or job. discover queries remote API (no cookies/compute). Local status works after logout."""
    return runtime.status(account, session, job, discover)


@tool(read_only=True)
def kaggle_notebooks(search: Optional[str] = None, user: Optional[str] = None, page: int = 1, limit: int = 10,
                     account: Optional[str] = None) -> Dict[str, Any]:
    """Find notebooks for selected account; defaults to its own refs."""
    return runtime.agent(account).notebooks(search, user, page, limit)


@tool(destructive=True)
def kaggle_notebook_config(action: Literal["get", "create", "update"], slug: str,
                           title: Optional[str] = None, source_path: Optional[str] = None,
                           competitions: Optional[list[str]] = None, accelerator: Optional[str] = None,
                           internet: Optional[bool] = None, account: Optional[str] = None) -> Dict[str, Any]:
    """Read saved notebook settings, create a private Python notebook, or add competition inputs by Quick Save. source_path is a local .ipynb; updates preserve existing attachments. Rules are accepted on Kaggle.com. Use the returned slug to open a fresh session."""
    return runtime.agent(account).notebook_config(
        action, slug, title=title, source_path=source_path, competitions=competitions,
        accelerator=accelerator, internet=internet,
    )


@tool(read_only=True)
def kaggle_quota(account: Optional[str] = None, session: Optional[str] = None, job: Optional[str] = None) -> Dict[str, Any]:
    """Read GPU/TPU quota for selected account or session/job owner; no persistence control."""
    return runtime.agent(account, session, job).quota()


@tool()
def kaggle_open(slug: Optional[str] = None, session_id: Optional[int] = None, name: Optional[str] = None,
                account: Optional[str] = None, accelerator: str = "cpu", internet: bool = False,
                mode: Literal["auto", "connect", "create"] = "auto", wait: float = 2,
                strict_accelerator: bool = False, require_competitions: Optional[list[str]] = None) -> Dict[str, Any]:
    """Open an existing notebook session or allocate one. auto reuses; connect never allocates; create explicitly allocates. strict_accelerator checks actual hardware; require_competitions checks mounted slugs. A failed requirement stops only compute allocated by this call. Poll the returned job."""
    return runtime.agent(account).open(
        slug, session_id=session_id, name=name, accelerator=accelerator, internet=internet,
        mode=mode, wait=wait, strict_accelerator=strict_accelerator, require_competitions=require_competitions,
    )


@tool(destructive=True)
def kaggle_shell(command: str, session: Optional[str] = None, job: Optional[str] = None,
                 account: Optional[str] = None, timeout: int = 30) -> Dict[str, Any]:
    """Run Bash in /kaggle/working even during training, e.g. nvidia-smi. Separate temporary kernel, same files and GPU. No persistent shell state. Timeout 1–300s, combined output capped at 64 KiB."""
    return runtime.agent(account, session, job).shell(command, session=session, job=job, timeout=timeout)


@tool(destructive=True)
def kaggle_run(code: str, name: Optional[str] = None, session: Optional[str] = None, job: Optional[str] = None,
               account: Optional[str] = None, timeout: float = 300, wait: float = 2) -> Dict[str, Any]:
    """Run ONCE. name describes job (e.g. train-epoch); default derives from Python operation without argument literals. session or previous job selects target/account. Read live output with kaggle_job using cursor. timeout is execution deadline; wait=0..20 bounds tool wait."""
    return runtime.agent(account, session, job).run(code, name=name, session=session, job=job, timeout=timeout, wait=wait)


@tool(destructive=True)
def kaggle_job(id: Optional[str] = None, action: Literal["logs", "trace", "list", "interrupt"] = "logs",
               account: Optional[str] = None, session: Optional[str] = None, wait: float = 2,
               offset: int = 0, max_chars: int = 6000, limit: int = 50) -> Dict[str, Any]:
    """Live logs (no file sync): use cursor as offset; wait returns on output/completion. trace adds timing/kernel/message/events; list filters account/session; interrupt targets job's kernel (affects shared-kernel work). Latest 1M chars/256 events, 64 jobs/process. Flush prints/use python -u to avoid Python buffering."""
    return runtime.agent(account, session, id, local=action != "interrupt").job(id, action=action, session=session, wait=wait, offset=offset, max_chars=max_chars, limit=limit)


@tool(destructive=True)
def kaggle_transfer(direction: Literal["upload", "download"], path: str, local: str,
                    relay: Optional[str] = None, session: Optional[str] = None, job: Optional[str] = None,
                    account: Optional[str] = None, timeout: float = 900, wait: float = 2) -> Dict[str, Any]:
    """Transfer a file under /kaggle/working through Jupyter or an HTTPS relay. Jupyter uses chunked upload and binary download. relay is a local JSON path with presigned put_url and get_url. Relay requires Kaggle Internet. Poll the job for bytes and SHA-256."""
    return runtime.agent(account, session, job).transfer(
        direction, path, local, relay=relay, session=session, job=job, timeout=timeout, wait=wait,
    )


@tool(destructive=True)
def kaggle_files(action: Literal["list", "read", "write", "upload", "download", "delete"] = "list", path: str = "/",
                 local: Optional[str] = None, text: Optional[str] = None, session: Optional[str] = None,
                 job: Optional[str] = None, account: Optional[str] = None, offset: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
    """Select account/session/job then list/read/write/upload/download/delete. Relative to /kaggle/working. list/read pages default 50 items/6000 chars; read <=2MB. Upload/download require local path. Downloads stream binary files; uploads fall back to chunks on a size rejection. Use kaggle_transfer for background copy jobs. Reads allowed during jobs, mutations need idle."""
    return runtime.agent(account, session, job).files(action, path, local=local, text=text, session=session, job=job, offset=offset, limit=limit)


@tool(destructive=True)
def kaggle_notebook(action: Literal["list", "read", "append", "replace", "delete"], path: str,
                    index: Optional[int] = None, source: Optional[str] = None, cell_type: Literal["code", "markdown"] = "code",
                    session: Optional[str] = None, job: Optional[str] = None, account: Optional[str] = None,
                    offset: int = 0, limit: Optional[int] = None) -> Dict[str, Any]:
    """Read/edit notebook cells in selected account/session/job. Zero-based index; append/replace require source. Paged reads; writes do not execute or Save Version."""
    return runtime.agent(account, session, job).notebook(action, path, index=index, source=source,
                    cell_type=cell_type, session=session, job=job, offset=offset, limit=limit)


@tool(destructive=True)
def kaggle_stop(session: Optional[str] = None, job: Optional[str] = None, account: Optional[str] = None) -> Dict[str, Any]:
    """Stop selected session or job's containing session and release compute. Account inferred from handle. Stops entire session including code; repeat is harmless."""
    return runtime.agent(account, session, job).stop(session=session, job=job)


def serve():
    mcp.run()


if __name__ == "__main__":
    serve()
