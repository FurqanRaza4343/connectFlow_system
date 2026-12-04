"""OAuth 2.1 authorization server for AI agents (ChatGPT, Claude, Hermes ...) that connect to our MCP server (mcp_server/).

The flow, in short: the app sends the user's browser to /oauth/authorize -> we check the app and park the request -> the user lands on our consent page (the SPA, #oauth?req=),
logs in (or signs up) with the normal login, picks the workspace and what the app may do -> /api/oauth/consent hands back a one-time code -> the app exchanges it at /oauth/token
(PKCE S256) for a short ES256 access token and a rotating refresh token. Everything the app may do afterwards is limited by the scopes of that grant (app/agent_access.py) and
the grant can be revoked by the user at any time (Connected apps).

Discovery for the clients: /.well-known/oauth-authorization-server (here) and /.well-known/oauth-protected-resource (served by the mcp service)."""
import hashlib
import hmac
import html
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import Ctx, TCtx, need_role, platform_admin, session_user
from ..models import AgentInvite, AuditLog, McpCall, Membership, OAuthGrant, OAuthRefresh, Tenant, User
from ..oauth import clients, core, keys, scopes as sc
from .auth import _client_ip, _throttle

router = APIRouter(tags=["oauth"])
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _enabled() -> None:
    if not settings.mcp_enabled or not keys.configured():
        raise HTTPException(404, "not found")


def _redirect(data: dict[str, Any], **params: str) -> str:
    base = data["redirect_uri"]
    q = {**{k: v for k, v in params.items() if v}, "iss": core.issuer()}
    if data.get("state"):
        q["state"] = data["state"]
    return base + ("&" if "?" in base else "?") + urlencode(q)


def _page(title: str, text: str, status: int = 400) -> HTMLResponse:
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title>"
                        f"<body style='font:16px system-ui;max-width:34rem;margin:12vh auto;padding:0 1rem'><h2>{html.escape(title)}</h2><p>{html.escape(text)}</p></body>", status_code=status, headers=NO_STORE)


# ---------------------------------------------------------------- discovery
@router.get("/.well-known/oauth-authorization-server")
def as_metadata() -> dict[str, Any]:
    _enabled()
    iss = core.issuer()
    return {"issuer": iss, "authorization_endpoint": f"{iss}/oauth/authorize", "token_endpoint": f"{iss}/oauth/token", "registration_endpoint": f"{iss}/oauth/register",
            "revocation_endpoint": f"{iss}/oauth/revoke", "jwks_uri": f"{iss}/oauth/jwks.json", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": list(sc.SCOPES),
            "client_id_metadata_document_supported": True, "authorization_response_iss_parameter_supported": True, "service_documentation": f"{iss}/#settings"}


@router.get("/oauth/jwks.json")
def jwks() -> dict[str, Any]:
    _enabled()
    return keys.jwks()


# ---------------------------------------------------------------- 1. the app sends the user's browser here
@router.get("/oauth/authorize")
async def authorize(request: Request, db: Session = Depends(get_db)) -> Any:
    _enabled()
    _throttle(f"oauth:authorize:{_client_ip(request)}", 60, 60)
    q = request.query_params
    client = await clients.resolve(db, q.get("client_id", ""))
    redirect_uri = q.get("redirect_uri", "")
    if client is None or redirect_uri not in client.redirect_uris:        # never redirect to an address the app did not register
        return _page("This app cannot connect", "The app that sent you here is not recognised, or its return address does not match. Nothing was shared. Go back to the app and try again.")
    state = q.get("state", "")[:500]
    base = {"redirect_uri": redirect_uri, "state": state}

    def fail(error: str, description: str) -> RedirectResponse:
        return RedirectResponse(_redirect(base, error=error, error_description=description), status_code=302, headers=NO_STORE)

    if q.get("response_type") != "code":
        return fail("unsupported_response_type", "response_type must be code")
    challenge = q.get("code_challenge", "")
    if q.get("code_challenge_method") != "S256" or not 43 <= len(challenge) <= 128:
        return fail("invalid_request", "PKCE with code_challenge_method S256 is required")
    resource = q.get("resource", "")
    if resource and resource.rstrip("/") != core.resource_url():
        return fail("invalid_target", "unknown resource")
    scopes = sc.parse(q.get("scope")) or list(sc.DEFAULT_SCOPES)
    rid = core.save_request({"client_id": client.id, "redirect_uri": redirect_uri, "state": state, "code_challenge": challenge, "scopes": scopes, "resource": core.resource_url()})
    return RedirectResponse(f"{core.issuer()}/#oauth?req={rid}", status_code=302, headers=NO_STORE)


# ---------------------------------------------------------------- 2. the consent page (the SPA) asks for the request and answers it
@router.get("/api/oauth/request/{rid}")
def request_info(rid: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    _enabled()
    data = core.load_request(rid)
    client = clients.cached(db, data["client_id"]) if data else None
    if not data or client is None:
        raise HTTPException(404, "This request expired. Go back to your app and connect again.")
    return {"client": {"name": client.name, "host": client.host, "verified": client.verified, "local": client.local}, "requested": data["scopes"],
            "scopes": [{"id": k, "label": v["label"], "risk": v["risk"], "role": v["role"]} for k, v in sc.SCOPES.items()],
            "presets": [{"id": k, "label": p["label"], "hint": p["hint"], "scopes": p["scopes"]} for k, p in sc.PRESETS.items()], "inviteOnly": settings.mcp_signup_mode == "invite", "unverifiedAllowed": sorted(sc.UNVERIFIED_ALLOWED)}


class ConsentIn(BaseModel):
    req: str = Field(max_length=100)
    approve: bool
    tenantId: str = Field(default="", max_length=64)
    scopes: list[str] = Field(default_factory=list, max_length=20)
    days: int = 90
    inviteCode: str = Field(default="", max_length=40)


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def redeem_invite(db: Session, code: str) -> bool:
    inv = db.query(AgentInvite).filter(AgentInvite.code_hash == _code_hash(code)).first()
    if inv is None or inv.uses_left <= 0 or inv.expires_at <= datetime.now(timezone.utc):
        return False
    inv.uses_left -= 1
    db.commit()
    return True


def agents_allowed(tenant: Tenant, user: User) -> bool:
    return settings.mcp_signup_mode == "public" or tenant.agents_enabled or user.is_platform_admin


@router.post("/api/oauth/consent")
def consent(body: ConsentIn, request: Request, user: User = Depends(session_user), db: Session = Depends(get_db)) -> dict[str, str]:
    _enabled()
    _throttle(f"oauth:consent:{user.id}", 30, 600)
    data = core.load_request(body.req)
    if data is None:
        raise HTTPException(404, "This request expired. Go back to your app and connect again.")
    if not body.approve:
        core.drop_request(body.req)
        return {"redirect": _redirect(data, error="access_denied", error_description="The user did not allow it")}
    client = clients.cached(db, data["client_id"])
    m = db.query(Membership).filter(Membership.user_id == user.id, Membership.tenant_id == body.tenantId).first()
    tenant = db.get(Tenant, body.tenantId) if m else None
    if client is None or m is None or tenant is None:
        raise HTTPException(404, "Choose one of your workspaces.")
    if tenant.status != "active":
        raise HTTPException(403, "That workspace is suspended.")
    if not user.email_verified_at:
        raise HTTPException(403, "Confirm your email address first (we sent you a link), then connect the app.")
    if not agents_allowed(tenant, user):
        if not body.inviteCode.strip() or not redeem_invite(db, body.inviteCode):
            raise HTTPException(403, "AI agents are invite-only for now. Enter your invite code.")
        tenant.agents_enabled = True
        db.commit()
    allowed = sc.grantable(m.role, client.verified or client.local)
    chosen = [s for s in sc.parse(body.scopes) if s in allowed and s in data["scopes"]]
    if "workspace:read" in allowed and "workspace:read" not in chosen:
        chosen.insert(0, "workspace:read")
    if not chosen:
        raise HTTPException(422, "Choose at least one thing the app may do.")
    g = core.create_grant(db, user_id=user.id, tenant_id=tenant.id, client_id=client.id, client_name=client.name, scopes=chosen, days=body.days if body.days in (30, 90, 365) else 90)
    code = core.issue_code({"gid": g.id, "cid": client.id, "ru": data["redirect_uri"], "cc": data["code_challenge"], "res": data["resource"]})
    db.add(AuditLog(tenant_id=tenant.id, user_id=user.id, action="agent.connect", detail=f"{client.name}: {' '.join(chosen)}"[:900], actor="human", client_id=client.id, ip=_client_ip(request)))
    db.commit()
    core.drop_request(body.req)
    return {"redirect": _redirect(data, code=code)}


# ---------------------------------------------------------------- 3. the app trades the code for tokens
def _err(e: core.OAuthError) -> JSONResponse:
    return JSONResponse({"error": e.error, "error_description": e.description}, status_code=e.status, headers=NO_STORE)


@router.post("/oauth/token")
async def token(request: Request, db: Session = Depends(get_db)) -> Any:
    _enabled()
    _throttle(f"oauth:token:{_client_ip(request)}", 120, 60)
    form = await request.form()
    gt = str(form.get("grant_type") or "")
    cid = str(form.get("client_id") or "")
    try:
        if gt == "authorization_code":
            data = core.redeem_code(str(form.get("code") or ""))
            if data is None:
                raise core.OAuthError("invalid_grant", "the code is wrong, expired or already used")
            if data["cid"] != cid or data["ru"] != str(form.get("redirect_uri") or ""):
                raise core.OAuthError("invalid_grant", "client or redirect_uri does not match the request")
            if not core.pkce_ok(str(form.get("code_verifier") or ""), data["cc"]):
                raise core.OAuthError("invalid_grant", "PKCE verification failed")
            res = str(form.get("resource") or "")
            if res and res.rstrip("/") != data["res"]:
                raise core.OAuthError("invalid_target", "unknown resource")
            g = db.get(OAuthGrant, data["gid"])
            if not core.grant_active(g) or g is None:
                raise core.OAuthError("invalid_grant", "the connection was revoked")
            return JSONResponse(core.issue_tokens(db, g), headers=NO_STORE)
        if gt == "refresh_token":
            return JSONResponse(core.rotate_refresh(db, str(form.get("refresh_token") or ""), cid), headers=NO_STORE)
        raise core.OAuthError("unsupported_grant_type", "use authorization_code or refresh_token")
    except core.OAuthError as e:
        return _err(e)


@router.post("/oauth/register")
async def register(request: Request, db: Session = Depends(get_db)) -> Any:
    _enabled()
    _throttle(f"oauth:register:{_client_ip(request)}", 20, 3600)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise clients.ClientError("the body must be a JSON object")
        return JSONResponse(clients.register(db, body), status_code=201, headers=NO_STORE)
    except (clients.ClientError, ValueError) as e:
        return JSONResponse({"error": "invalid_client_metadata", "error_description": str(e)}, status_code=400, headers=NO_STORE)


@router.post("/oauth/revoke")
async def revoke(request: Request, db: Session = Depends(get_db)) -> Any:
    """RFC 7009: always answers 200 (it must not reveal whether a token existed)."""
    _enabled()
    _throttle(f"oauth:revoke:{_client_ip(request)}", 60, 60)
    form = await request.form()
    tok = str(form.get("token") or "")
    g = None
    if tok.startswith("cfr_"):
        row = db.query(OAuthRefresh).filter(OAuthRefresh.token_hash == hashlib.sha256(tok[:200].encode()).hexdigest()).first()
        g = db.get(OAuthGrant, row.grant_id) if row else None
    else:
        claims = keys.verify(tok, audience=core.resource_url(), issuer=core.issuer())
        g = db.get(OAuthGrant, claims["gid"]) if claims else None
    if g is not None:
        core.revoke_grant(db, g)
    return JSONResponse({}, headers=NO_STORE)


# ---------------------------------------------------------------- 4. Connected apps (the workspace owner's view)
def _grant_out(g: OAuthGrant, who: dict[str, str]) -> dict[str, Any]:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"id": g.id, "app": g.client_name, "scopes": g.scopes.split(), "by": who.get(g.user_id, ""), "createdAt": iso(g.created_at), "lastUsedAt": iso(g.last_used_at), "expiresAt": iso(g.expires_at),
            "active": core.grant_active(g), "canSend": bool({"outreach:send", "chats:send", "status:post"} & set(g.scopes.split())), "kind": g.kind}


@router.get("/api/agents")
def agents_state(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    qy = db.query(OAuthGrant).filter(OAuthGrant.tenant_id == ctx.tenant.id)
    if ctx.role not in ("owner", "admin"):
        qy = qy.filter(OAuthGrant.user_id == ctx.user.id)
    grants = qy.order_by(OAuthGrant.created_at.desc()).limit(50).all()
    who = {u.id: u.email for u in db.query(User).filter(User.id.in_({g.user_id for g in grants}))} if grants else {}
    return {"ready": bool(settings.mcp_enabled and keys.configured()), "mcpUrl": core.resource_url(), "enabled": agents_allowed(ctx.tenant, ctx.user), "paused": bool(ctx.tenant.agents_paused),
            "inviteOnly": settings.mcp_signup_mode == "invite", "grants": [_grant_out(g, who) for g in grants]}


@router.delete("/api/agents/grants/{grant_id}")
def revoke_my_grant(grant_id: str, request: Request, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, bool]:
    g = db.query(OAuthGrant).filter(OAuthGrant.id == grant_id, OAuthGrant.tenant_id == ctx.tenant.id).first()
    if g is None or (g.user_id != ctx.user.id and ctx.role not in ("owner", "admin")):
        raise HTTPException(404, "connection not found")
    core.revoke_grant(db, g)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="agent.revoke", detail=g.client_name[:200], client_id=g.client_id, ip=_client_ip(request)))
    db.commit()
    return {"ok": True}


@router.get("/api/agents/activity")
def agents_activity(grant_id: str = "", ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    qy = db.query(McpCall).filter(McpCall.tenant_id == ctx.tenant.id)
    if grant_id:
        qy = qy.filter(McpCall.grant_id == grant_id)
    rows = qy.order_by(McpCall.at.desc()).limit(60).all()
    return {"items": [{"at": r.at.isoformat(), "tool": r.tool, "status": r.status, "ms": r.ms, "app": r.client_id[:60]} for r in rows]}


class PauseIn(BaseModel):
    paused: bool


@router.post("/api/agents/pause")
def pause_agents(body: PauseIn, request: Request, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, bool]:
    """The kill switch: while paused every agent call of this workspace is refused (the connections stay, nothing is lost)."""
    ctx.tenant.agents_paused = body.paused
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="agent.pause" if body.paused else "agent.resume", ip=_client_ip(request)))
    db.commit()
    return {"paused": body.paused}


class RedeemIn(BaseModel):
    code: str = Field(max_length=40)


@router.post("/api/agents/redeem")
def redeem(body: RedeemIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, bool]:
    _throttle(f"agents:redeem:{ctx.user.id}", 10, 3600)
    if not redeem_invite(db, body.code):
        raise HTTPException(422, "That invite code is not valid (or it was used up or expired).")
    ctx.tenant.agents_enabled = True
    db.commit()
    return {"enabled": True}


# ---------------------------------------------------------------- 5. invite codes (platform owner)
class InviteIn(BaseModel):
    note: str = Field(default="", max_length=120)
    uses: int = Field(default=1, ge=1, le=100)
    days: int = Field(default=30, ge=1, le=365)


@router.get("/api/admin/agent-invites")
def list_invites(ctx: Ctx = Depends(platform_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.query(AgentInvite).order_by(AgentInvite.created_at.desc()).limit(100).all()
    return {"items": [{"id": r.id, "note": r.note, "usesLeft": r.uses_left, "expiresAt": r.expires_at.isoformat(), "createdAt": r.created_at.isoformat()} for r in rows]}


@router.post("/api/admin/agent-invites", status_code=201)
def create_invite(body: InviteIn, ctx: Ctx = Depends(platform_admin), db: Session = Depends(get_db)) -> dict[str, Any]:
    raw = secrets.token_hex(5).upper()
    code = f"{raw[:5]}-{raw[5:]}"
    db.add(AgentInvite(code_hash=_code_hash(code), note=body.note.strip(), uses_left=body.uses, expires_at=datetime.now(timezone.utc) + timedelta(days=body.days)))
    db.add(AuditLog(tenant_id=ctx.tenant.id if ctx.tenant else None, user_id=ctx.user.id, action="agent.invite", detail=body.note[:200]))
    db.commit()
    return {"code": code, "note": body.note, "uses": body.uses, "days": body.days}       # the code is shown once


@router.delete("/api/admin/agent-invites/{invite_id}", status_code=204)
def delete_invite(invite_id: str, ctx: Ctx = Depends(platform_admin), db: Session = Depends(get_db)) -> None:
    row = db.get(AgentInvite, invite_id)
    if row is not None:
        db.delete(row)
        db.commit()


# ---------------------------------------------------------------- 6. access tokens: for agents that cannot do the browser sign-in (a headless Hermes, a script)
PAT_DENIED = {"outreach:golive", "billing:manage"}          # a token that sits in a config file never gets the powers that spend money or switch on live sending


class TokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    scopes: list[str] = Field(default_factory=list, max_length=20)
    days: int = 90


@router.post("/api/agents/tokens", status_code=201)
def create_token(body: TokenIn, request: Request, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """An access token for this workspace: shown ONCE (only its hash is kept). Used as `Authorization: Bearer cfa_...` on the MCP address. Same limits as a connection: the scopes the
    owner chooses (never going live or payments), an expiry, the Connected apps list to revoke it, the pause switch and every cap."""
    _enabled()
    _throttle(f"agents:token:{ctx.user.id}", 10, 3600)
    if not ctx.user.email_verified_at:
        raise HTTPException(403, "Confirm your email address first (we sent you a link).")
    if not agents_allowed(ctx.tenant, ctx.user):
        raise HTTPException(403, "AI agents are invite-only for now. Enter your invite code first.")
    allowed = sc.grantable(ctx.role, True) - PAT_DENIED
    chosen = [s for s in sc.parse(body.scopes) if s in allowed]
    if "workspace:read" in allowed and "workspace:read" not in chosen:
        chosen.insert(0, "workspace:read")
    if not chosen:
        raise HTTPException(422, "Choose at least one permission.")
    token = "cfa_" + secrets.token_urlsafe(32)
    days = body.days if body.days in (30, 90, 365) else 90
    g = OAuthGrant(user_id=ctx.user.id, tenant_id=ctx.tenant.id, client_id=f"pat:{secrets.token_hex(4)}", client_name=body.name.strip()[:200], scopes=" ".join(chosen), kind="pat",
                   pat_hash=hashlib.sha256(token.encode()).hexdigest(), expires_at=datetime.now(timezone.utc) + timedelta(days=days))
    db.add(g)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="agent.token", detail=f"{g.client_name}: {g.scopes}"[:900], ip=_client_ip(request)))
    db.commit()
    return {"id": g.id, "token": token, "scopes": chosen, "expiresAt": g.expires_at.isoformat(), "note": "Copy it now: it is not shown again."}


class PatIn(BaseModel):
    token: str = Field(max_length=120)


@router.post("/internal/agent-token")
def resolve_token(body: PatIn, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Only the mcp service asks (private network, /internal is never routed publicly, and the shared secret): which grant does this access token belong to?"""
    secret = request.headers.get("x-agent-secret", "")
    if not settings.mcp_enabled or not settings.agent_assertion_secret or not hmac.compare_digest(secret, settings.agent_assertion_secret):
        raise HTTPException(404, "not found")
    g = db.query(OAuthGrant).filter(OAuthGrant.pat_hash == hashlib.sha256(body.token.encode()).hexdigest(), OAuthGrant.kind == "pat").first() if body.token.startswith("cfa_") else None
    if g is None or not core.grant_active(g):
        raise HTTPException(401, "invalid token")
    return {"sub": g.user_id, "tid": g.tenant_id, "gid": g.id, "cid": g.client_id, "scp": g.scopes, "exp": int(g.expires_at.timestamp())}
