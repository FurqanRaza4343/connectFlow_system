"""The only way the tools reach ConnectFlow: HTTP calls to the dashboard API on the private network, each carrying a short signed note (the "assertion") that says which user,
workspace and grant the call is for. The agent's own token is NEVER passed on (no token passthrough); the api re-checks the grant, the scopes and the allow-list on every call."""
import time
from typing import Any

import httpx
import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp.exceptions import ToolError

from .config import Config


class ConnectFlowApi:
    def __init__(self) -> None:
        self.cfg: Config | None = None
        self.client: httpx.AsyncClient | None = None

    def configure(self, cfg: Config, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self.client = client or httpx.AsyncClient(base_url=cfg.api_url, timeout=httpx.Timeout(60.0, connect=5.0))

    def _assertion(self, claims: dict[str, Any]) -> str:
        assert self.cfg is not None
        now = int(time.time())
        return jwt.encode({"iss": "cf-mcp", "aud": "cf-api", "sub": claims["sub"], "tid": claims["tid"], "gid": claims["gid"], "cid": claims.get("cid", ""), "scp": claims.get("scp", ""), "iat": now, "exp": now + 120},
                          self.cfg.assertion_secret, algorithm="HS256")

    async def call(self, method: str, path: str, *, tool: str, json: Any = None, params: dict[str, Any] | None = None) -> Any:
        at = get_access_token()
        if at is None or not at.claims or self.client is None:
            raise ToolError("You are not signed in to ConnectFlow. The user must connect the app again.")
        headers = {"X-Agent-Assertion": self._assertion(at.claims), "X-Agent-Tool": tool, "Accept": "application/json"}
        try:
            r = await self.client.request(method, path, json=json, params={k: v for k, v in (params or {}).items() if v not in (None, "")}, headers=headers)
        except httpx.TimeoutException:
            raise ToolError("ConnectFlow took too long to answer. Try again in a moment (if it was a long job, check its status instead of repeating it).")
        except httpx.HTTPError:
            raise ToolError("ConnectFlow could not be reached right now. Try again in a minute.")
        if r.status_code >= 400:
            raise ToolError(_message(r))
        if r.status_code == 204 or not r.content:
            return {"ok": True}
        try:
            return r.json()
        except ValueError:
            raise ToolError("ConnectFlow sent an answer that could not be read.")

    async def get_bytes(self, path: str, *, tool: str) -> tuple[bytes, str]:
        """A file the api returns as it is (a picture): (bytes, content type). Same checks as every other call."""
        at = get_access_token()
        if at is None or not at.claims or self.client is None:
            raise ToolError("You are not signed in to ConnectFlow. The user must connect the app again.")
        try:
            r = await self.client.get(path, headers={"X-Agent-Assertion": self._assertion(at.claims), "X-Agent-Tool": tool})
        except httpx.TimeoutException:
            raise ToolError("ConnectFlow took too long to answer. Try again in a moment.")
        except httpx.HTTPError:
            raise ToolError("ConnectFlow could not be reached right now. Try again in a minute.")
        if r.status_code >= 400:
            raise ToolError(_message(r))
        return r.content, r.headers.get("content-type", "").split(";")[0].strip().lower()

    async def get(self, path: str, *, tool: str, params: dict[str, Any] | None = None) -> Any:
        return await self.call("GET", path, tool=tool, params=params)

    async def post(self, path: str, *, tool: str, json: Any = None) -> Any:
        return await self.call("POST", path, tool=tool, json=json)

    async def patch(self, path: str, *, tool: str, json: Any = None) -> Any:
        return await self.call("PATCH", path, tool=tool, json=json)


def _message(r: httpx.Response) -> str:
    """A short sentence the model can act on (never a stack trace or a raw payload)."""
    try:
        d = r.json().get("detail")
    except (ValueError, AttributeError):
        d = None
    if isinstance(d, dict):
        d = d.get("message") or d.get("detail") or d.get("error")
    if isinstance(d, list):
        d = "; ".join(str(x.get("msg", x)) if isinstance(x, dict) else str(x) for x in d[:4])
    text = str(d or "").strip()[:400]
    s = r.status_code
    if s == 401:
        return "This connection to ConnectFlow expired or was revoked. The user must connect the app again."
    if s == 402:
        return (text or "This needs a higher plan.") + " (cf_get_plan shows the plans; cf_start_upgrade starts an upgrade.)"
    if s == 404:
        return text or "That item was not found (check the id)."
    if s == 423:
        return text or "AI agents are paused in this workspace. The owner can resume them in Settings."
    if s == 429:
        return text or "Too many requests. Wait a minute and try again."
    if s >= 500:
        return "ConnectFlow had a problem handling this. Try again in a minute."
    return text or f"ConnectFlow refused this request ({s})."


api = ConnectFlowApi()
