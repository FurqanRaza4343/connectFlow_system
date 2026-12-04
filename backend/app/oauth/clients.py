"""The apps that may ask a user to connect them. A client is identified by its client_id: either an https URL that serves a "client metadata document" (the modern way, used by
ChatGPT; we fetch it, with an SSRF guard) or an id we gave out through dynamic registration (RFC 7591, what Claude and many others still use).

How much we trust an app comes only from where it sends the user back to (its redirect URIs), never from the name it gives itself:
  * verified  - every redirect URI is one of the well-known ChatGPT / Claude callbacks: it may be given any scope the user's role allows;
  * local     - every redirect URI is a loopback address (an app on the user's own computer, such as Claude Code or Hermes): nobody else can receive the answer;
  * otherwise - unverified: it may only get the harmless scopes."""
import json
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session

from ..models import OAuthClient
from ..netguard import UnsafeUrl, assert_public_url

VERIFIED_REDIRECTS = {"https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback", "https://chatgpt.com/connector_platform_oauth_redirect"}
VERIFIED_REDIRECT_RE = re.compile(r"^https://chatgpt\.com/connector/oauth/[A-Za-z0-9_-]{1,80}$")
MAX_DOC = 64 * 1024
CIMD_REFRESH = timedelta(hours=1)


class ClientError(ValueError):
    pass


@dataclass
class ClientInfo:
    id: str
    name: str
    redirect_uris: list[str]
    kind: str
    verified: bool
    local: bool

    @property
    def host(self) -> str:
        return (urlsplit(self.redirect_uris[0]).hostname or "") if self.redirect_uris else ""


def is_loopback(uri: str) -> bool:
    u = urlsplit(uri)
    return u.scheme == "http" and (u.hostname or "") in ("127.0.0.1", "localhost", "::1")


def validate_redirect_uri(uri: str) -> str:
    """An https URL, or http on the loopback address (RFC 8252); never with credentials or a fragment."""
    u = urlsplit(uri)
    if len(uri) > 500 or not u.hostname or u.username or u.password or u.fragment:
        raise ClientError("invalid redirect_uri")
    if u.scheme != "https" and not is_loopback(uri):
        raise ClientError("redirect_uri must be https (or http on localhost)")
    return uri


def classify(redirect_uris: list[str]) -> tuple[bool, bool]:
    verified = bool(redirect_uris) and all(r in VERIFIED_REDIRECTS or bool(VERIFIED_REDIRECT_RE.match(r)) for r in redirect_uris)
    local = bool(redirect_uris) and all(is_loopback(r) for r in redirect_uris)
    return verified, local


def _info(row: OAuthClient) -> ClientInfo:
    uris = [str(x) for x in (row.redirect_uris or [])]
    verified, local = classify(uris)
    return ClientInfo(row.id, row.name or row.id, uris, row.kind, verified, local)


def cached(db: Session, client_id: str) -> ClientInfo | None:
    """The client as last stored (no network): the consent page and /oauth/token never fetch anything, /oauth/authorize already did."""
    row = db.get(OAuthClient, client_id)
    return _info(row) if row is not None else None


def _clean_name(v: Any, fallback: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f<>]", " ", str(v or ""))).strip()[:100]
    return name or fallback


async def _fetch_document(client_id: str) -> dict[str, Any]:
    await assert_public_url(client_id)
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as c:
        async with c.stream("GET", client_id, headers={"Accept": "application/json"}) as r:
            if r.status_code != 200:
                raise ClientError("the client metadata document could not be fetched")
            body = b""
            async for chunk in r.aiter_bytes():
                body += chunk
                if len(body) > MAX_DOC:
                    raise ClientError("the client metadata document is too large")
    try:
        doc = json.loads(body)
    except ValueError:
        raise ClientError("the client metadata document is not JSON")
    if not isinstance(doc, dict):
        raise ClientError("the client metadata document is not an object")
    return doc


async def resolve(db: Session, client_id: str) -> ClientInfo | None:
    """The client for this id, or None when it is unknown or its document is not acceptable."""
    if not client_id or len(client_id) > 300:
        return None
    row = db.get(OAuthClient, client_id)
    if client_id.startswith("https://"):
        now = datetime.now(timezone.utc)
        if row is not None and row.last_used_at and now - row.last_used_at < CIMD_REFRESH:
            return _info(row)
        try:
            doc = await _fetch_document(client_id)
            if doc.get("client_id") != client_id:
                raise ClientError("client_id does not match the document URL")
            if str(doc.get("token_endpoint_auth_method") or "none") != "none":
                raise ClientError("only public clients (token_endpoint_auth_method none) are supported")
            uris = [validate_redirect_uri(str(u)) for u in (doc.get("redirect_uris") or [])][:10]
            if not uris:
                raise ClientError("redirect_uris missing")
        except (ClientError, UnsafeUrl, httpx.HTTPError):
            return _info(row) if row is not None and row.kind == "cimd" else None        # a stale copy is better than refusing a known app because its site blinked
        name = _clean_name(doc.get("client_name"), urlsplit(client_id).hostname or client_id)
        if row is None:
            row = OAuthClient(id=client_id, kind="cimd", redirect_uris=uris, name=name)
            db.add(row)
        else:
            row.redirect_uris, row.name = uris, name
        row.last_used_at = now
        db.commit()
        return _info(row)
    return _info(row) if row is not None and row.kind == "dcr" else None


def register(db: Session, body: dict[str, Any]) -> dict[str, Any]:
    """Dynamic client registration (RFC 7591): a public client with PKCE, authorization-code and refresh grants only."""
    uris_raw = body.get("redirect_uris")
    if not isinstance(uris_raw, list) or not 1 <= len(uris_raw) <= 5:
        raise ClientError("redirect_uris must be a list of 1 to 5 URLs")
    uris = [validate_redirect_uri(str(u)) for u in uris_raw]
    if str(body.get("token_endpoint_auth_method") or "none") != "none":
        raise ClientError("only token_endpoint_auth_method none is supported")
    name = _clean_name(body.get("client_name"), "Unnamed app")
    cid = "cfc_" + secrets.token_urlsafe(18)
    db.add(OAuthClient(id=cid, kind="dcr", name=name, redirect_uris=uris))
    db.commit()
    return {"client_id": cid, "client_name": name, "redirect_uris": uris, "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "client_id_issued_at": int(datetime.now(timezone.utc).timestamp())}
