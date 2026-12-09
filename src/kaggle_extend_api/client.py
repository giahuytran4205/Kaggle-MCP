"""KaggleSessionClient: interactive session lifecycle on the official Kaggle API.

Backed by ``kagglesdk`` (the same SDK the kaggle CLI uses), so wire format,
hosts, and authentication behave exactly like the CLI.
Session discovery may read editor metadata with SDK authorization; it never
opens a browser or reads cookies. Persistence control is not supported.
"""

import json
import inspect
import importlib
import pkgutil
import time
import requests
from typing import Any, Dict, Iterator, Optional, get_type_hints

from kagglesdk.kaggle_client import KaggleClient
from kagglesdk.kaggle_object import KaggleObject
from kagglesdk.kernels.types.kernels_api_service import (
    ApiCancelKernelSessionRequest,
    ApiCreateKernelSessionRequest,
    ApiGetAcceleratorQuotaStatisticsRequest,
    ApiGetKernelSessionStatusRequest,
    ApiGetKernelSessionLogsStreamRequest,
)
from kagglesdk.common.types.operations_service import GetOperationRequest

from kaggle_extend_api.accelerators import canonical_machine_shape
from kaggle_extend_api.auth import AuthContext, resolve_auth
from kaggle_extend_api.errors import AuthenticationError, SessionDiscoveryUnavailable, SessionError
from kaggle_extend_api.discovery import DiscoveryMixin
from kaggle_extend_api.notebook_config import NotebookConfigMixin
from kaggle_extend_api.session import (
    KernelSession,
    operation_result,
    parse_operation,
)

LOG_STREAM_END_SENTINEL = "END_OF_LOG"


def _sse_payloads(response):
    """Read complete UTF-8 SSE events promptly, including CRLF and multiline data."""
    chars, data = [], []
    skip_lf = False
    first_line = True
    # A large iter_lines chunk can hold a small log until the socket times out.
    for chunk in response.iter_content(chunk_size=1, decode_unicode=True):
        for char in chunk:
            if skip_lf and char == "\n":
                skip_lf = False
                continue
            skip_lf = False
            if char not in "\r\n":
                chars.append(char)
                continue
            skip_lf = char == "\r"
            line = "".join(chars)
            chars.clear()
            if first_line:
                line = line.lstrip("\ufeff")
                first_line = False
            if not line:
                if data:
                    yield "\n".join(data)
                    data.clear()
            elif not line.startswith(":"):
                field, _, value = line.partition(":")
                if field == "data":
                    data.append(value[1:] if value.startswith(" ") else value)
    # An event without its terminating empty line is incomplete.


def _iter_request_classes():
    """Yield every KaggleObject request type in kagglesdk."""
    import kagglesdk

    seen = set()
    for module_info in pkgutil.walk_packages(kagglesdk.__path__, prefix="kagglesdk."):
        if ".types." not in module_info.name:
            continue
        try:
            module = importlib.import_module(module_info.name)
        except Exception:  # noqa: BLE001 - optional modules may fail import
            continue
        for attr in vars(module).values():
            if (
                inspect.isclass(attr)
                and issubclass(attr, KaggleObject)
                and attr is not KaggleObject
                and attr.__module__ == module_info.name
                and attr.__name__.endswith("Request")
                and attr.__name__ not in seen
            ):
                seen.add(attr.__name__)
                yield attr


_REQUEST_CLASS_CACHE: Dict[str, type] = {}


def _request_json(cls: type, args: Dict[str, Any]) -> Dict[str, Any]:
    """Translate snake_case fields, including nested SDK objects, to wire JSON."""
    fields = {f.field_name: f for f in cls._fields}
    result = {}
    for key, value in args.items():
        if key not in fields:
            raise SessionError(f"{cls.__name__} has no field {key!r}")
        field = fields[key]
        nested = field.field_type
        if inspect.isclass(nested) and issubclass(nested, KaggleObject):
            if isinstance(value, dict):
                value = _request_json(nested, value)
            elif isinstance(value, list):
                value = [_request_json(nested, item) if isinstance(item, dict) else item for item in value]
        result[field.json_name] = value
    return result


def _find_request_class(method_name: str) -> Optional[type]:
    """Find the kagglesdk request class for a service method name.

    ``list_kernels`` -> ``ApiListKernelsRequest`` or ``ListKernelsRequest``.
    """
    if not _REQUEST_CLASS_CACHE:
        for cls in _iter_request_classes():
            _REQUEST_CLASS_CACHE.setdefault(cls.__name__, cls)
    camel = "".join(part.capitalize() for part in method_name.split("_"))
    return _REQUEST_CLASS_CACHE.get(f"Api{camel}Request") or _REQUEST_CLASS_CACHE.get(
        f"{camel}Request"
    )

class KaggleSessionClient(DiscoveryMixin, NotebookConfigMixin):
    """Client for Kaggle interactive notebook sessions.

    Auth resolution mirrors the kaggle CLI: explicit token argument,
    ``KAGGLE_API_TOKEN``, ``~/.kaggle/credentials.json`` (OAuth, auto-refreshed),
    then ``~/.kaggle/kaggle.json`` (basic).
    """

    def __init__(
        self,
        api_token: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        verbose: bool = False,
        *,
        account: Optional[str] = None,
    ):
        from kaggle_extend_api import accounts
        self.account = accounts.account_name(account or accounts.selected())
        self.auth, kwargs = resolve_auth(
            api_token=api_token, username=username, password=password, verbose=verbose, account=self.account
        )
        self._sdk = KaggleClient(**kwargs)
        self._kernels = self._sdk.kernels.kernels_api_client
        self._operations = self._sdk.common.operations_client

    def _refresh_auth(self, force=False) -> None:
        if self.auth.credentials is None:
            return
        try:
            token = self.auth.credentials.get_access_token(force=True) if force else self.auth.get_access_token()
        except Exception as exc:
            from kaggle_extend_api.errors import AuthenticationError
            if isinstance(exc, AuthenticationError):
                raise
            raise AuthenticationError("Cannot refresh Kaggle credentials; retry without deleting the saved grant") from None
        http = self._sdk.http_client()
        if token and token != http._api_token:
            self._sdk.api_token = token
            http._api_token = token
            http._signed_in = None
            if http._session is not None:
                http._try_fill_auth()

    def _auth_call(self, function, *args):
        self._refresh_auth()
        try:
            return function(*args)
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 401 or self.auth.credentials is None:
                raise
            exc.response.close()
            self._refresh_auth(force=True)
            return function(*args)  # One retry only after explicit HTTP 401 rejection.

    # ------------------------------------------------------------------
    # session lifecycle
    # ------------------------------------------------------------------

    def active_sessions(self, slug: Optional[str] = None) -> list:
        """Discover account sessions through the editor's read-only list RPC.

        This differs from get_kernel_session_status (latest batch run). No
        notebook, compute, or browser is opened. Only SDK authorization is used;
        an unavailable account list never triggers cookie/browser discovery.
        """
        kernel_id = None
        if slug is not None:
            owner, name = self._normalize_slug(slug).split("/", 1)
            kernel_id = self.raw("kernels.kernels_api_client", "get_kernel",
                                 {"user_name": owner, "kernel_slug": name}).get("metadata", {}).get("id")
            if not isinstance(kernel_id, int) or kernel_id <= 0:
                raise SessionError("Notebook metadata did not return a valid id")
        response = self._web_rpc("ListKernelSessions", {})
        rows = response.get("sessions", [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise SessionError("ListKernelSessions returned an invalid sessions list")
        return [row for row in rows if kernel_id is None or str(row.get("kernelId")) == str(kernel_id)]

    def find_session(self, slug: str, *, timeout: float = 600) -> Optional[KernelSession]:
        """Resolve the notebook's latest interactive operation without creation.

        Prefer the persisted SDK session id, then the authenticated account
        list. GetKernel.mostRecentRunId is only a fallback candidate; a closed
        candidate is not evidence that no other interactive session exists.
        """
        slug = self._normalize_slug(slug)
        from kaggle_extend_api.session_cache import lookup
        cached_id = lookup(slug, account=getattr(self.auth, "username", None) or getattr(self, "account", "default"))
        if cached_id:
            request = GetOperationRequest()
            request.name = f"operations/create-kernel-session/{cached_id}"
            try:
                self._refresh_auth()
                cached = self._auth_call(self._operations.get_operation, request).to_dict()
            except Exception as exc:
                if isinstance(exc, AuthenticationError):
                    raise
                raise SessionError("Cannot inspect cached session; reconnect by session id or check authentication before retrying") from exc
            if not cached.get("error"):
                return self.connect_session(cached_id, slug=slug, timeout=timeout)
        owner, name = slug.split("/", 1)
        metadata = self.raw("kernels.kernels_api_client", "get_kernel",
                            {"user_name": owner, "kernel_slug": name}).get("metadata", {})
        kernel_id = metadata.get("id")
        if not isinstance(kernel_id, int) or kernel_id <= 0:
            raise SessionError("Notebook metadata did not return a valid id")
        try:
            active = self.active_sessions()
        except SessionDiscoveryUnavailable:
            active = None
        if active is not None:
            matches = [row for row in active if str(row.get("kernelId")) == str(kernel_id)
                       and "batch" not in str(row.get("type", "")).lower()]
            if len(matches) > 1:
                raise SessionError("Multiple interactive sessions match; choose a session id from active_sessions")
            if not matches:
                return None
            run_id = matches[0].get("kernelRunId")
        else:
            notebook = self._web_rpc("GetKernel", {"kernelId": kernel_id})
            run_id = notebook.get("mostRecentRunId")
        if not run_id:
            if active is None:
                raise SessionDiscoveryUnavailable("Kaggle did not return a discoverable session for this notebook")
            raise SessionError("The matching interactive session did not include a run id")
        if not str(run_id).isdigit() or int(run_id) <= 0:
            raise SessionError("GetKernel returned an invalid mostRecentRunId")
        request = GetOperationRequest()
        request.name = f"operations/create-kernel-session/{run_id}"
        try:
            self._refresh_auth()
            operation = self._auth_call(self._operations.get_operation, request).to_dict()
        except Exception as exc:
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError("Cannot resolve latest notebook operation; use connect_session with a known session id") from exc
        error = operation.get("error") or {}
        if operation.get("done") and error:
            if error.get("code") == 1 and "clos" in error.get("message", "").lower():
                if active is None:
                    raise SessionDiscoveryUnavailable("Latest known session is closed and account-wide discovery is unavailable")
                return None
            raise SessionError("Latest operation failed; inspect it before creating new compute")
        session = KernelSession(int(run_id), request.name, slug)
        if operation.get("done"):
            url, tokenized = operation_result(operation)
            session.mark_ready(url, tokenized)
            return session
        return self.wait_session(session, timeout=timeout)

    def connect_session(self, session_id: int, *, slug: str = "", timeout: float = 600) -> KernelSession:
        """Resolve an existing session's signed Jupyter URL without creating one."""
        if isinstance(session_id, bool) or not isinstance(session_id, int) or session_id <= 0:
            raise ValueError("session_id must be a positive integer")
        session = KernelSession(session_id, f"operations/create-kernel-session/{session_id}",
                                self._normalize_slug(slug) if slug else "")
        return self.wait_session(session, timeout=timeout)

    def create_session(
        self,
        slug: str,
        *,
        kernel_type: str = "notebook",
        language: str = "python",
        accelerator: Optional[str] = None,
        machine_shape: Optional[str] = None,
        docker_image: Optional[str] = None,
        enable_internet: bool = False,
        wait: bool = True,
        timeout: float = 600.0,
        poll_interval: float = 3.0,
    ) -> KernelSession:
        """Create an interactive (editable) session for a kernel and wait for
        its Jupyter server.

        Args:
            slug: ``username/kernel-slug`` (or bare slug when the client knows
                the username from credentials).
            kernel_type: ``notebook`` or ``script``.
            language: ``python`` or ``r``.
            accelerator: friendly alias (``t4``, ``p100``, ``tpu``, ``a100``,
                ``h100``, ``l4``...) or a raw Kaggle machine-shape name.
            machine_shape: raw Kaggle machine shape (mutually exclusive with
                ``accelerator``).
            docker_image: pinned Kaggle docker image (optional).
            enable_internet: allow internet access in the session.
            wait: block until the session server is ready.
            timeout / poll_interval: control waiting.

        Returns:
            :class:`KernelSession` with ``jupyter_url`` set when ``wait``.
        """
        slug = self._normalize_slug(slug)
        shape = canonical_machine_shape(accelerator=accelerator, machine_shape=machine_shape)

        request = ApiCreateKernelSessionRequest()
        request.slug = slug
        request.kernel_type = kernel_type
        request.language = language
        if docker_image:
            request.docker_image = docker_image
        if shape:
            request.machine_shape = shape
        request.enable_internet = bool(enable_internet)

        options = {
            "kernel_type": kernel_type,
            "language": language,
            "machine_shape": shape,
            "docker_image": docker_image,
            "enable_internet": bool(enable_internet),
        }
        try:
            self._refresh_auth()
            operation = self._auth_call(self._kernels.create_kernel_session, request)
            op_dict = operation.to_dict()
        except Exception as exc:  # noqa: BLE001 - surface server errors uniformly
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"CreateKernelSession failed for {slug}: {exc}") from exc

        session_id, operation_name = parse_operation(op_dict)
        session = KernelSession(
            session_id=session_id,
            operation_name=operation_name,
            slug=slug,
            options=options,
        )
        from kaggle_extend_api.session_cache import remember
        session.options["session_id_cached"] = remember(slug, session_id, account=self.auth.username or self.account)
        if wait:
            session = self.wait_session(session, timeout=timeout, poll_interval=poll_interval)
        return session

    def wait_session(
        self,
        session: KernelSession,
        *,
        operation_name: Optional[str] = None,
        timeout: float = 600.0,
        poll_interval: float = 3.0,
    ) -> KernelSession:
        """Poll the create operation until the Jupyter URL is available."""
        name = operation_name or session.operation_name
        if not name or timeout <= 0 or poll_interval <= 0:
            raise SessionError("operation_name, positive timeout and poll_interval are required")
        # Completed operations can omit creation metadata. The create operation
        # name carries the session id, including when resumed by CLI/MCP.
        prefix = "operations/create-kernel-session/"
        if not session.session_id and name.startswith(prefix):
            identifier = name[len(prefix):]
            if identifier.isdigit():
                session.session_id = int(identifier)
        deadline = time.monotonic() + timeout
        request = GetOperationRequest()
        request.name = name

        while True:
            try:
                self._refresh_auth()
                operation = self._auth_call(self._operations.get_operation, request).to_dict()
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, AuthenticationError):
                    raise
                # The operation record may not be readable for a few seconds
                # after creation (transient 404); keep polling until deadline.
                if "404" in str(exc) and time.monotonic() < deadline:
                    time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))
                    continue
                raise SessionError(f"GetOperation({name}) failed: {exc}") from exc

            metadata = operation.get("metadata") or {}
            session_id = metadata.get("kernelSessionId") or metadata.get("kernel_session_id")
            if session_id:
                session.session_id = int(session_id)
            if operation.get("done"):
                try:
                    jupyter_url, tokenized = operation_result(operation)
                except SessionError as exc:
                    session.mark_error(str(exc))
                    raise
                session.mark_ready(jupyter_url, tokenized)
                return session

            if time.monotonic() >= deadline:
                raise SessionError(
                    f"Session {session.session_id} not ready after {timeout:.0f}s "
                    f"(operation {name}). Re-poll later with wait_session()."
                )
            time.sleep(min(poll_interval, max(0, deadline - time.monotonic())))

    def stop_session(self, session_id: int) -> Dict[str, Any]:
        """Stop (cancel) an interactive session."""
        request = ApiCancelKernelSessionRequest()
        request.kernel_session_id = int(session_id)
        try:
            self._refresh_auth()
            response = self._auth_call(self._kernels.cancel_kernel_session, request)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"CancelKernelSession({session_id}) failed: {exc}") from exc
        result = {"session_id": int(session_id), "error_message": response.error_message}
        if response.error_message:
            raise SessionError(f"Stop failed: {response.error_message}")
        return result

    def session_status(self, user_name: str, kernel_slug: str) -> Dict[str, Any]:
        """Status of the kernel's latest run (``queued/running/complete/...``)."""
        request = ApiGetKernelSessionStatusRequest()
        request.user_name = user_name
        request.kernel_slug = kernel_slug
        try:
            self._refresh_auth()
            response = self._auth_call(self._kernels.get_kernel_session_status, request)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"GetKernelSessionStatus failed: {exc}") from exc
        status = response.status
        return {
            "status": status.name.lower() if hasattr(status, "name") else str(status),
            "failure_message": response.failure_message or None,
        }

    def quota(self) -> Dict[str, Any]:
        """Weekly GPU/TPU accelerator quota."""
        try:
            self._refresh_auth()
            response = self._auth_call(self._kernels.get_accelerator_quota_statistics,
                                       ApiGetAcceleratorQuotaStatisticsRequest())
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"GetAcceleratorQuotaStatistics failed: {exc}") from exc

        def quota_dict(q) -> Optional[Dict[str, Any]]:
            if q is None:
                return None
            return {
                "time_used": str(q.time_used),
                "time_reserved": str(q.time_reserved),
                "total_time_allowed": str(q.total_time_allowed),
                "has_ever_run": q.has_ever_run,
            }

        return {
            "quota_refresh_time": str(response.quota_refresh_time) if response.quota_refresh_time else None,
            "gpu": quota_dict(response.gpu_quota),
            "tpu": quota_dict(response.tpu_quota),
        }

    def logs_stream(self, slug: Optional[str] = None, *, session_id: Optional[int] = None,
                    version: Optional[int] = None, wait_for_logs_url_seconds: int = 60,
                    timeout: float = 320.0) -> Iterator[Dict[str, Any]]:
        """Stream execution logs for a kernel's session.

        While the session runs the midtier proxies the upstream SSE feed
        (``text/event-stream``, JSON ``{stream_name, time, data}`` events,
        terminated by the ``END_OF_LOG`` sentinel); once it has finished it
        returns the persisted log blob instead. Events are yielded uniformly
        either way.
        """
        if timeout <= 0:
            raise SessionError("Log timeout must be positive")
        if isinstance(slug, int) and session_id is None:
            session_id, slug = slug, None
        if (slug is None) == (session_id is None):
            raise SessionError("Provide exactly one of slug or session_id for logs")
        params = {}
        if session_id is not None:
            if session_id <= 0:
                raise SessionError("session_id must be positive")
            log_request = ApiGetKernelSessionLogsStreamRequest()
            log_request.kernel_session_id = session_id
            log_request.wait_for_logs_url_seconds = wait_for_logs_url_seconds
        else:
            slug = self._normalize_slug(slug)
            owner, kernel_slug = slug.split("/", 1)
            path = f"/v1/kernels/logs/stream/{owner}/{kernel_slug}"
            if version:
                params["versionLabel"] = f"VERSION_{version}"
        target = slug or str(session_id)

        self._refresh_auth()
        http_client = self._sdk.http_client()
        if http_client._session is None:  # kagglesdk initializes lazily
            http_client._init_session()
        session = http_client._session
        headers = dict(session.headers)
        headers["Accept"] = "text/event-stream, */*"
        headers.pop("Content-Type", None)
        try:
            if session_id is not None:
                # Use the SDK's RPC binding. Its response decoder attempts JSON
                # on an empty application/json log body, so stream directly.
                prepared = http_client._prepare_request(
                    "kernels.KernelsApiService", "GetKernelSessionLogsStream", log_request
                )
                prepared.headers["Accept"] = headers["Accept"]
                settings = session.merge_environment_settings(prepared.url, {}, True, None, None)
                response = session.send(prepared, timeout=(min(10, timeout), timeout), **settings)
            else:
                url = f"{http_client._endpoint}{path}"
                response = session.get(url, headers=headers, params=params or None, stream=True, timeout=(min(10, timeout), timeout))
        except Exception as exc:
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"Logs stream for {target} failed: {exc}") from exc
        if response.status_code >= 400:
            try:
                body = response.text[:300]
            except requests.RequestException as exc:
                body = f"(could not read error body: {exc})"
            finally:
                response.close()
            raise SessionError(f"Logs stream for {target} failed: {response.status_code} {body}")

        try:
            content_type = (response.headers.get("Content-Type") or "").lower()
            if content_type.startswith("text/event-stream"):
                response.encoding = "utf-8"
                for payload in _sse_payloads(response):
                    if payload == LOG_STREAM_END_SENTINEL:
                        return
                    try:
                        event = json.loads(payload)
                    except json.JSONDecodeError:
                        event = {"data": payload}
                    if event == LOG_STREAM_END_SENTINEL:
                        return
                    yield event if isinstance(event, dict) else {"data": event}
            else:  # completed session: persisted JSON blob of events
                try:
                    events = json.loads(response.text)
                except (json.JSONDecodeError, ValueError):
                    events = [{"data": line} for line in response.text.splitlines() if line]
                for event in (events if isinstance(events, list) else [events]):
                    if isinstance(event, dict):
                        yield event
        except requests.RequestException as exc:
            raise SessionError(f"Logs stream for {target} failed: {exc}") from exc
        finally:
            response.close()

    # ------------------------------------------------------------------
    # generic passthrough: every kagglesdk service/method
    # ------------------------------------------------------------------

    def raw(self, service_path: str, method: str, args: Optional[Dict[str, Any]] = None,
            download_to: Optional[str] = None):
        """Call ANY kagglesdk service method.

        Args:
            service_path: dotted attribute path below ``KaggleClient``, e.g.
                ``kernels.kernels_api_client``, ``datasets.dataset_api_client``,
                ``models.model_api_client``, ``users.account_client``...
            method: method name, e.g. ``list_kernels``.
            args: dict of request fields (snake_case), e.g. ``{"user": "janedoe"}``.
            download_to: for download methods returning a streamed response,
                write the body to this file instead of returning JSON.

        Returns the response as plain JSON-able data (``to_dict()``).
        """
        if args is not None and not isinstance(args, dict):
            raise SessionError("args must be a JSON object of request fields")
        if not service_path or not method or any(part.startswith("_") for part in service_path.split(".")) or method.startswith("_"):
            raise SessionError("A public service path and method are required")
        obj = self._sdk
        for part in service_path.strip(".").split("."):
            try:
                obj = getattr(obj, part)
            except AttributeError:
                raise SessionError(
                    f"Unknown service path {service_path!r} (failed at {part!r})"
                ) from None
        fn = getattr(obj, method, None)
        if not callable(fn):
            raise SessionError(f"{service_path} has no method {method!r}")

        request_cls = get_type_hints(fn).get("request") or _find_request_class(method)
        request = None
        if request_cls is not None:
            try:
                request = request_cls.from_dict(_request_json(request_cls, args or {}))
            except (TypeError, ValueError, KeyError) as exc:
                raise SessionError(f"Invalid fields for {request_cls.__name__}: {exc}") from exc
        elif args:
            raise SessionError(
                f"No request class found for {method!r}; cannot apply fields {list(args)}"
            )

        self._refresh_auth()
        try:
            result = self._auth_call(fn, request) if request is not None else self._auth_call(fn)
        except Exception as exc:
            if isinstance(exc, AuthenticationError):
                raise
            raise SessionError(f"{service_path}.{method} failed: {exc}") from exc
        if hasattr(result, "to_dict"):
            return result.to_dict()
        if hasattr(result, "iter_content"):  # FileDownload / streamed response
            try:
                if download_to:
                    with open(download_to, "wb") as fh:
                        for chunk in result.iter_content(chunk_size=1 << 16):
                            fh.write(chunk)
                    return {"downloaded": download_to}
                return {
                    "status_code": result.status_code,
                    "content_type": result.headers.get("Content-Type"),
                    "note": "streamed response; pass download_to=<file> to save",
                }
            finally:
                result.close()
        return result

    def raw_services(self) -> Dict[str, list]:
        """Enumerate every kagglesdk service client and its callable methods."""
        services: Dict[str, list] = {}

        for group_name, group in vars(self._sdk).items():
            if group_name.startswith("_") or not hasattr(group, "__dict__"):
                continue
            for client_name, client in vars(group).items():
                if client_name.startswith("_") or not hasattr(client, "__dict__"):
                    continue
                methods = [
                    m for m in dir(client)
                    if not m.startswith("_") and callable(getattr(client, m))
                ]
                if methods:
                    services[f"{group_name}.{client_name}"] = sorted(methods)

        return services

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _normalize_slug(self, slug: str) -> str:
        slug = slug.strip().strip("/")
        if not slug or ("/" in slug and (len(slug.split("/")) != 2 or not all(slug.split("/")))):
            raise SessionError("Slug must be 'username/kernel-slug' or a nonempty bare slug")
        if "/" in slug:
            return slug
        username = self.auth.username or self._username_from_token()
        if not username:
            raise SessionError(
                f"Slug {slug!r} has no username and none could be derived from "
                "credentials. Use 'username/kernel-slug'."
            )
        return f"{username}/{slug}"

    def _username_from_token(self) -> Optional[str]:
        token = self.auth.get_access_token()
        if not token:
            return None
        # JWT access tokens from kaggle auth carry the username; introspect
        # cheaply by decoding the payload without verification.
        import base64

        try:
            payload = token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(payload))
            return (
                data.get("unique_name")
                or data.get("preferred_username")
                or data.get("sub")
                or data.get("name")
            )
        except Exception:  # noqa: BLE001 - best-effort only
            return None
