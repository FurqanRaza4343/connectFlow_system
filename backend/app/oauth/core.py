"""The OAuth 2.1 mechanics: authorization requests and one-time codes (Redis, minutes), grants, access tokens (ES256 JWTs) and rotating refresh tokens (database, hashed)."""
import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from ..deps import rds
from ..models import OAuthGrant, OAuthRefresh
from . import keys

REQ_TTL, CODE_TTL = 600, 60
_VERIFIER = re.compile(r"^[A-Za-z0-9\-._~]{43,128}$")


class OAuthError(Exception):
    def __init__(self, error: str, description: str = "", status: int = 400) -> None:
        super().__init__(description or error)
        self.error, self.description, self.status = error, description, status


def issuer() -> str:
    return settings.public_app_url.rstrip("/")


def resource_url() -> str:
    return issuer() + "/mcp"


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- the authorization request (between /oauth/authorize and the consent page)
def save_request(data: dict[str, Any]) -> str:
    rid = secrets.token_urlsafe(24)
    rds.set(f"oauth:req:{rid}", json.dumps(data), ex=REQ_TTL)
    return rid


def load_request(rid: str) -> dict[str, Any] | None:
    raw = rds.get(f"oauth:req:{rid[:64]}")
    return json.loads(raw) if raw else None


def drop_request(rid: str) -> None:
    rds.delete(f"oauth:req:{rid[:64]}")


# ---------------------------------------------------------------- the one-time code
def issue_code(data: dict[str, Any]) -> str:
    code = secrets.token_urlsafe(32)
    rds.set(f"oauth:code:{_sha(code)}", json.dumps(data), ex=CODE_TTL)
    return code


def redeem_code(code: str) -> dict[str, Any] | None:
    raw = rds.getdel(f"oauth:code:{_sha(code[:200])}")          # atomic: a code works once, even if two requests race
    return json.loads(raw) if raw else None


def pkce_ok(verifier: str, challenge: str) -> bool:
    if not _VERIFIER.match(verifier or ""):
        return False
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return secrets.compare_digest(digest, challenge or "")


# ---------------------------------------------------------------- grants and tokens
def create_grant(db: Session, *, user_id: str, tenant_id: str, client_id: str, client_name: str, scopes: list[str], days: int) -> OAuthGrant:
    """One active grant per user, workspace and app: connecting again replaces the old one."""
    for old in db.query(OAuthGrant).filter(OAuthGrant.user_id == user_id, OAuthGrant.tenant_id == tenant_id, OAuthGrant.client_id == client_id, OAuthGrant.revoked_at.is_(None)).all():
        old.revoked_at = _now()
    g = OAuthGrant(user_id=user_id, tenant_id=tenant_id, client_id=client_id, client_name=client_name[:200], scopes=" ".join(scopes), expires_at=_now() + timedelta(days=max(1, min(365, days))))
    db.add(g)
    db.commit()
    db.refresh(g)
    return g


def grant_active(g: OAuthGrant | None) -> bool:
    return bool(g and g.revoked_at is None and g.expires_at > _now())


def revoke_grant(db: Session, g: OAuthGrant) -> None:
    if g.revoked_at is None:
        g.revoked_at = _now()
        db.commit()


def _access(g: OAuthGrant) -> tuple[str, int]:
    now = _now()
    ttl = settings.oauth_access_ttl_s
    claims = {"iss": issuer(), "aud": resource_url(), "sub": g.user_id, "tid": g.tenant_id, "scp": g.scopes, "cid": g.client_id, "gid": g.id, "jti": secrets.token_urlsafe(12),
              "iat": int(now.timestamp()), "exp": int((now + timedelta(seconds=ttl)).timestamp())}
    return keys.sign(claims), ttl


def issue_tokens(db: Session, g: OAuthGrant) -> dict[str, Any]:
    access, ttl = _access(g)
    refresh = "cfr_" + secrets.token_urlsafe(40)
    db.add(OAuthRefresh(grant_id=g.id, token_hash=_sha(refresh), expires_at=min(g.expires_at, _now() + timedelta(days=settings.oauth_refresh_ttl_days))))
    db.commit()
    return {"access_token": access, "token_type": "Bearer", "expires_in": ttl, "refresh_token": refresh, "scope": g.scopes}


def rotate_refresh(db: Session, token: str, client_id: str) -> dict[str, Any]:
    """Exchange a refresh token for a new pair. The old token dies; if a dead one is ever presented again it was stolen, so the whole grant is revoked."""
    row = db.query(OAuthRefresh).filter(OAuthRefresh.token_hash == _sha(token[:200])).first()
    if row is None:
        raise OAuthError("invalid_grant", "unknown refresh token")
    g = db.get(OAuthGrant, row.grant_id)
    if g is None or g.client_id != client_id:
        raise OAuthError("invalid_grant", "refresh token does not belong to this client")
    if row.used_at is not None:
        revoke_grant(db, g)
        raise OAuthError("invalid_grant", "refresh token was already used: the connection was revoked, connect again")
    if row.expires_at <= _now() or not grant_active(g):
        raise OAuthError("invalid_grant", "refresh token expired or revoked")
    row.used_at = _now()
    db.commit()
    return issue_tokens(db, g)
