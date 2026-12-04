"""How an AI agent reaches the dashboard API, and what it may reach.

The agent never talks to this API directly. It talks to the mcp service (mcp_server/), which checks the agent's OAuth access token and then calls /api/* on the private network with a
short signed note, the "assertion" (header X-Agent-Assertion, HS256 with AGENT_ASSERTION_SECRET, 2 minutes): who (user), where (workspace), which grant. The public web server removes
that header from anything that comes from the internet, and the note is signed, so only the mcp service can make one.

Then this module decides, on EVERY call, from the database (never from the note alone):
  * the grant is still alive (not revoked, not expired) - revoking it in Connected apps works at once;
  * the workspace allows agents and the owner has not paused them;
  * the route is on the allow-list below (deny by default: a route that is not listed does not exist for agents) and the grant holds the scope that route needs;
  * the user still belongs to the workspace, with their CURRENT role (the normal role checks of the route then apply as for the user themselves);
  * a per-grant rate limit.
Everything an agent does is recorded as actor=agent in the audit log (see the flush hook) and in mcp_calls."""
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import jwt
from fastapi import HTTPException, Request
from sqlalchemy import event
from sqlalchemy.orm import Session

from .config import settings
from .deps import Ctx, rds
from .models import AuditLog, McpCall, Membership, OAuthGrant, Tenant, User

AGENT_HEADER = "x-agent-assertion"
ISS, AUD = "cf-mcp", "cf-api"
RATE_PER_MIN = 240

# (HTTP method, route path as declared) -> the scope the grant needs. Anything not listed is refused for agents.
AGENT_ROUTES: dict[tuple[str, str], str] = {
    # what only agents use (routers/agent.py)
    ("GET", "/api/agent/whoami"): "workspace:read",
    ("GET", "/api/agent/setup-status"): "workspace:read",
    ("GET", "/api/agent/plans"): "workspace:read",
    ("POST", "/api/agent/upgrade"): "billing:manage",
    ("GET", "/api/agent/business-profile"): "workspace:read",
    ("PATCH", "/api/agent/business-profile"): "outreach:draft",
    ("GET", "/api/agent/outreach-settings"): "workspace:read",
    ("PATCH", "/api/agent/outreach-settings"): "outreach:draft",
    ("POST", "/api/agent/go-live"): "outreach:draft",                       # applies at once only with outreach:golive, otherwise it asks the user (see the router)
    ("POST", "/api/agent/numbers/{instance_id}/pairing-code"): "numbers:manage",
    ("POST", "/api/agent/numbers/{instance_id}/qr-link"): "numbers:manage",
    ("POST", "/api/agent/numbers/{instance_id}/delete"): "numbers:manage",   # always needs the user's approval
    ("POST", "/api/agent/drafts/approve"): "outreach:send",
    ("POST", "/api/agent/leads/bulk"): "leads:write",                        # hold / release only: deleting leads is not an agent power
    # the ordinary dashboard routes that are safe as they are (their own role checks and limits still apply)
    ("GET", "/api/overview"): "workspace:read",
    ("GET", "/api/notifications"): "workspace:read",
    ("GET", "/api/outreach/status"): "workspace:read",
    ("GET", "/api/instances"): "workspace:read",
    ("POST", "/api/instances"): "numbers:manage",
    ("GET", "/api/instances/{instance_id}/qr"): "numbers:manage",
    ("PATCH", "/api/instances/{instance_id}"): "numbers:manage",
    ("GET", "/api/lead-lists"): "leads:read",
    ("GET", "/api/leads"): "leads:read",
    ("POST", "/api/leads"): "leads:write",
    ("PATCH", "/api/leads/{lead_id}"): "leads:write",
    ("POST", "/api/leads/import/analyze"): "leads:write",
    ("POST", "/api/leads/import"): "leads:write",
    ("POST", "/api/leads/enrich"): "leads:write",
    ("GET", "/api/leads/enrich/status"): "leads:read",
    ("POST", "/api/outreach/run-now"): "outreach:draft",
    ("GET", "/api/drafts"): "outreach:draft",
    ("GET", "/api/drafts/queue"): "outreach:draft",
    ("PATCH", "/api/drafts/{draft_id}"): "outreach:draft",
    ("POST", "/api/drafts/{draft_id}/regenerate"): "outreach:draft",
    ("POST", "/api/drafts/{draft_id}/discard"): "outreach:draft",
    ("POST", "/api/drafts/cancel-sending"): "outreach:send",
    ("GET", "/api/inbox"): "inbox:read",
    ("GET", "/api/leads/{lead_id}/thread"): "inbox:read",
    ("POST", "/api/leads/{lead_id}/reply"): "outreach:send",
    # WhatsApp Status. Reading + drafting never publishes; publishing and autopilot need status:post. Deleting posts/campaigns and the audience lists are not agent powers.
    ("GET", "/api/status"): "status:read",
    ("GET", "/api/status/calendar"): "status:read",
    ("GET", "/api/status/stats"): "status:read",
    ("GET", "/api/status/campaigns"): "status:read",
    ("GET", "/api/agent/status/posts/{post_id}"): "status:read",
    ("GET", "/api/status/posts/{post_id}/image"): "status:read",
    ("GET", "/api/status/campaigns/{cid}"): "status:read",
    ("POST", "/api/status/ideas"): "status:draft",
    ("POST", "/api/status/write"): "status:draft",
    ("POST", "/api/agent/status/draft"): "status:draft",                     # always a draft: the dashboard route would also post or schedule
    ("PATCH", "/api/agent/status/posts/{post_id}"): "status:draft",         # only the fields you pass (the dashboard route resets the rest)
    ("POST", "/api/status/posts/{post_id}/rewrite"): "status:draft",
    ("POST", "/api/status/posts/{post_id}/cancel"): "status:draft",
    ("POST", "/api/status/campaigns"): "status:draft",
    ("POST", "/api/status/campaigns/{cid}/answer"): "status:draft",
    ("POST", "/api/status/campaigns/{cid}/replan"): "status:draft",
    ("POST", "/api/status/campaigns/{cid}/generate"): "status:draft",
    ("POST", "/api/status/campaigns/{cid}/pause"): "status:draft",
    ("POST", "/api/status/campaigns/{cid}/cancel"): "status:draft",
    ("PATCH", "/api/agent/status/brand"): "status:draft",                     # colours, texts, button: never the audience, autopilot or AI spending
    ("POST", "/api/status/posts/{post_id}/schedule"): "status:post",
    ("POST", "/api/status/posts/{post_id}/post"): "status:post",              # test mode (dry-run) still stops it
    ("POST", "/api/status/campaigns/{cid}/approve"): "status:post",
    ("POST", "/api/status/campaigns/{cid}/resume"): "status:post",
    ("PATCH", "/api/agent/status/autopilot"): "status:post",
    # Pictures from the web (free), AI pictures and story videos (credits: the owner approves the plan and its price on the approval page first, the work runs as a job) and sending a draft.
    ("POST", "/api/agent/status/web-pictures"): "status:draft",
    ("GET", "/api/agent/status/candidates/{cid}/image"): "status:read",
    ("POST", "/api/agent/status/candidates/save"): "status:draft",
    ("POST", "/api/agent/status/pictures"): "status:make",
    ("POST", "/api/agent/status/video"): "status:make",
    ("GET", "/api/agent/status/jobs/{job_id}"): "status:read",
    ("POST", "/api/agent/status/publish"): "status:post",                    # also needs chats:send when groups are chosen (checked in the route); always asks the owner first
    # Chats and groups. Reading is a privacy decision of its own (chats:read); writing only into chats that exist, never in test mode, never to a STOP lead.
    ("GET", "/api/chats/status"): "chats:read",
    ("GET", "/api/chats"): "chats:read",
    ("GET", "/api/chats/messages"): "chats:read",
    ("GET", "/api/groups"): "chats:read",
    ("POST", "/api/groups/refresh"): "chats:read",
    ("GET", "/api/chats/ai"): "chats:read",
    ("GET", "/api/chats/ai-log"): "chats:read",
    ("GET", "/api/group-sends"): "chats:read",
    ("GET", "/api/group-sends/limits"): "chats:read",
    ("GET", "/api/group-sends/{job_id}"): "chats:read",
    ("POST", "/api/agent/chats/send"): "chats:send",
    ("POST", "/api/group-sends/preview"): "chats:send",
    ("POST", "/api/group-sends"): "chats:send",
    ("POST", "/api/group-sends/{job_id}/{action}"): "chats:send",
    ("POST", "/api/agent/chats/ai"): "chats:ai",                              # off is free; ON needs the user's own click
    ("POST", "/api/chats/ai-mute"): "chats:ai",
    ("POST", "/api/chats/ai-groups"): "chats:ai",
}

# Calls per grant per UTC day, for the routes that reach other people (on top of the plan quotas, warm-up caps and the 240 calls a minute): a runaway agent stops here.
DAILY_CAPS: dict[tuple[str, str], int] = {
    ("POST", "/api/agent/drafts/approve"): 100,
    ("POST", "/api/leads/{lead_id}/reply"): 150,
    ("POST", "/api/agent/chats/send"): 150,
    ("POST", "/api/group-sends"): 10,
    ("POST", "/api/status/posts/{post_id}/post"): 40,
    ("POST", "/api/status/campaigns/{cid}/approve"): 10,
    ("POST", "/api/leads/enrich"): 30,
    ("POST", "/api/status/write"): 60,
    ("POST", "/api/status/campaigns"): 15,
    # an approved action is TWO calls (ask, then repeat with approval_id) and both count: 20 = 10 pictures runs a day, 10 = 5 videos, 20 = 10 sendings
    ("POST", "/api/agent/status/web-pictures"): 60,
    ("POST", "/api/agent/status/pictures"): 20,
    ("POST", "/api/agent/status/video"): 10,
    ("POST", "/api/agent/status/publish"): 20,
}
# What counts as "reaching other people" for the anomaly check, and the limits that pause every agent of the workspace by itself.
OUTWARD_SCOPES = {"outreach:send", "chats:send", "status:post"}
OUTWARD_PER_10_MIN = 150
DENIED_PER_10_MIN = 40


@dataclass
class AgentInfo:
    grant_id: str
    client_id: str
    client_name: str
    scopes: set[str]


def mint_assertion(*, user_id: str, tenant_id: str, grant_id: str, client_id: str, scopes: str, ttl: int = 120) -> str:
    """Used by tests (the mcp service has its own copy of this few lines: it does not import the backend)."""
    now = int(time.time())
    return jwt.encode({"iss": ISS, "aud": AUD, "sub": user_id, "tid": tenant_id, "gid": grant_id, "cid": client_id, "scp": scopes, "iat": now, "exp": now + ttl}, settings.agent_assertion_secret, algorithm="HS256")


def verify_assertion(token: str) -> dict[str, Any] | None:
    if not settings.agent_assertion_secret:
        return None
    try:
        return jwt.decode(token, settings.agent_assertion_secret, algorithms=["HS256"], audience=AUD, issuer=ISS, options={"require": ["exp", "iat", "sub", "tid", "gid"]})
    except jwt.PyJWTError:
        return None


def _log_call(db: Session, tid: str, gid: str, cid: str, tool: str, status: str) -> None:
    db.add(McpCall(tenant_id=tid, grant_id=gid, client_id=cid[:300], tool=tool[:64], status=status, ms=0, args_hash=""))
    db.commit()


def _count(key: str, ttl: int) -> int:
    """A Redis counter (1 per call). Without Redis it is 0: the limits of the routes themselves still apply."""
    try:
        n = int(rds.incr(key))
        if n == 1:
            rds.expire(key, ttl)
        return n
    except Exception:  # noqa: BLE001
        return 0


def _recent(prefix: str, window: int) -> float:
    """How many calls in the last `window` seconds, from two fixed buckets: this one plus the part of the previous one that is still inside the window. A burst cannot hide on the edge of a bucket."""
    now = time.time()
    b = int(now // window)
    cur = _count(f"{prefix}:{b}", window * 2 + 60)
    try:
        prev = int(rds.get(f"{prefix}:{b - 1}") or 0)
    except Exception:  # noqa: BLE001
        prev = 0
    return cur + prev * (1 - (now % window) / window)


def _autopause(db: Session, tenant: Tenant, g: OAuthGrant, why: str) -> None:
    """The kill switch pulled by the system itself: every agent of the workspace stops, the owner is told, nothing is lost (they resume in Settings)."""
    if tenant.agents_paused:
        return
    tenant.agents_paused = True
    db.add(AuditLog(tenant_id=tenant.id, user_id=g.user_id, action="agent.autopause", detail=f"{g.client_name[:80]}: {why}"[:300], actor="agent", client_id=g.client_id[:300]))
    from .outreach import notify
    notify(db, tenant.id, "info", "AI agents were paused automatically", f"{g.client_name or 'An app'} did {why}. Check Settings > AI agents, then resume if it was expected.", link="settings")
    db.commit()


def _denied(db: Session, tenant: Tenant, g: OAuthGrant, tool: str) -> None:
    """Refused calls are logged; an app that keeps asking for what it may not have (probing) is paused."""
    _log_call(db, tenant.id, g.id, g.client_id, tool, "denied")
    if _recent(f"agent:denied:{g.id}", 600) > DENIED_PER_10_MIN:
        _autopause(db, tenant, g, "many refused requests in a row (it keeps asking for things it may not do)")


def agent_ctx(request: Request, db: Session, token: str) -> Ctx:
    """The workspace context of an agent call (called by deps.current_ctx when the assertion header is present)."""
    from .oauth import core

    if not settings.mcp_enabled:
        raise HTTPException(404, "not found")
    claims = verify_assertion(token)
    if claims is None:
        raise HTTPException(401, "invalid agent assertion")
    g = db.get(OAuthGrant, claims["gid"])
    if g is None or not core.grant_active(g) or g.user_id != claims["sub"] or g.tenant_id != claims["tid"]:
        raise HTTPException(401, "This connection was revoked or has expired. Connect the app again.")
    tool = (request.headers.get("x-agent-tool") or "")[:64]
    route = request.scope.get("route")
    key = (request.method, getattr(route, "path", ""))
    tenant, user = db.get(Tenant, g.tenant_id), db.get(User, g.user_id)
    m = db.query(Membership).filter(Membership.user_id == g.user_id, Membership.tenant_id == g.tenant_id).first()
    if tenant is None or user is None or m is None:
        raise HTTPException(403, "The user no longer belongs to this workspace.")
    if tenant.status != "active":
        raise HTTPException(403, "This workspace is suspended.")
    if tenant.agents_paused:
        _log_call(db, tenant.id, g.id, g.client_id, tool or key[1], "denied")
        raise HTTPException(423, "The workspace owner has paused AI agents. Ask them to resume it in Settings > AI agents.")
    if not (tenant.agents_enabled or user.is_platform_admin or settings.mcp_signup_mode == "public"):
        raise HTTPException(403, "AI agents are not enabled for this workspace yet (invite code needed).")
    need = AGENT_ROUTES.get(key)
    scopes = set(g.scopes.split())
    if need is None:
        _denied(db, tenant, g, tool or key[1])
        raise HTTPException(403, "This action is not available to AI agents. The user can do it in the dashboard.")
    if need not in scopes:
        _denied(db, tenant, g, tool or key[1])
        raise HTTPException(403, {"error": "insufficient_scope", "scope": need, "message": f"The app was not given the permission '{need}'. The user can allow it by connecting the app again."})
    cap = DAILY_CAPS.get(key)
    if cap is not None and _count(f"agent:day:{g.id}:{key[1]}:{time.strftime('%Y%m%d', time.gmtime())}", 90000) > cap:
        _log_call(db, tenant.id, g.id, g.client_id, tool or key[1], "denied")
        raise HTTPException(429, f"This app reached its limit of {cap} of these actions today. It resets at midnight UTC; the user can do more in the dashboard.")
    if need in OUTWARD_SCOPES and _recent(f"agent:out:{g.id}", 600) > OUTWARD_PER_10_MIN:
        _autopause(db, tenant, g, "an unusually high number of actions that reach other people")
        raise HTTPException(423, "AI agents were paused automatically because this app did an unusually high number of sending actions. The owner can resume them in Settings > AI agents.")
    k = f"agent:rl:{g.id}:{int(time.time() // 60)}"
    try:
        n = int(rds.incr(k))
        if n == 1:
            rds.expire(k, 90)
        if n > RATE_PER_MIN:
            raise HTTPException(429, "Too many requests from this app. Slow down.")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001  no Redis: the limits of the routes themselves still apply
        pass
    db.info["agent"] = AgentInfo(g.id, g.client_id, g.client_name, scopes)
    request.state.agent = db.info["agent"]
    g.last_used_at = datetime.now(timezone.utc)
    _log_call(db, tenant.id, g.id, g.client_id, tool or key[1], "ok")
    return Ctx(user=user, tenant=tenant, role=m.role)


@event.listens_for(Session, "before_flush")
def _mark_agent_audit(session: Session, flush_context: Any, instances: Any) -> None:
    """Every audit row written while an agent call is running says so (who really acted: a person or an AI app), without touching the ~60 places that write them."""
    info = session.info.get("agent")
    if info is None:
        return
    for obj in session.new:
        if isinstance(obj, AuditLog) and obj.actor in (None, "human"):
            obj.actor, obj.client_id = "agent", info.client_id[:300]
