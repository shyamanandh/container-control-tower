"""The ONLY way the UI talks to the system: HTTP calls to the API (httpx).

The UI never imports the database, core, agent or ml packages (a test enforces this).
"""

from __future__ import annotations

import os

import httpx

DEFAULT_URL = "http://127.0.0.1:8000"


class ApiUnreachable(Exception):
    """The API did not answer (not started, wrong address, or it timed out)."""


class ApiError(Exception):
    """The API answered with an error. `message` is the API's own message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"the API returned status {response.status_code}"
    detail = body.get("detail") if isinstance(body, dict) else None
    problems = body.get("problems") if isinstance(body, dict) else None
    if problems:
        return "; ".join(f"{p.get('where', '?')}: {p.get('message', '')}" for p in problems)
    return detail if isinstance(detail, str) else f"the API returned status {response.status_code}"


class ApiClient:
    def __init__(self, base_url: str | None = None, timeout: float = 30.0, transport=None):
        self.base_url = (base_url or os.environ.get("CCT_API_URL") or DEFAULT_URL).rstrip("/")
        self._http = httpx.Client(base_url=self.base_url, timeout=timeout, transport=transport)

    def _call(self, method: str, path: str, **kw):
        try:
            response = self._http.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ApiUnreachable(f"{type(exc).__name__}") from None
        if response.status_code >= 400:
            raise ApiError(response.status_code, error_message(response))
        return response.json()

    # ------------------------------------------------------------ reads
    def meta(self) -> dict:
        return self._call("GET", "/meta")

    def issues(self, **params) -> dict:
        return self._call("GET", "/issues", params=_clean(params))

    def risk(self, **params) -> dict:
        return self._call("GET", "/risk", params=_clean(params))

    def approvals(self, **params) -> dict:
        return self._call("GET", "/approvals", params=_clean(params))

    def approval(self, draft_id: int) -> dict:
        return self._call("GET", f"/approvals/{int(draft_id)}")

    # ------------------------------------------------------------ writes
    def submit_email(self, email: str) -> dict:
        return self._call("POST", "/agent/email", json={"email": email})

    def submit_risk_alert(self, container_no: str) -> dict:
        return self._call("POST", "/agent/risk-alert", json={"container_no": container_no})

    def decide(self, draft_id: int, decision: str, note: str = "",
               edited_text: str | None = None) -> dict:
        body = {"decision": decision, "reviewer_note": note or None, "edited_text": edited_text}
        return self._call("POST", f"/approvals/{int(draft_id)}", json=body)

    def upload(self, files: list[tuple[str, bytes]], replace: bool = False) -> dict:
        """Returns the per-file report. A refused upload (409/413/422) still has one."""
        try:
            response = self._http.post(
                "/files/upload", params={"replace": str(bool(replace)).lower()},
                files=[("files", (name, data, "text/plain")) for name, data in files])
        except httpx.HTTPError as exc:
            raise ApiUnreachable(f"{type(exc).__name__}") from None
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and "results" in body:
            return body
        raise ApiError(response.status_code, error_message(response))


def _clean(params: dict) -> dict:
    return {k: v for k, v in params.items() if v not in (None, "", [])}
