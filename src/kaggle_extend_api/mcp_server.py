"""MCP (Model Context Protocol) server exposing the extended Kaggle API.

Run with ``kaggle-ext mcp`` — a stdio MCP server. Tools are stateless: they
return session ids / jupyter URLs that the caller passes back into later tool
calls (MCP clients manage state between calls).

Example client config (Claude Desktop / any MCP client)::

    {
      "mcpServers": {
        "kaggle": {
          "command": "kaggle-ext",
          "args": ["mcp"]
        }
      }
    }
"""

import json
from functools import wraps
from typing import Any, Dict, List, Optional

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError as MCPToolError
except ModuleNotFoundError as exc:
    if exc.name != "mcp.server.mcpserver":
        raise
    from mcp.server.fastmcp import FastMCP as MCPServer
    from mcp.server.fastmcp.exceptions import ToolError as MCPToolError

from kaggle_extend_api import (
    KaggleSessionClient,
    JupyterTools,
)
from kaggle_extend_api.errors import KaggleExtendError
mcp = MCPServer("kaggle-extend-api")


def _client() -> KaggleSessionClient:
    return KaggleSessionClient()


def _tools(url: str) -> JupyterTools:
    return JupyterTools(url)


def _tool():
    """Preserve expected API/input error details across MCP SDK versions."""
    def register(fn):
        @wraps(fn)
        def invoke(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (KaggleExtendError, ValueError, OSError, IndexError) as exc:
                raise MCPToolError(str(exc)) from exc
        return mcp.tool()(invoke)
    return register


# ----------------------------------------------------------------------
# auth
# ----------------------------------------------------------------------


@_tool()
def kaggle_whoami() -> Dict[str, Any]:
    """Resolved Kaggle auth mode and username (token/OAuth/basic)."""
    auth = _client().auth
    return {"mode": auth.mode, "username": auth.username}


# ----------------------------------------------------------------------
# session lifecycle
# ----------------------------------------------------------------------


@_tool()
def kaggle_session_create(
    slug: str,
    accelerator: Optional[str] = None,
    internet: bool = False,
    kernel_type: str = "notebook",
    language: str = "python",
    docker_image: Optional[str] = None,
    timeout: float = 600.0,
    wait: bool = True,
    persistence: Optional[str] = None,
) -> Dict[str, Any]:
    """Create an interactive Kaggle session. With wait=True, wait for its
    Jupyter server. With wait=False, return immediately and pass operation_name
    to kaggle_session_wait. Keep session_id and jupyter_url for later calls.

    Args:
        slug: username/kernel-slug of an existing notebook.
        accelerator: t4 | p100 | tpu | a100 | h100 | l4 | ... or raw shape.
        internet: enable internet in the session.
        kernel_type: notebook | script.
        language: python | r.
        docker_image: pin an environment image (optional).
        persistence: none | files | variables | variables_and_files; omit to preserve.
            Changing mode requires KAGGLE_WEB_COOKIES_FILE. Already matching modes need no write.
    """
    session = _client().create_session(
        slug,
        accelerator=accelerator,
        enable_internet=internet,
        kernel_type=kernel_type,
        language=language,
        docker_image=docker_image,
        wait=wait,
        timeout=timeout,
        persistence=persistence,
    )
    return session.to_dict()


@_tool()
def kaggle_persistence_get(slug: str) -> Dict[str, Any]:
    """Read native notebook persistence (private notebooks may need web cookies)."""
    return _client().get_persistence(slug)


@_tool()
def kaggle_persistence_set(slug: str, persistence: str) -> Dict[str, Any]:
    """Set native mode: none/files/variables/variables_and_files and verify.
    Changing requires KAGGLE_WEB_COOKIES_FILE; matching mode returns changed=false.
    Set before stopping. Disabling persistence can discard saved state.
    """
    return _client().set_persistence(slug, persistence)


@_tool()
def kaggle_session_wait(operation: str, timeout: float = 600.0) -> Dict[str, Any]:
    """Poll a create operation for readiness; returns jupyter_url when done."""
    from kaggle_extend_api.session import KernelSession

    client = _client()
    transient = KernelSession(session_id=0, operation_name=operation, slug="")
    client.wait_session(transient, operation_name=operation, timeout=timeout)
    return {"operation": operation, **transient.to_dict()}


@_tool()
def kaggle_session_stop(session_id: int) -> Dict[str, Any]:
    """Stop (cancel) an interactive session by id."""
    return _client().stop_session(session_id)


@_tool()
def kaggle_session_status(slug: str) -> Dict[str, Any]:
    """Latest run status of a kernel (queued/running/complete/error...)."""
    client = _client()
    user, kernel_slug = client._normalize_slug(slug).split("/", 1)
    return client.session_status(user, kernel_slug)


@_tool()
def kaggle_quota() -> Dict[str, Any]:
    """Weekly GPU/TPU quota usage."""
    return _client().quota()


@_tool()
def kaggle_logs(slug: Optional[str] = None, limit: int = 50,
                session_id: Optional[int] = None, timeout: float = 30.0,
                wait_for_logs_url_seconds: int = 5) -> List[Dict[str, Any]]:
    """Read up to limit log events by notebook slug or interactive session_id."""
    events = []
    if limit <= 0:
        return events
    if slug is not None and session_id is not None:
        raise ValueError("Provide exactly one of slug or session_id for logs")
    kwargs = {"timeout": timeout, "wait_for_logs_url_seconds": wait_for_logs_url_seconds}
    stream = _client().logs_stream(session_id=session_id, **kwargs) if session_id is not None else _client().logs_stream(slug, **kwargs)
    try:
        for event in stream:
            events.append(event)
            if len(events) >= limit:
                break
    finally:
        stream.close()
    return events


# ----------------------------------------------------------------------
# tools inside a live session (pass jupyter_url from session create)
# ----------------------------------------------------------------------


@_tool()
def kaggle_exec(url: str, code: str, timeout: float = 300.0) -> Dict[str, Any]:
    """Execute Python code in the session; returns status/stdout/outputs/error."""
    return _tools(url).execute(code, timeout=timeout)


@_tool()
def kaggle_kernels_list(url: str) -> List[Dict[str, Any]]:
    """List jupyter kernels alive in the session."""
    return _tools(url).list_kernels()


@_tool()
def kaggle_files_list(url: str, path: str = "/") -> List[Dict[str, Any]]:
    """List files in the session working dir (/kaggle/working)."""
    return _tools(url).list_files(path).get("content", [])


@_tool()
def kaggle_file_get(url: str, remote: str, local: str) -> Dict[str, str]:
    """Download a file from the session to the local machine."""
    return {"saved": _tools(url).get_file(remote, local)}


@_tool()
def kaggle_file_put(url: str, local: str, remote: Optional[str] = None) -> Dict[str, str]:
    """Upload a local file into the session working dir."""
    return {"saved": _tools(url).put_file(local, remote)}


@_tool()
def kaggle_file_delete(url: str, remote: str) -> Dict[str, str]:
    """Delete a file in the session working dir."""
    _tools(url).delete_file(remote)
    return {"deleted": remote}


# ----------------------------------------------------------------------
# notebook editing in session
# ----------------------------------------------------------------------


@_tool()
def kaggle_notebook_cells(url: str, path: str) -> List[Dict[str, Any]]:
    """List cells of a notebook in the session: [{index, type, first_line}]."""
    return _tools(url).list_cells(path)


@_tool()
def kaggle_notebook_get_cell(url: str, path: str, index: int) -> Dict[str, Any]:
    """Read one cell's source from a session notebook."""
    return {"index": index, "source": _tools(url).get_cell(path, index)}


@_tool()
def kaggle_notebook_append(url: str, path: str, code: str, cell_type: str = "code") -> Dict[str, Any]:
    """Append a cell to a notebook in the session (code or markdown)."""
    _tools(url).append_cell(path, code, cell_type=cell_type)
    return {"appended": cell_type, "source": code}


@_tool()
def kaggle_notebook_set_cell(url: str, path: str, index: int, code: str) -> Dict[str, Any]:
    """Replace a notebook cell's source in the session."""
    _tools(url).set_cell(path, index, code)
    return {"index": index, "source": code}


@_tool()
def kaggle_notebook_delete_cell(url: str, path: str, index: int) -> Dict[str, Any]:
    """Delete a cell from a notebook in the session."""
    _tools(url).delete_cell(path, index)
    return {"deleted": index}


@_tool()
def kaggle_notebook_get(url: str, path: str) -> Dict[str, Any]:
    """Read the full nbformat JSON of a notebook in the session."""
    return _tools(url).get_notebook(path)


@_tool()
def kaggle_notebook_save(url: str, path: str, notebook: Dict[str, Any]) -> Dict[str, Any]:
    """Write a full nbformat JSON back into the session."""
    _tools(url).save_notebook(notebook, path)
    return {"saved": path}


# ----------------------------------------------------------------------
# snapshot / restore (persistence workaround)
# ----------------------------------------------------------------------


@_tool()
def kaggle_snapshot(url: str, local_dir: str) -> Dict[str, Any]:
    """Download the whole session working dir to local_dir (file persistence)."""
    return {"files": _tools(url).snapshot(local_dir)}


@_tool()
def kaggle_restore(url: str, local_dir: str) -> Dict[str, Any]:
    """Upload local_dir files back into the session working dir."""
    return {"files": _tools(url).restore(local_dir)}


# ----------------------------------------------------------------------
# full kagglesdk passthrough
# ----------------------------------------------------------------------


@_tool()
def kaggle_raw(service_method: str, args_json: str = "{}") -> Any:
    """Call ANY kagglesdk service method.

    Args:
        service_method: "service.path.method_name", e.g.
            "kernels.kernels_api_client.list_kernels",
            "datasets.dataset_api_client.list_datasets",
            "competitions.competition_api_client.list_competitions",
            "models.model_api_client.list_models".
        args_json: JSON object of snake_case request fields, e.g. {"user": "janedoe"}.
    """
    service_path, _, method = service_method.rpartition(".")
    if not service_path:
        raise ValueError("service_method must be 'service.path.method'")
    return _client().raw(service_path, method, json.loads(args_json or "{}"))


@_tool()
def kaggle_raw_services() -> Dict[str, List[str]]:
    """Enumerate every kagglesdk service client and its methods (for discovery)."""
    return _client().raw_services()


def serve() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    serve()
