"""Checks the OAuth access token an agent sends (ES256 JWT issued by the ConnectFlow api). The public keys come from the api's JWKS; this service never holds a private key."""
import time
from typing import Any

import httpx
import jwt
from mcp.server.auth.provider import AccessToken

from .config import Config

JWKS_TTL = 600


class JwksVerifier:
    def __init__(self, cfg: Config, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self._client = client
        self._keys: dict[str, Any] = {}
        self._fetched = 0.0
        self._pat: dict[str, tuple[float, AccessToken]] = {}          # token -> (valid until, result): a few seconds, so a revoked token is dropped quickly

    async def _refresh(self) -> None:
        c = self._client or httpx.AsyncClient(timeout=5.0)
        try:
            r = await c.get(self.cfg.jwks_url)
            r.raise_for_status()
            self._keys = {k["kid"]: k for k in r.json().get("keys", []) if k.get("kid")}
            self._fetched = time.time()
        finally:
            if self._client is None:
                await c.aclose()

    async def _key_for(self, kid: str) -> Any | None:
        if kid not in self._keys or time.time() - self._fetched > JWKS_TTL:
            try:
                await self._refresh()
            except (httpx.HTTPError, ValueError):
                if kid not in self._keys:          # the api is unreachable and we do not know this key: refuse
                    return None
        jwk = self._keys.get(kid)
        return jwt.PyJWK(jwk).key if jwk else None

    async def _verify_pat(self, token: str) -> AccessToken | None:
        """An access token the owner made in Settings (cfa_...): the api says which grant it is (the secret never leaves the private network). The api re-checks the grant on every call anyway."""
        hit = self._pat.get(token)
        if hit and hit[0] > time.time():
            return hit[1]
        c = self._client or httpx.AsyncClient(timeout=5.0)
        try:
            r = await c.post(self.cfg.api_url + "/internal/agent-token", json={"token": token}, headers={"X-Agent-Secret": self.cfg.assertion_secret})
        except httpx.HTTPError:
            return None
        finally:
            if self._client is None:
                await c.aclose()
        if r.status_code != 200:
            return None
        d = r.json()
        at = AccessToken(token=token, client_id=str(d.get("cid", "")), scopes=str(d.get("scp", "")).split(), expires_at=int(d["exp"]), resource=self.cfg.resource_url, subject=str(d["sub"]),
                         claims={"sub": d["sub"], "tid": d["tid"], "gid": d["gid"], "cid": d.get("cid", ""), "scp": d.get("scp", "")})
        if len(self._pat) > 500:
            self._pat.clear()
        self._pat[token] = (time.time() + 20, at)
        return at

    async def verify_token(self, token: str) -> AccessToken | None:
        if token.startswith("cfa_"):
            return await self._verify_pat(token)
        try:
            kid = jwt.get_unverified_header(token).get("kid", "")
            key = await self._key_for(kid)
            if key is None:
                return None
            claims = jwt.decode(token, key, algorithms=["ES256"], audience=self.cfg.resource_url, issuer=self.cfg.public_url, options={"require": ["exp", "iat", "sub", "aud", "iss", "gid", "tid"]})
        except jwt.PyJWTError:
            return None
        return AccessToken(token=token, client_id=str(claims.get("cid", "")), scopes=str(claims.get("scp", "")).split(), expires_at=int(claims["exp"]), resource=self.cfg.resource_url,
                           subject=str(claims["sub"]), claims=claims)
