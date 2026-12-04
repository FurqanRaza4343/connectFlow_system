"""What AI agents (through the mcp service) can do that the ordinary dashboard routes do not give them in a safe shape, plus the human side of their approvals.

  * /api/agent/*  - only reachable with an agent assertion and the right scope (app/agent_access.py lists them): the setup checklist, the plan, the business profile and the SAFE part
                    of the outreach settings (never the dry-run / approval switches), connecting a number, approving drafts (at most 20 at a time), and the steps that need a person.
  * "needs human approval": go live, a plan switch that charges money at once, and deleting a number never happen on the agent's word. The tool answers needs_human_approval with a
                    one-time link; the user opens it (logged in), reads exactly what will happen and approves; the agent then repeats the call with the approval id.
  * /api/qr-page/{token} - the QR code page the user opens from the link the agent gives (the link is the secret, valid 5 minutes)."""
import asyncio
import base64
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import access, agent_jobs, ai, outreach as og, status_creativity as cre, status_engine as se, status_publish as pub, status_render as render, status_studio as studio, stripe_billing as sb, video_compose, video_studio as vs, wa_client as wa, webpics
from ..config import settings
from ..db import get_db
from ..deps import TCtx, need_role, rds, session_user
from ..leadtools import normalize_phone
from ..models import AgentApproval, AgentJob, AuditLog, Draft, Instance, Lead, Membership, Plan, Tenant, UpgradeRequest, User
from ..oauth import core
from . import billing as billing_router, chats as chats_router, instances as instances_router, leads as leads_router, status as status_router
from .auth import _client_ip, _throttle

router = APIRouter(tags=["agent"])
APPROVAL_TTL = timedelta(minutes=15)
QR_TTL = 300
APPROVAL_ROLE = {"go_live": "admin", "plan_switch": "owner", "delete_number": "admin", "status_autopilot": "admin", "chat_ai_on": "admin",
                 "status_pictures": "operator", "status_video": "operator", "status_publish": "operator"}
ROLE_RANK = {"viewer": 0, "operator": 1, "admin": 2, "owner": 3}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _agent(db: Session) -> Any:
    ag = db.info.get("agent")
    if ag is None:
        raise HTTPException(403, "This route is for AI agents.")
    return ag


# ---------------------------------------------------------------- steps that need a person
def _args_hash(args: dict[str, Any]) -> str:
    return _sha(json.dumps(args, sort_keys=True, default=str))


def need_approval(db: Session, ctx: TCtx, action: str, args: dict[str, Any], summary: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """details: what the approval page shows besides the summary (the plan, the spoken lines, the price, the chats): the server's own rendering of exactly the arguments that are hashed."""
    token = secrets.token_urlsafe(24)
    row = AgentApproval(tenant_id=ctx.tenant.id, grant_id=_agent(db).grant_id, token_hash=_sha(token), action=action, args_hash=_args_hash(args), summary=summary[:500], details=details, expires_at=_now() + APPROVAL_TTL)
    db.add(row)
    db.commit()
    return {"status": "needs_human_approval", "approval_id": row.id, "approval_url": f"{core.issuer()}/#approve?c={token}", "summary": summary, "expires_in_s": int(APPROVAL_TTL.total_seconds()),
            "next": "Give the user this link. They open it, check what will happen and approve. Then call this tool again with the same arguments plus approval_id."}


def consume_approval(db: Session, ctx: TCtx, approval_id: str, action: str, args: dict[str, Any]) -> bool:
    """True once, for an approval the user gave for exactly this action and these arguments."""
    row = db.get(AgentApproval, approval_id) if approval_id else None
    if row is None or row.tenant_id != ctx.tenant.id or row.grant_id != _agent(db).grant_id or row.action != action:
        return False
    if row.status != "approved" or row.expires_at <= _now() or row.args_hash != _args_hash(args):
        return False
    row.status = "used"
    db.commit()
    return True


def _audit(db: Session, ctx: TCtx, action: str, detail: str = "") -> None:
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action=action, detail=detail[:500]))
    db.commit()


class DecideIn(BaseModel):
    approve: bool


def _approval_for(db: Session, user: User, token: str) -> tuple[AgentApproval, Membership]:
    row = db.query(AgentApproval).filter(AgentApproval.token_hash == _sha(token[:100])).first()
    m = db.query(Membership).filter(Membership.user_id == user.id, Membership.tenant_id == row.tenant_id).first() if row else None
    if row is None or m is None:
        raise HTTPException(404, "This approval link is not valid for your account. Open it while logged in as the workspace owner.")
    return row, m


@router.get("/api/agent/approvals/{token}")
def approval_info(token: str, user: User = Depends(session_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    row, m = _approval_for(db, user, token)
    t = db.get(Tenant, row.tenant_id)
    expired = row.expires_at <= _now()
    need = APPROVAL_ROLE.get(row.action, "owner")
    return {"action": row.action, "summary": row.summary, "details": row.details, "status": "expired" if (expired and row.status == "pending") else row.status, "workspace": t.name if t else "",
            "expiresAt": row.expires_at.isoformat(), "canDecide": ROLE_RANK[m.role] >= ROLE_RANK[need], "needsRole": need}


@router.post("/api/agent/approvals/{token}/decide")
def approval_decide(token: str, body: DecideIn, request: Request, user: User = Depends(session_user), db: Session = Depends(get_db)) -> dict[str, str]:
    _throttle(f"agent:decide:{user.id}", 30, 600)
    row, m = _approval_for(db, user, token)
    if row.status != "pending" or row.expires_at <= _now():
        raise HTTPException(409, "This approval is no longer open (it was already answered or it expired). Ask the app to start again.")
    if ROLE_RANK[m.role] < ROLE_RANK[APPROVAL_ROLE.get(row.action, "owner")]:
        raise HTTPException(403, f"Only the workspace {APPROVAL_ROLE.get(row.action, 'owner')} can approve this.")
    row.status = "approved" if body.approve else "denied"
    row.decided_at = _now()
    db.add(AuditLog(tenant_id=row.tenant_id, user_id=user.id, action="agent.approval", detail=f"{row.action}: {row.status}"[:200], ip=_client_ip(request)))
    db.commit()
    return {"status": row.status}


# ---------------------------------------------------------------- who am I, what is left to do
@router.get("/api/agent/whoami")
def whoami(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    ag = _agent(db)
    t = ctx.tenant
    return {"user": {"email": ctx.user.email, "name": ctx.user.name}, "workspace": {"id": t.id, "name": t.name, "role": ctx.role}, "plan": {"id": t.plan.id, "name": t.plan.name},
            "trial": access.trial_state(t), "app": ag.client_name, "permissions": sorted(ag.scopes), "emailVerified": bool(ctx.user.email_verified_at)}


@router.get("/api/agent/setup-status")
def setup_status(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The checklist an agent follows: what is done, what is next and which tool does it."""
    t = ctx.tenant
    op = og.profile_of(db, t.id)
    numbers = db.query(Instance).filter(Instance.tenant_id == t.id).all()
    ready = [n for n in numbers if n.status == "ready"]
    leads = db.query(func.count(Lead.id)).filter(Lead.tenant_id == t.id).scalar() or 0
    pending = db.query(func.count(Draft.id)).filter(Draft.tenant_id == t.id, Draft.status == "pending").scalar() or 0
    profile_done = bool(op.company_name.strip() and (op.offer.strip() or op.knowledge.strip()))
    steps = [
        {"id": "email", "title": "Confirm the account email", "done": bool(ctx.user.email_verified_at), "how": "The user must click the link in the email we sent (an agent cannot do this)."},
        {"id": "business", "title": "Tell the AI about the business (company, sender name, what you sell)", "done": profile_done, "tool": "cf_update_business_profile"},
        {"id": "number", "title": "Connect a WhatsApp number", "done": bool(ready), "tool": "cf_create_number then cf_get_qr (or cf_get_pairing_code)"},
        {"id": "leads", "title": "Add leads", "done": leads > 0, "tool": "cf_add_leads"},
        {"id": "drafts", "title": "Let the AI write the first messages (drafts)", "done": pending > 0 or not op.dry_run, "tool": "cf_run_outreach_batch"},
        {"id": "live", "title": "Go live (send for real)", "done": not op.dry_run, "tool": "cf_go_live", "note": "Needs the user's approval unless they allowed it when connecting the app."},
    ]
    nxt = next((s for s in steps if not s["done"]), None)
    return {"workspace": t.name, "plan": t.plan.name, "trial": access.trial_state(t), "dryRun": op.dry_run, "approvalRequired": op.require_approval,
            "numbers": {"total": len(numbers), "ready": len(ready)}, "leads": int(leads), "draftsPending": int(pending), "steps": steps, "next": nxt}


# ---------------------------------------------------------------- plans and upgrade
@router.get("/api/agent/plans")
def plans(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    b = billing_router.billing(ctx=ctx, db=db)
    return {"current": b["plan"], "usage": b["usage"], "plans": b["plans"], "paymentsOnline": sb.enabled(), "pendingRequest": b["pending"],
            "note": "Payment is always made by the user on the payment page. Free trial: 14 days, 1 number."}


class UpgradeIn(BaseModel):
    plan_id: str = Field(max_length=32)
    approval_id: str = Field(default="", max_length=40)


@router.post("/api/agent/upgrade")
async def upgrade(body: UpgradeIn, ctx: TCtx = Depends(need_role("owner")), db: Session = Depends(get_db)) -> dict[str, Any]:
    plan = db.get(Plan, body.plan_id)
    if plan is None:
        raise HTTPException(404, "unknown plan")
    if plan.price_usd <= 0:
        raise HTTPException(422, "Moving to a free plan is done by the user in Billing.")
    if plan.id == ctx.tenant.plan_id:
        raise HTTPException(409, "The workspace is already on this plan.")
    if sb.enabled():
        if ctx.tenant.stripe_subscription_id and ctx.tenant.subscription_status in sb.LIVE_STATUSES:      # a change inside an existing subscription charges money at once
            args = {"plan_id": plan.id}
            if not consume_approval(db, ctx, body.approval_id, "plan_switch", args):
                return need_approval(db, ctx, "plan_switch", args, f"Change the plan from {ctx.tenant.plan.name} to {plan.name} (${plan.price_usd}/month). The difference is charged to the saved card right away.")
        try:
            res = await sb.create_checkout(db, ctx.tenant, plan, ctx.user.email, core.issuer())
        except sb.StripeError as e:
            raise HTTPException(e.status, str(e))
        _audit(db, ctx, "billing.checkout", plan.id)
        if res.get("url"):
            return {"status": "payment_link", "checkout_url": res["url"], "plan": plan.name, "next": "Give the user this link: they enter their card on Stripe's page. Then check cf_get_plan."}
        return {"status": "plan_changed", "plan": plan.name}
    if db.query(UpgradeRequest).filter(UpgradeRequest.tenant_id == ctx.tenant.id, UpgradeRequest.status == "pending").first():
        return {"status": "request_pending", "message": "An upgrade request is already waiting for approval by the team."}
    r = UpgradeRequest(tenant_id=ctx.tenant.id, user_id=ctx.user.id, plan_id=plan.id, note="requested through an AI agent")
    db.add(r)
    _audit(db, ctx, "billing.upgrade_request", plan.id)
    return {"status": "request_sent", "plan": plan.name, "message": "Online payments are not enabled yet: the request was sent to the team, who will contact the user."}


# ---------------------------------------------------------------- the business profile and the safe outreach settings
def _tone(v: str | None) -> str | None:
    if v is not None and v not in ("friendly", "formal", "short"):
        raise ValueError("tone must be friendly, formal or short")
    return v


class BusinessIn(BaseModel):
    company_name: str | None = Field(default=None, max_length=120)
    sender_name: str | None = Field(default=None, max_length=80)
    website: str | None = Field(default=None, max_length=300)
    offer: str | None = Field(default=None, max_length=2000)
    tone: str | None = None
    knowledge: str | None = Field(default=None, max_length=8000)
    default_country: str | None = Field(default=None, min_length=2, max_length=2)
    timezone: str | None = Field(default=None, max_length=40)
    active_from: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    active_to: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


def _business_out(op: Any) -> dict[str, Any]:
    return {"company_name": op.company_name, "sender_name": op.sender_name, "website": op.website, "offer": op.offer, "tone": op.tone, "knowledge": op.knowledge, "default_country": op.default_country,
            "timezone": op.timezone, "active_from": op.active_from, "active_to": op.active_to}


@router.get("/api/agent/business-profile")
def business_get(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _business_out(og.profile_of(db, ctx.tenant.id))


@router.patch("/api/agent/business-profile")
def business_patch(body: BusinessIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    op = og.profile_of(db, ctx.tenant.id)
    data = body.model_dump(exclude_unset=True)
    if "tone" in data:
        try:
            _tone(data["tone"])
        except ValueError as e:
            raise HTTPException(422, str(e))
    if data.get("timezone"):
        try:
            ZoneInfo(data["timezone"])
        except Exception:  # noqa: BLE001
            raise HTTPException(422, "unknown timezone (use a name like Asia/Karachi)")
    if data.get("default_country"):
        data["default_country"] = data["default_country"].upper()
    if data.get("website"):
        site = data["website"].strip()
        data["website"] = site if site.lower().startswith(("http://", "https://")) else "https://" + site
    for k, v in data.items():
        if v is not None:
            setattr(op, k, v.strip() if isinstance(v, str) else v)
    db.commit()
    _audit(db, ctx, "outreach.profile", ", ".join(sorted(data)))
    return _business_out(op)


class OutreachIn(BaseModel):
    daily_limit: int | None = Field(default=None, ge=1, le=500)
    batch_size: int | None = Field(default=None, ge=1, le=20)
    delay_min: int | None = Field(default=None, ge=30, le=900)
    delay_max: int | None = Field(default=None, ge=30, le=900)
    followups_enabled: bool | None = None
    followup_day1: int | None = Field(default=None, ge=1, le=30)
    followup_day2: int | None = Field(default=None, ge=1, le=60)


def _outreach_out(op: Any) -> dict[str, Any]:
    return {"daily_limit": op.daily_limit, "batch_size": op.batch_size, "delay_min": op.delay_min, "delay_max": op.delay_max, "followups_enabled": op.followups_enabled,
            "followup_day1": op.followup_day1, "followup_day2": op.followup_day2,
            "read_only": {"dry_run": op.dry_run, "require_approval": op.require_approval, "auto_run": op.auto_run, "auto_reply": op.auto_reply,
                          "note": "These switches are changed by the user in the dashboard (dry_run: see cf_go_live)."}}


@router.get("/api/agent/outreach-settings")
def outreach_get(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _outreach_out(og.profile_of(db, ctx.tenant.id))


@router.patch("/api/agent/outreach-settings")
def outreach_patch(body: OutreachIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    op = og.profile_of(db, ctx.tenant.id)
    data = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if "daily_limit" in data:
        data["daily_limit"] = min(data["daily_limit"], ctx.tenant.plan.max_msgs_day)      # never above what the plan allows
    new_min, new_max = data.get("delay_min", op.delay_min), data.get("delay_max", op.delay_max)
    if new_min > new_max:
        raise HTTPException(422, "delay_min cannot be larger than delay_max")
    for k, v in data.items():
        setattr(op, k, v)
    db.commit()
    _audit(db, ctx, "outreach.settings", ", ".join(sorted(data)))
    return _outreach_out(op)


class GoLiveIn(BaseModel):
    approval_id: str = Field(default="", max_length=40)


@router.post("/api/agent/go-live")
def go_live(body: GoLiveIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Dry-run off = messages really go out. Done at once only when the user allowed it while connecting the app (scope outreach:golive); otherwise the user approves on a web page."""
    op = og.profile_of(db, ctx.tenant.id)
    if not op.dry_run:
        return {"live": True, "message": "The workspace is already live."}
    ag = _agent(db)
    if "outreach:golive" not in ag.scopes and not consume_approval(db, ctx, body.approval_id, "go_live", {}):
        return need_approval(db, ctx, "go_live", {}, "Switch this workspace from test mode (dry-run) to LIVE: approved messages will really be sent to your leads' WhatsApp numbers, within your daily limits.")
    op.dry_run = False
    db.commit()
    _audit(db, ctx, "outreach.golive")
    return {"live": True, "message": "The workspace is live. Messages you approve will be sent, paced by the warm-up and daily limits."}


# ---------------------------------------------------------------- numbers: pairing code, QR link, delete
def _own_number(db: Session, ctx: TCtx, instance_id: str) -> Instance:
    inst = db.query(Instance).filter(Instance.id == instance_id, Instance.tenant_id == ctx.tenant.id).first()
    if inst is None:
        raise HTTPException(404, "number not found")
    return inst


class PairIn(BaseModel):
    phone: str = Field(min_length=6, max_length=40)


@router.post("/api/agent/numbers/{instance_id}/pairing-code")
async def pairing_code(instance_id: str, body: PairIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """An 8-letter code the user types into WhatsApp (Linked devices > Link with phone number): no picture, nothing that rotates every 20 seconds."""
    inst = _own_number(db, ctx, instance_id)
    digits, _cc = normalize_phone(body.phone, og.profile_of(db, ctx.tenant.id).default_country or "PK")
    if not (6 <= len(digits) <= 15):
        raise HTTPException(422, "Give the phone number of the WhatsApp account that will be linked, with the country code (for example +92 300 1234567).")
    if inst.status == "ready":
        raise HTTPException(409, "This number is already connected.")
    last: wa.WAError | None = None
    for attempt in range(4):
        try:
            if inst.status in ("created", "disconnected", "failed") or attempt:
                await wa.start_session(inst.openwa_id or "")
                await asyncio.sleep(2.0)
            res = await wa.request_pairing_code(inst.openwa_id or "", digits)
            code = str(res.get("pairingCode") or (res.get("data") or {}).get("pairingCode") or "")
            if code:
                return {"pairing_code": code, "phone": digits, "next": "Tell the user: on the phone open WhatsApp > Settings > Linked devices > Link a device > Link with phone number instead, and type this code. Then check cf_get_number_status."}
        except wa.WAError as e:
            last = e
            if e.status in (409, 422):
                break
    raise HTTPException(409, f"The code could not be made yet ({str(last)[:120] if last else 'try again in a few seconds'}). Try again in a few seconds, or use the QR code.")


@router.post("/api/agent/numbers/{instance_id}/qr-link")
def qr_link(instance_id: str, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _own_number(db, ctx, instance_id)
    token = secrets.token_urlsafe(24)
    rds.set(f"qrlink:{_sha(token)}", json.dumps({"tid": ctx.tenant.id, "iid": inst.id}), ex=QR_TTL)
    return {"url": f"{core.issuer()}/#qr?t={token}", "expires_in_s": QR_TTL, "next": "Give the user this link: the page shows the QR code and refreshes it by itself. They scan it with WhatsApp > Linked devices."}


@router.get("/api/qr-page/{token}")
async def qr_page(token: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The data of the QR page. No login: the link itself is the secret (5 minutes, one number, nothing else can be reached with it)."""
    _throttle(f"qrpage:{_client_ip(request)}", 120, 60)
    raw = rds.get(f"qrlink:{_sha(token[:100])}")
    data = json.loads(raw) if raw else None
    inst = db.query(Instance).filter(Instance.id == data["iid"], Instance.tenant_id == data["tid"]).first() if data else None
    if inst is None:
        raise HTTPException(404, "This link expired. Ask your assistant for a new one.")
    await instances_router._refresh(db, inst)
    qr = None
    if inst.status in ("created", "disconnected", "failed"):
        try:
            await wa.start_session(inst.openwa_id or "")
        except wa.WAError:
            pass
    elif inst.status == "qr_ready":
        try:
            qr = (await wa.get_qr(inst.openwa_id or "")).get("qrCode")
        except wa.WAError:
            qr = None
    return {"status": inst.status, "qr": qr, "phone": inst.phone if inst.status == "ready" else "", "label": inst.label}


class DeleteNumberIn(BaseModel):
    approval_id: str = Field(default="", max_length=40)


@router.post("/api/agent/numbers/{instance_id}/delete")
async def delete_number(instance_id: str, body: DeleteNumberIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _own_number(db, ctx, instance_id)
    args = {"instance_id": inst.id}
    if not consume_approval(db, ctx, body.approval_id, "delete_number", args):
        return need_approval(db, ctx, "delete_number", args, f"Delete the WhatsApp number '{inst.label}'{' (+' + inst.phone + ')' if inst.phone else ''}. Its stored chats go too and the QR code must be scanned again to reconnect it.")
    try:
        await wa.delete_session(inst.openwa_id or "")
    except wa.WAError as e:
        if e.status != 404:
            raise HTTPException(502, f"WhatsApp gateway: {str(e)[:150]}")
    label = inst.label
    db.delete(inst)
    _audit(db, ctx, "instance.delete", label)
    return {"deleted": True}


# ---------------------------------------------------------------- sending, within bounds
class ApproveIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=20)


@router.post("/api/agent/drafts/approve")
def approve_drafts(body: ApproveIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Approve up to 20 drafts at a time. The dashboard's own checks apply (dry-run, a connected number) and so do the warm-up cap, the daily limit and the plan quota when the worker sends."""
    from . import drafts as drafts_router
    res = drafts_router.approve(drafts_router.IdsIn(ids=body.ids), ctx=ctx, db=db)
    _audit(db, ctx, "drafts.approve", f"{res.get('approved', 0)} of {len(body.ids)}")
    return {**res, "note": "They are sent one by one, paced by the delay settings, the warm-up cap of the number and the daily limit."}


class BulkAgentIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=200)
    action: str = Field(pattern="^(hold|release)$")


@router.post("/api/agent/leads/bulk")
def leads_bulk(body: BulkAgentIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return leads_router.bulk(leads_router.BulkIn(ids=body.ids, action=body.action), ctx=ctx, db=db)


# ---------------------------------------------------------------- WhatsApp Status
@router.post("/api/agent/status/draft", status_code=201)
async def status_draft(body: status_router.PostIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A Status post saved as a DRAFT, whatever the body says (the dashboard route can also schedule or post: for an agent that is a separate, riskier step)."""
    style = body.style if body.style in ("card", "ai") else "card"                # "own" needs a picture the person uploaded: an agent cannot
    s = await se.create_post(db, ctx.tenant, {**body.model_dump(), "action": "draft"}, action="draft", scheduled_at=body.scheduled_at, style=style)
    _audit(db, ctx, "status.create", s.id)
    return {"post": se.post_out(s)}


class PostPatch(BaseModel):
    headline: str | None = Field(default=None, max_length=120)
    sub: str | None = Field(default=None, max_length=160)
    badge: str | None = Field(default=None, max_length=14)
    cta: str | None = Field(default=None, max_length=40)
    caption: str | None = Field(default=None, max_length=900)
    link: str | None = Field(default=None, max_length=200)
    btn_link: str | None = Field(default=None, max_length=300)
    template: str | None = Field(default=None, max_length=30)


@router.get("/api/agent/status/posts/{post_id}")
def status_post_get(post_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"post": se.post_out(se.get_post(db, ctx.tenant.id, post_id))}


@router.patch("/api/agent/status/posts/{post_id}")
async def status_post_edit(post_id: str, body: PostPatch, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Changes only the fields that are passed (the dashboard's edit sends the whole form and would reset the others) and keeps the post's picture as it is."""
    s = se.get_post(db, ctx.tenant.id, post_id)
    data = body.model_dump(exclude_none=True)
    if not data:
        return {"post": se.post_out(s), "changed": False}
    style = "own" if (s.bg_key and s.bg_is_upload) else ("ai" if s.bg_key else "card")
    s = await se.update_post(db, ctx.tenant, post_id, data, style=style)
    _audit(db, ctx, "status.update", post_id)
    return {"post": se.post_out(s), "changed": True}


class BrandIn(BaseModel):
    accent: str | None = Field(default=None, max_length=9)
    dark: str | None = Field(default=None, max_length=9)
    ink: str | None = Field(default=None, max_length=9)
    footer: str | None = Field(default=None, max_length=160)
    button_text: str | None = Field(default=None, max_length=40)
    button_link: str | None = Field(default=None, max_length=300)
    wa_number: str | None = Field(default=None, max_length=40)
    wa_text: str | None = Field(default=None, max_length=120)
    templates: str | None = Field(default=None, max_length=300)
    offers: str | None = Field(default=None, max_length=2000)
    language: str | None = Field(default=None, max_length=12)
    image_style: str | None = Field(default=None, max_length=8)


@router.patch("/api/agent/status/brand")
def status_brand(body: BrandIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The brand kit only (colours, footer, button, offers, language, designs). The audience lists, autopilot and the AI spending limits are the owner's, in the dashboard."""
    data = body.model_dump(exclude_unset=True)
    if not data:
        return status_router._profile_out(se.get_profile(db, ctx.tenant.id))
    p = se.update_profile(db, ctx.tenant.id, ctx.tenant.plan_id, data)
    _audit(db, ctx, "status.profile", "brand kit")
    return status_router._profile_out(p)


class AutopilotIn(BaseModel):
    auto: bool | None = None
    times: str | None = Field(default=None, max_length=40)
    per_day: int | None = Field(default=None, ge=1, le=5)
    approval_id: str = Field(default="", max_length=40)


@router.patch("/api/agent/status/autopilot")
def status_autopilot(body: AutopilotIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Autopilot posts a Status by itself at set times. With review on (the default) every post waits for a person: the agent may switch it on. If posts would go out WITHOUT review
    the user has to approve switching it on, on a web page. The review/auto switch itself, the audience and the AI spending are not the agent's to change."""
    p = se.get_profile(db, ctx.tenant.id)
    if body.auto is True and not p.auto and p.approval == "auto":
        args = {"auto": True, "times": body.times or "", "per_day": body.per_day or 0}
        if not consume_approval(db, ctx, body.approval_id, "status_autopilot", args):
            return need_approval(db, ctx, "status_autopilot", args, "Switch Status autopilot ON with posts going out WITHOUT review: it will post to your WhatsApp Status by itself at the set times.")
    data = {k: v for k, v in (("auto", body.auto), ("times", body.times), ("per_day", body.per_day)) if v is not None}
    p = se.update_profile(db, ctx.tenant.id, ctx.tenant.plan_id, data)
    _audit(db, ctx, "status.profile", "autopilot")
    return {**status_router._profile_out(p), "note": "Posts wait for review." if p.approval == "review" else "Posts go out without review."}


# ---------------------------------------------------------------- chats and groups
class AgentChatSendIn(BaseModel):
    instanceId: str = Field(max_length=64)
    chatId: str = Field(min_length=3, max_length=80)
    text: str = Field(min_length=1, max_length=2000)
    quotedId: str = Field(default="", max_length=120)


@router.post("/api/agent/chats/send", status_code=201)
async def chat_send(body: AgentChatSendIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Writes in a chat that already exists. Unlike the chat box (a person is typing), an agent's message honours test mode: nothing leaves while dry-run is on."""
    if og.profile_of(db, ctx.tenant.id).dry_run:
        raise HTTPException(409, "The workspace is in test mode (dry-run), so an app cannot send chat messages yet. The user can switch to live with cf_go_live (they approve it on a web page).")
    res = await chats_router.chat_send_text(chats_router.SendIn(instanceId=body.instanceId, chatId=body.chatId, text=body.text, quotedId=body.quotedId), ctx=ctx, db=db)
    _audit(db, ctx, "chats.agent_send", f"{body.chatId[:40]}")
    return res


class AgentAiIn(BaseModel):
    instanceId: str = Field(max_length=64)
    mode: str = Field(pattern="^(off|personal|groups|all)$")
    groups_all: bool = False
    instructions: str | None = Field(default=None, max_length=1500)
    approval_id: str = Field(default="", max_length=40)


@router.post("/api/agent/chats/ai")
def chat_ai(body: AgentAiIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Switch the chat AI auto-reply. OFF is always allowed. ON makes the number answer people by itself, so the user approves it on a web page (what, where, which instructions)."""
    inst = chats_router._inst(db, ctx, body.instanceId)
    keep = inst.ai_instructions if body.instructions is None else body.instructions
    if body.mode == "off":
        return chats_router.ai_set(chats_router.AiSettingsIn(instanceId=inst.id, mode="off", groupsAll=False, instructions=keep or "", confirm=False), ctx=ctx, db=db)
    args = {"instance": inst.id, "mode": body.mode, "groups_all": body.groups_all, "instructions": keep or ""}
    if not consume_approval(db, ctx, body.approval_id, "chat_ai_on", args):
        where = {"personal": "personal chats", "groups": "groups", "all": "personal chats and groups"}[body.mode]
        return need_approval(db, ctx, "chat_ai_on", args, f"Let the AI answer {where} BY ITSELF from the number {inst.label}{' (every group message)' if body.groups_all else ''}. It will send WhatsApp messages without asking you each time.")
    return chats_router.ai_set(chats_router.AiSettingsIn(instanceId=inst.id, mode=body.mode, groupsAll=body.groups_all, instructions=keep or "", confirm=True), ctx=ctx, db=db)



# ---------------------------------------------------------------- Status: web photos, AI pictures, story video and sending (the same code as the in-app Status agent, behind the owner's approval)
class IdeaIn(BaseModel):
    headline: str = Field(default="", max_length=120)
    sub: str = Field(default="", max_length=160)
    badge: str = Field(default="", max_length=14)
    cta: str = Field(default="", max_length=40)
    caption: str = Field(default="", max_length=900)


class WebPicturesIn(BaseModel):
    idea: IdeaIn
    query: str = Field(default="", max_length=120)         # 2-4 English keywords, or
    url: str = Field(default="", max_length=500)           # a picture / page link the owner gave
    count: int = Field(default=4, ge=1, le=6)
    branded: bool = True


@router.post("/api/agent/status/web-pictures")
async def status_web_pictures(body: WebPicturesIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Free-to-use photos (CC0 / public domain / CC BY: Wikimedia Commons, Openverse) or the one picture of a link, each as the finished post. Free: no credits."""
    if not body.query.strip() and not body.url.strip():
        raise HTTPException(422, "Give query (2-4 English keywords) or url (a picture or page link).")
    found = await webpics.find(db, ctx.tenant, body.idea.model_dump(), query=body.query, url=body.url, count=body.count, branded=body.branded)
    _audit(db, ctx, "status.agent.webpics", (body.url or body.query)[:200])
    return {"candidates": [{k: c.get(k) for k in ("id", "title", "credit", "license", "source", "page")} for c in found["candidates"]], "note": found.get("note", ""), "template": found["template"],
            "idea": found["idea"], "keptMinutes": found["ttlMinutes"]}


@router.get("/api/agent/status/candidates/{cid}/image")
def status_candidate_image(cid: str, ctx: TCtx = Depends(need_role("viewer"))) -> Response:
    """The finished-post preview of a picture that was found or made and is not a draft yet (kept 2 hours)."""
    raw = rds.get(f"status:cand:{ctx.tenant.id}:{cid[:40]}:thumb")
    if not raw or not str(raw).startswith("data:image/jpeg;base64,"):
        raise HTTPException(404, "That picture is no longer kept (pictures are kept for 2 hours). Search or make them again.")
    return Response(content=base64.b64decode(str(raw).split(",", 1)[1]), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class SaveCandidatesIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=3)
    idea: IdeaIn
    branded: bool = True
    template: str = Field(default="", max_length=30)


@router.post("/api/agent/status/candidates/save", status_code=201)
async def status_save_candidates(body: SaveCandidatesIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The chosen pictures become DRAFT posts (a CC BY author is credited in the caption). Nothing is posted."""
    posts = await studio.use_pictures(db, ctx.tenant, {"idea": body.idea.model_dump()}, [x[:40] for x in body.ids], branded=body.branded, template=body.template if body.template in render.TEMPLATES else "")
    _audit(db, ctx, "status.agent.save", ",".join(p.id for p in posts))
    return {"posts": [se.post_out(p) for p in posts]}


def _facts(*rows: tuple[str, Any]) -> list[list[str]]:
    return [[k, str(v)] for k, v in rows if v not in ("", None)]


class PictureIn(BaseModel):
    title: str = Field(default="", max_length=60)
    prompt: str = Field(min_length=3, max_length=600)


class MakePicturesIn(BaseModel):
    idea: IdeaIn
    images: list[PictureIn] = Field(min_length=1, max_length=ai.PLAN_MAX_IMAGES)
    branded: bool = True
    template: str = Field(default="", max_length=30)
    approval_id: str = ""


@router.post("/api/agent/status/pictures")
async def status_make_pictures(body: MakePicturesIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """AI pictures (they cost credits). First call: the owner is asked (the approval page shows the prompts and the price). After they approve, repeat with approval_id: a job is queued."""
    pl = ai.normalize_plan({"idea": body.idea.model_dump(), "images": [i.model_dump() for i in body.images]}, "picture")
    if not pl["idea"]["headline"] or not pl["images"]:
        raise HTTPException(422, "A pictures plan needs idea.headline and at least one image prompt.")
    _op, p, _c = studio._context(db, ctx.tenant)
    lim = studio.limits(db, ctx.tenant, p, "picture")
    if lim["problem"]:
        raise se.StatusError(402, lim["problem"])
    if len(pl["images"]) > lim["maxImages"]:
        raise se.StatusError(402, f"At most {lim['maxImages']} picture(s) can be made now (credits and limits). Ask for fewer.")
    tpl = body.template if body.template in render.TEMPLATES else se.pick_template(pl["idea"], p, seed=pl["idea"]["headline"])        # the same words, the same design: the approval below is bound to these exact arguments
    args = {"idea": pl["idea"], "images": pl["images"], "branded": body.branded, "template": tpl}
    credits = len(pl["images"]) * int(lim["imageCredits"])
    if not consume_approval(db, ctx, body.approval_id, "status_pictures", args):
        details = {"title": f"Make {len(pl['images'])} AI picture(s) for your Status", "credits": credits, "creditsLeft": lim["creditsLeft"],
                   "facts": _facts(("Headline", pl["idea"]["headline"]), ("Second line", pl["idea"]["sub"]), ("Caption", pl["idea"]["caption"]), ("Look", "branded post (words + colours + logo)" if body.branded else "the picture alone")),
                   "sections": [{"heading": "The pictures", "items": [f"{x['title']}: {x['prompt']}" for x in pl["images"]]}]}
        return need_approval(db, ctx, "status_pictures", args, f"Make {len(pl['images'])} AI picture(s) for '{pl['idea']['headline'][:60]}': about {credits} of your {lim['creditsLeft']} AI credits.", details)
    job = agent_jobs.enqueue(db, ctx.tenant.id, _agent(db).grant_id, "pictures", {**args, "round": 0})
    _audit(db, ctx, "status.agent.pictures", job.id)
    return {"status": "queued", "job_id": job.id, "next": "It takes about a minute. Ask cf_status_job until it is done, then show the pictures."}


class SceneIn(BaseModel):
    title: str = Field(default="", max_length=60)
    prompt: str = Field(min_length=3, max_length=700)
    seconds: int = Field(default=5, ge=1, le=60)
    say: str = Field(default="", max_length=240)


class OutroIn(BaseModel):
    headline: str = Field(default="", max_length=60)
    cta: str = Field(default="", max_length=50)
    contact: str = Field(default="", max_length=90)
    say: str = Field(default="", max_length=120)


class VideoPlanIn(BaseModel):
    idea: IdeaIn
    style_anchor: str = Field(default="", max_length=600)
    scenes: list[SceneIn] = Field(min_length=2, max_length=vs.MAX_SCENES)
    outro: OutroIn | None = None


class MakeVideoIn(BaseModel):
    plan: VideoPlanIn
    voice: Literal["none", "en_m", "en_f", "ur_m"] = "none"
    brand: Literal["logo", "name", "none"] = "name"
    approval_id: str = ""


@router.post("/api/agent/status/video")
async def status_make_video(body: MakeVideoIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A story video (2-4 scenes, a closing card, the logo or the company name, optionally a voice-over). It costs credits: the owner approves the plan and the price first (approval page), then repeat with approval_id: a job is queued."""
    _op, p, _c = studio._context(db, ctx.tenant)
    b = cre.budget(db, ctx.tenant, p)
    if not b["available"]:
        raise se.StatusError(503, "AI Creativity is not set up on this server yet.")
    if not b["videosAllowed"]:
        raise se.StatusError(402, "Videos are not included in this plan or are switched off (Status > Brand kit).")
    if not video_compose.available():
        raise se.StatusError(503, "Video editing (ffmpeg) is not installed on this server yet.")
    brand = body.brand
    if brand == "logo" and video_compose.logo_png(ctx.tenant.logo_data) is None:
        brand = "name"                                                           # no (readable) logo uploaded: the company name is shown instead
    plan = vs.clean_plan({**body.plan.model_dump(), "voice": body.voice, "brand": brand})
    credits = vs.credits_for(plan) + vs.voice_credits_for(plan)
    if credits > int(b["creditsLeft"]):
        raise se.StatusError(402, f"This video would cost about {credits} credits and only {b['creditsLeft']} are left this month. Use fewer or shorter scenes.")
    if not consume_approval(db, ctx, body.approval_id, "status_video", plan):
        lines = vs.spoken_lines(plan)
        details = {"title": f"Make a {vs.total_seconds(plan)} second story video ({len(plan['scenes'])} scenes + a closing card)", "credits": credits, "creditsLeft": b["creditsLeft"],
                   "facts": _facts(("Headline", plan["idea"]["headline"]), ("Voice", glbgpt_label(plan["voice"]) if plan["voice"] != "none" else "no voice (silent)"),
                                   ("Branding", {"logo": "your logo", "name": "your company name", "none": "none"}[plan["brand"]]), ("Closing card", (plan.get("outro") or {}).get("headline")),
                                   ("Voice credits", vs.voice_credits_for(plan) or "")),
                   "sections": [{"heading": "The scenes", "items": [f"{i + 1}. {s['title']} ({s['seconds']} s): {s['prompt']}" + (f"  — says: “{lines[i]}”" if lines and lines[i] else "") for i, s in enumerate(plan["scenes"])]}]}
        return need_approval(db, ctx, "status_video", plan, f"Make a {vs.total_seconds(plan)} s story video '{plan['idea']['headline'][:50]}' ({len(plan['scenes'])} scenes, voice: {plan['voice']}, branding: {plan['brand']}): about {credits} of your {b['creditsLeft']} AI credits.", details)
    job = agent_jobs.enqueue(db, ctx.tenant.id, _agent(db).grant_id, "video", plan)
    _audit(db, ctx, "status.agent.video", job.id)
    return {"status": "queued", "job_id": job.id, "next": "It takes 1 to 4 minutes. Ask cf_status_job every 20-30 seconds until it is done."}


def glbgpt_label(voice: str) -> str:
    from .. import glbgpt
    return glbgpt.VOICE_LABELS.get(voice, voice)


@router.get("/api/agent/status/jobs/{job_id}")
def status_job(job_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    j = db.query(AgentJob).filter(AgentJob.id == job_id[:40], AgentJob.tenant_id == ctx.tenant.id).first()
    if j is None:
        raise HTTPException(404, "job not found")
    return agent_jobs.job_out(j)


class PublishIn(BaseModel):
    post_id: str = Field(max_length=40)
    destination: Literal["status", "both", "groups"]
    when: datetime | None = None                                     # None = right now
    instance_id: str = Field(default="", max_length=40)
    chat_ids: list[str] = Field(default_factory=list, max_length=100)
    approval_id: str = ""


@router.post("/api/agent/status/publish")
async def status_publish(body: PublishIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Send a finished DRAFT to the owner's Status and/or to groups and people (a picture and its caption; a video goes to the Status only). The owner approves the post, the chats and the time first."""
    ag = _agent(db)
    wants_groups = body.destination in ("both", "groups")
    if wants_groups and "chats:send" not in ag.scopes:
        raise HTTPException(403, "Sending to groups also needs the chats:send permission. Ask the owner to reconnect the app with it, or send to the Status only.")
    s = se.get_post(db, ctx.tenant.id, body.post_id)
    if s.state not in ("draft", "scheduled", "failed"):
        raise se.StatusError(409, f'A "{s.state}" post cannot be sent again from here.')
    if wants_groups and s.kind == "video":
        raise se.StatusError(422, "A video can only go to the Status for now: groups get pictures and text. Use destination 'status'.")
    now = _now()
    when = body.when if (body.when is None or body.when.tzinfo) else body.when.replace(tzinfo=timezone.utc)
    when = when if (when is not None and when > now + timedelta(minutes=1)) else None
    view: dict[str, Any] | None = None
    chat_ids = list(dict.fromkeys(body.chat_ids))
    if wants_groups:
        if not chat_ids or not body.instance_id:
            raise se.StatusError(422, "Choose the number (instance_id) and at least one group or person (chat_ids: cf_list_groups / cf_list_chats).")
        view = pub.audience_view(db, ctx.tenant, body.instance_id, chat_ids)               # also proves that the number and every chat are the owner's own
    args = {"post_id": s.id, "destination": body.destination, "when": when.isoformat() if when else "now", "instance_id": body.instance_id if wants_groups else "", "chat_ids": chat_ids if wants_groups else []}
    if not consume_approval(db, ctx, body.approval_id, "status_publish", args):
        names = [f"{t['name']} ({'group' if t['kind'] == 'group' else 'person'}{', skipped: only admins can post' if t['skip'] else ''})" for t in (view or {}).get("targets", [])]
        details = {"title": f"Send “{s.headline or 'this post'}” " + {"status": "to your WhatsApp Status", "groups": "to groups", "both": "to your Status and to groups"}[body.destination], "postId": s.id,
                   "facts": _facts(("When", when.isoformat() if when else "right now"), ("Post", s.headline), ("Caption", (s.caption or "")[:200]), ("Number", (view or {}).get("number"))),
                   "sections": ([{"heading": f"Chats ({len(names)})", "items": names}] if names else []), "warnings": (view or {}).get("warnings", [])}
        return need_approval(db, ctx, "status_publish", args, f"Send '{(s.headline or 'this post')[:60]}' to " + {"status": "your Status", "groups": f"{len(names)} chat(s)", "both": f"your Status and {len(names)} chat(s)"}[body.destination]
                             + (f" at {when.isoformat()}" if when else " right now") + ".", details)
    res = await pub.publish(db, ctx.tenant, ctx.user.id, post_id=s.id, destination=body.destination, when=when, instance_id=body.instance_id, chat_ids=chat_ids)
    _audit(db, ctx, "status.agent.publish", f"{body.destination} {res['when']}")
    return res
