"""Native notebook persistence through Kaggle's web RPC (not in kagglesdk)."""

import json
import os
from http.cookiejar import MozillaCookieJar
from pathlib import Path
from urllib.parse import unquote

import requests

from kaggle_extend_api.errors import AuthenticationError, SessionError
from kaggle_extend_api.web_auth import configured_cookie_file

PERSISTENCE_MODES = {
    "none": "PERSISTENCE_MODE_NONE",
    "files": "PERSISTENCE_MODE_FILES",
    "variables": "PERSISTENCE_MODE_VARS",
    "variables_and_files": "PERSISTENCE_MODE_FILES_AND_VARS",
}


def normalize_persistence(value):
    """Accept CLI names, editor labels and Kaggle wire enums."""
    if isinstance(value, str):
        key = value.strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {wire.lower(): name for name, wire in PERSISTENCE_MODES.items()}
        aliases.update({"vars": "variables", "filesandvars": "variables_and_files",
                        "files_and_vars": "variables_and_files", "both": "variables_and_files"})
        key = aliases.get(key, key)
        if key in PERSISTENCE_MODES:
            return key
    raise ValueError("persistence must be none, files, variables, or variables_and_files")


def _kaggle_domain(domain):
    return isinstance(domain, str) and (domain.lstrip(".") == "kaggle.com"
                                       or domain.lstrip(".").endswith(".kaggle.com"))


def load_web_cookies(path):
    """Load an external Netscape/JSON cookie export; never write credentials."""
    session = requests.Session()
    try:
        raw = Path(path).read_text(encoding="utf-8-sig")
        if raw.lstrip().startswith(("[", "{")):
            data = json.loads(raw)
            cookies = data.get("cookies") if isinstance(data, dict) else data
            if not isinstance(cookies, list):
                raise ValueError()
            for cookie in cookies:
                if not isinstance(cookie, dict):
                    raise ValueError()
                domain = cookie.get("domain", "")
                if not _kaggle_domain(domain):
                    continue
                name, value = cookie.get("name"), cookie.get("value")
                if not isinstance(name, str) or not name or not isinstance(value, str):
                    raise ValueError()
                expires = cookie.get("expirationDate", cookie.get("expires"))
                session.cookies.set(name, value, domain=domain,
                                    path=cookie.get("path", "/"), secure=bool(cookie.get("secure", True)),
                                    expires=int(expires) if expires is not None and expires > 0 else None)
        else:
            jar = MozillaCookieJar(str(path))
            jar.load(ignore_discard=True, ignore_expires=True)
            for cookie in jar:
                # Some browser exporters use 0 for session-only cookies.
                if cookie.expires == 0:
                    cookie.expires = None
                if _kaggle_domain(cookie.domain):
                    session.cookies.set_cookie(cookie)
        session.cookies.clear_expired_cookies()
        if not session.cookies:
            raise ValueError()
    except (OSError, ValueError, TypeError, KeyError):
        session.close()
        raise AuthenticationError("Cannot load Kaggle web cookies: use an unexpired Netscape or JSON export outside the project") from None
    return session


class PersistenceMixin:
    def _web_rpc(self, method, payload):
        from kaggle_extend_api.browser_auth import browser_sessions, auth_failure

        automatic = getattr(self, "_auto_web_auth", True)
        explicit = getattr(self, "_web_auth_explicit", self._web_session is not None or bool(self._web_cookies_file))
        cookie_file = self._web_cookies_file
        if self._web_session is None and not cookie_file:
            cookie_file = configured_cookie_file()
            explicit = bool(os.environ.get("KAGGLE_WEB_COOKIES_FILE"))
        if self._web_session is None and cookie_file:
            try:
                self._web_session = load_web_cookies(cookie_file)
                self._web_auth_source = "explicit" if explicit else "saved"
                self._web_auth_explicit = explicit
            except AuthenticationError:
                if explicit or not automatic:
                    raise
        if self._web_session is not None:
            try:
                return self._post_web_rpc(self._web_session, method, payload)
            except AuthenticationError:
                if explicit or not automatic:
                    raise
                self._web_session.close()
                self._web_session = None
        self._refresh_auth()
        sdk_http = self._sdk.http_client()
        if sdk_http._session is None:
            sdk_http._init_session()
        try:
            result = self._post_web_rpc(sdk_http._session, method, payload)
            self._web_auth_source = "sdk"
            return result
        except AuthenticationError:
            if not automatic:
                raise
        failures = []
        for candidate, source in browser_sessions(getattr(self, "_web_browser", "auto"), failures=failures):
            try:
                result = self._post_web_rpc(candidate, method, payload)
            except AuthenticationError:
                candidate.close()
                failures.append({"source": source, "reason": "web_auth_rejected"})
                continue
            except Exception:
                candidate.close()
                raise
            self._web_session = candidate
            self._web_auth_source = source
            self._web_auth_explicit = False
            self._web_auth_failures = failures
            return result
        self._web_auth_failures = failures
        raise auth_failure(failures)

    @staticmethod
    def _post_web_rpc(http, method, payload):
        headers = {"Accept": "application/json", "Origin": "https://www.kaggle.com",
                   "Referer": "https://www.kaggle.com/"}
        for cookie in http.cookies:
            if cookie.name == "XSRF-TOKEN" and _kaggle_domain(cookie.domain):
                headers["X-XSRF-TOKEN"] = unquote(cookie.value)
        response = None
        try:
            response = http.post("https://www.kaggle.com/api/i/kernels.KernelsService/" + method,
                                 json=payload, headers=headers, timeout=(10, 30), allow_redirects=False)
            if response.status_code in (401, 403):
                raise AuthenticationError(
                    "Kaggle persistence requires a signed-in web session for this operation. "
                    "API token/OAuth is insufficient; supply web_session or an external cookie file "
                    "via web_cookies_file / KAGGLE_WEB_COOKIES_FILE, or run kaggle-ext auth web-configure. "
                    "No notebook browser tab or running compute session is required.")
            if response.status_code != 200:
                raise SessionError(f"Kaggle {method} failed (HTTP {response.status_code})")
            result = response.json()
            if not isinstance(result, dict) or result.get("error"):
                raise SessionError(f"Kaggle {method} returned an invalid or error response")
            if method == "ListKernelSessions" and not result.get("sessions"):
                # Kaggle returns 200 + empty sessions even to anonymous users.
                # Verify identity before interpreting emptiness as no compute.
                identity = http.post("https://www.kaggle.com/api/i/users.UsersService/GetCurrentUser",
                                     json={}, headers=headers, timeout=(10, 30), allow_redirects=False)
                try:
                    user = identity.json() if identity.status_code == 200 else {}
                    user_id = user.get("id") if isinstance(user, dict) else None
                    if not str(user_id).isdigit() or int(user_id) <= 0:
                        raise AuthenticationError("Account session discovery requires a signed-in web identity; an anonymous empty response is not a session list")
                finally:
                    identity.close()
            return result
        except (requests.RequestException, ValueError) as exc:
            raise SessionError(f"Kaggle {method} request failed; check web authentication and connectivity") from exc
        finally:
            if response is not None:
                response.close()

    def get_persistence(self, slug):
        """Read native persistence. Private notebooks may require web cookies."""
        slug = self._normalize_slug(slug)
        owner, name = slug.split("/", 1)
        metadata = self.raw("kernels.kernels_api_client", "get_kernel",
                            {"user_name": owner, "kernel_slug": name}).get("metadata", {})
        kernel_id = metadata.get("id")
        if not isinstance(kernel_id, int) or kernel_id <= 0:
            raise SessionError("GetKernel did not return a valid notebook id")
        data = self._web_rpc("GetKernel", {"kernelId": kernel_id})
        if str(data.get("id")) != str(kernel_id):
            raise SessionError("GetKernel returned a different notebook id")
        try:
            mode = normalize_persistence(data.get("persistence"))
        except ValueError as exc:
            raise SessionError("GetKernel returned an unknown persistence mode") from exc
        return {"slug": slug, "kernel_id": kernel_id, "persistence": mode}

    def set_persistence(self, slug, persistence):
        """Set and verify native mode before stopping/creating a session.

        An already matching mode needs no write. Changing the mode requires
        web authentication; disabling it can discard Kaggle's saved state.
        """
        mode = normalize_persistence(persistence)
        current = self.get_persistence(slug)
        if current["persistence"] == mode:
            return {**current, "changed": False}
        self._web_rpc("UpdateKernelPersistence", {"kernelId": current["kernel_id"],
                                                 "persistence": PERSISTENCE_MODES[mode]})
        updated = self.get_persistence(current["slug"])
        if updated["persistence"] != mode:
            raise SessionError("Kaggle did not apply the requested persistence mode")
        return {**updated, "changed": True}

    def check_persistence_auth(self, slug):
        """Verify write authentication with an unchanged-mode HTTP request.

        No notebook page or compute session is opened. Unlike set_persistence's
        unchanged-mode shortcut, this actually checks permission to write.
        """
        current = self.get_persistence(slug)
        self._web_rpc("UpdateKernelPersistence", {"kernelId": current["kernel_id"],
                                                 "persistence": PERSISTENCE_MODES[current["persistence"]]})
        verified = self.get_persistence(current["slug"])
        if verified["persistence"] != current["persistence"]:
            raise SessionError("Persistence mode changed during authentication verification")
        return {**verified, "write_authenticated": True}
