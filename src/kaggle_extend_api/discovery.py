"""Read-only notebook/session metadata with SDK auth only. No cookie fallback."""
import requests
from kaggle_extend_api.errors import AuthenticationError, SessionError


class DiscoveryMixin:
    def _web_rpc(self, method, payload):
        self._refresh_auth()
        http = self._sdk.http_client()
        if http._session is None:
            http._init_session()
        return self._post_web_rpc(http._session, method, payload)

    @staticmethod
    def _post_web_rpc(http, method, payload):
        if method not in ("GetKernel", "ListKernelSessions"):
            raise ValueError("Only read-only session discovery is supported; persistence control was removed")
        response = None
        try:
            response = http.post("https://www.kaggle.com/api/i/kernels.KernelsService/" + method,
                                 json=payload, timeout=(10, 30), allow_redirects=False)
            if response.status_code in (401, 403):
                raise AuthenticationError("Session discovery is unavailable with current SDK authorization; connect by saved session id or explicitly create a new session")
            if response.status_code != 200:
                raise SessionError(f"Session discovery failed (HTTP {response.status_code})")
            result = response.json()
            if not isinstance(result, dict) or result.get("error"):
                raise SessionError("Invalid session discovery response")
            if method == "ListKernelSessions" and not result.get("sessions"):
                identity = http.post("https://www.kaggle.com/api/i/users.UsersService/GetCurrentUser", json={}, timeout=(10, 30), allow_redirects=False)
                try:
                    user = identity.json() if identity.status_code == 200 else {}
                    if not isinstance(user, dict) or not str(user.get("id")).isdigit() or int(user["id"]) <= 0:
                        raise AuthenticationError("Anonymous empty discovery response; account-wide discovery cannot be confirmed")
                finally:
                    identity.close()
            return result
        except (requests.RequestException, ValueError) as exc:
            raise SessionError("Session discovery failed; check connectivity") from exc
        finally:
            if response is not None:
                response.close()
