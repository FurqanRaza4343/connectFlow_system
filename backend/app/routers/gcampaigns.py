"""Group campaigns API (Chats & groups > Campaigns): a repeating post to WhatsApp groups and chosen people: list, create, edit, pause / resume, skip the next run, send now, delete.
The sending itself is done by the group-send worker (app/groupsend.py): a campaign only decides WHEN a job is made and WHICH post it carries (app/gcampaign.py)."""
from datetime import date, datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import access, assetlib, gcampaign as gc, groupsend as gs
from ..config import settings
from ..db import get_db
from ..deps import TCtx, need_role
from ..models import AuditLog, GroupCampaign, GroupSend, Instance
from ..outreach import profile_of

router = APIRouter(prefix="/api/group-campaigns", tags=["group-campaigns"])

MAX_CAMPAIGNS = 20


class TargetIn(BaseModel):
    chatId: str = Field(default="", max_length=80)       # an existing group / chat
    phone: str = Field(default="", max_length=40)        # or a person's number (with the country code)
    name: str = Field(default="", max_length=120)


class PostIn(BaseModel):
    text: str = Field(default="", max_length=4096)
    assetId: str | None = Field(default=None, max_length=36)


class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    instanceId: str = Field(max_length=64)
    posts: list[PostIn] = Field(min_length=1, max_length=gc.MAX_POSTS)
    targets: list[TargetIn] = Field(min_length=1, max_length=gc.MAX_TARGETS_HARD)
    sendTime: str = "10:00"
    timezone: str | None = Field(default=None, max_length=40)     # the time zone of sendTime; empty = the workspace's
    days: list[int] = Field(default_factory=lambda: list(range(7)), max_length=7)
    startDate: date | None = None
    endDate: date | None = None
    repeat: bool = True
    gapMin: int | None = Field(default=None, ge=5, le=900)
    gapMax: int | None = Field(default=None, ge=5, le=900)
    alsoStatus: bool = False         # every run also posts the same post as a WhatsApp Status (shown to the contacts, not to the groups)


def _iso(d: datetime | date | None) -> str | None:
    return d.isoformat() if d else None


def _inst(db: Session, ctx: TCtx, instance_id: str) -> Instance:
    inst = db.query(Instance).filter(Instance.id == instance_id, Instance.tenant_id == ctx.tenant.id).first()
    if inst is None:
        raise HTTPException(404, "number not found")
    return inst


def _own(db: Session, ctx: TCtx, cid: str) -> GroupCampaign:
    c = db.query(GroupCampaign).filter(GroupCampaign.id == cid, GroupCampaign.tenant_id == ctx.tenant.id).first()
    if c is None:
        raise HTTPException(404, "campaign not found")
    return c


def _audit(db: Session, ctx: TCtx, action: str, detail: str) -> None:
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action=action, detail=detail[:300]))


# ---------------------------------------------------------------- reading
def _out(db: Session, c: GroupCampaign, label: str, missing: set[str], now: datetime) -> dict[str, Any]:
    posts = c.posts or []
    ups = gc.upcoming(len(posts), c.next_index, c.repeat, c.send_time, c.days or [], c.tz, c.start_date, c.end_date, c.next_run_at, now, 10) if c.status == "active" else []
    targets = c.targets or []
    return {"id": c.id, "name": c.name, "status": c.status, "instanceId": c.instance_id, "instanceLabel": label,
            "posts": [{"text": p.get("text") or "", "assetId": p.get("assetId"), "missing": bool(p.get("assetId") and p["assetId"] in missing)} for p in posts],
            "targets": targets, "groups": sum(1 for t in targets if t.get("kind") == "group"), "people": sum(1 for t in targets if t.get("kind") != "group"),
            "sendTime": c.send_time, "days": c.days or [], "timezone": c.tz, "startDate": _iso(c.start_date), "endDate": _iso(c.end_date), "repeat": c.repeat,
            "gapMin": c.gap_min, "gapMax": c.gap_max, "alsoStatus": c.also_status, "nextPost": gc.slot_index(len(posts), c.next_index, c.repeat), "runs": c.runs,
            "nextRunAt": _iso(c.next_run_at), "lastRunAt": _iso(c.last_run_at), "lastNote": c.last_note, "createdAt": _iso(c.created_at), "upcoming": ups}


def _missing_assets(db: Session, tenant_id: str, rows: list[GroupCampaign]) -> set[str]:
    ids = list({p["assetId"] for c in rows for p in (c.posts or []) if p.get("assetId")})
    have = {a.id for a in assetlib.assets_by_ids(db, tenant_id, ids)} if ids else set()
    return set(ids) - have


def _limits(db: Session, ctx: TCtx) -> dict[str, Any]:
    return {"maxTargets": gc.max_targets(), "maxPosts": gc.MAX_POSTS, "maxCampaigns": MAX_CAMPAIGNS, "dailyMax": settings.group_send_daily_max, "gapFloor": max(5, settings.group_send_gap_min_floor),
            "dryRun": gs._dry_run(db, ctx.tenant.id), "timezone": gc.tz_of_tenant(db, ctx.tenant.id), "captionMax": gc.MAX_CAPTION, "textMax": gs.MAX_TEXT, "statusTextMax": gs.STATUS_TEXT_MAX}


@router.get("")
def list_campaigns(instance_id: str = "", ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    q = db.query(GroupCampaign).filter(GroupCampaign.tenant_id == ctx.tenant.id)
    if instance_id:
        q = q.filter(GroupCampaign.instance_id == instance_id)
    rows = q.order_by(GroupCampaign.created_at.desc()).limit(100).all()
    labels = {i.id: i.label for i in db.query(Instance).filter(Instance.tenant_id == ctx.tenant.id).all()}
    missing = _missing_assets(db, ctx.tenant.id, rows)
    now = datetime.now(timezone.utc)
    return {"items": [_out(db, c, labels.get(c.instance_id, "?"), missing, now) for c in rows], "limits": _limits(db, ctx)}


def _runs(db: Session, c: GroupCampaign) -> list[dict[str, Any]]:
    jobs = db.query(GroupSend).filter(GroupSend.campaign_id == c.id).order_by(GroupSend.created_at.desc()).limit(20).all()
    return [{"id": j.id, "at": _iso(j.created_at), "status": j.status, "total": j.total, "sent": j.sent, "failed": j.failed, "skipped": j.skipped, "note": j.note, "postIndex": j.post_index,
             "finishedAt": _iso(j.finished_at), "didNotRun": j.total == 0, "statusNote": j.status_note, "statusPostId": j.status_post_id} for j in jobs]


@router.get("/{campaign_id}")
def get_campaign(campaign_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    c = _own(db, ctx, campaign_id)
    inst = db.get(Instance, c.instance_id)
    return {**_out(db, c, inst.label if inst else "?", _missing_assets(db, ctx.tenant.id, [c]), datetime.now(timezone.utc)), "history": _runs(db, c)}


# ---------------------------------------------------------------- checking what the owner typed
def _validated(db: Session, ctx: TCtx, body: CampaignIn) -> dict[str, Any]:
    inst = _inst(db, ctx, body.instanceId)
    hh, mm = gc.parse_time(body.sendTime)
    days = gc.clean_days(body.days)
    if body.startDate and body.endDate and body.endDate < body.startDate:
        raise HTTPException(422, "The end date is before the start date")
    lo, hi = gs.clean_gaps(body.gapMin, body.gapMax)
    region = (profile_of(db, ctx.tenant.id).default_country or "PK").upper()
    return {"inst": inst, "name": body.name.strip(), "posts": gc.clean_posts(db, ctx.tenant.id, body.posts, body.alsoStatus), "targets": gc.clean_targets(db, ctx.tenant, inst, body.targets, region),
            "send_time": f"{hh:02d}:{mm:02d}", "days": days, "start": body.startDate, "end": body.endDate, "repeat": body.repeat,
            "gap_min": lo, "gap_max": hi, "also_status": body.alsoStatus, "tz": gc.check_zone(body.timezone or "") if (body.timezone or "").strip() else gc.tz_of_tenant(db, ctx.tenant.id)}


def _warnings(db: Session, ctx: TCtx, v: dict[str, Any], exclude_id: str | None) -> list[str]:
    return gc.target_warnings(db, ctx.tenant.id, v["inst"], v["targets"], v["also_status"], exclude_id)


class PreviewIn(CampaignIn):
    id: str | None = None          # the campaign being edited (its own targets are not counted twice)


@router.post("/preview")
def preview(body: PreviewIn, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """What the campaign would do, without saving: the next runs (with the post of each), the number's daily budget and the warnings."""
    v = _validated(db, ctx, body)
    now = datetime.now(timezone.utc)
    ups = gc.upcoming(len(v["posts"]), 0, v["repeat"], v["send_time"], v["days"], v["tz"], v["start"], v["end"], None, now, 10)
    if body.id:
        c = _own(db, ctx, body.id)
        ups = gc.upcoming(len(v["posts"]), c.next_index % max(1, len(v["posts"])) if v["repeat"] else min(c.next_index, len(v["posts"])), v["repeat"], v["send_time"], v["days"], v["tz"], v["start"], v["end"], None, now, 10)
    return {"upcoming": ups, "timezone": v["tz"], "warnings": _warnings(db, ctx, v, body.id), "targets": v["targets"], "perRun": len(v["targets"]),
            "budget": {"dailyMax": settings.group_send_daily_max, "sentToday": gs.sent_today(db, v["inst"].id), "others": gc.planned_per_day(db, v["inst"].id, body.id)}}


# ---------------------------------------------------------------- writing
def _apply(c: GroupCampaign, v: dict[str, Any], now: datetime) -> None:
    c.instance_id, c.name, c.posts, c.targets = v["inst"].id, v["name"], v["posts"], v["targets"]
    c.send_time, c.days, c.tz, c.start_date, c.end_date, c.repeat = v["send_time"], v["days"], v["tz"], v["start"], v["end"], v["repeat"]
    c.gap_min, c.gap_max, c.also_status = v["gap_min"], v["gap_max"], v["also_status"]
    n = len(c.posts)
    c.next_index = (c.next_index % n) if c.repeat else min(c.next_index, n)
    c.updated_at = now


def _reschedule(c: GroupCampaign, now: datetime) -> None:
    """After a change: the next run is the first matching moment from now. A finished campaign that has posts and dates left comes back to life."""
    if c.status == "finished":
        if gc.slot_index(len(c.posts), c.next_index, c.repeat) is None:
            return
        c.status = "active"
    if c.status == "active":
        c.next_run_at = gc.next_occurrence(now, c.send_time, c.days, c.tz, c.start_date, c.end_date)
        if c.next_run_at is None:
            c.status = "finished"
            c.last_note = "No run date is left (check the end date)."


@router.post("", status_code=201)
def create_campaign(body: CampaignIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    if access.trial_expired(ctx.tenant):
        raise HTTPException(402, access.TRIAL_ENDED_MSG)
    if db.query(GroupCampaign).filter(GroupCampaign.tenant_id == ctx.tenant.id, GroupCampaign.status != "finished").count() >= MAX_CAMPAIGNS:
        raise HTTPException(422, f"At most {MAX_CAMPAIGNS} unfinished campaigns. Delete or finish one first.")
    v = _validated(db, ctx, body)
    now = datetime.now(timezone.utc)
    c = GroupCampaign(tenant_id=ctx.tenant.id, created_by=ctx.user.id, status="active", created_at=now, next_index=0, runs=0, last_note="")
    _apply(c, v, now)
    _reschedule(c, now)
    if c.status != "active":
        raise HTTPException(422, "No run date is left: check the days and the end date")
    db.add(c)
    _audit(db, ctx, "gcampaign.create", c.name)
    db.commit()
    return get_campaign(c.id, ctx, db)


@router.put("/{campaign_id}")
def update_campaign(campaign_id: str, body: CampaignIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    c = _own(db, ctx, campaign_id)
    v = _validated(db, ctx, body)
    now = datetime.now(timezone.utc)
    _apply(c, v, now)
    _reschedule(c, now)
    _audit(db, ctx, "gcampaign.update", c.name)
    db.commit()
    return get_campaign(c.id, ctx, db)


@router.post("/{campaign_id}/{action}")
def act(campaign_id: str, action: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    if action not in ("pause", "resume", "skip", "run-now"):
        raise HTTPException(404, "unknown action")
    c = _own(db, ctx, campaign_id)
    now = datetime.now(timezone.utc)
    if action == "pause":
        if c.status != "active":
            raise HTTPException(409, f"A {c.status} campaign cannot be paused")
        c.status = "paused"
    elif action == "resume":
        if c.status != "paused":
            raise HTTPException(409, f"A {c.status} campaign cannot be resumed")
        if access.trial_expired(ctx.tenant):
            raise HTTPException(402, access.TRIAL_ENDED_MSG)
        c.status = "active"
        _reschedule(c, now)                                  # no catch-up for the days it was paused
        if c.status != "active":
            raise HTTPException(409, "No run date is left: change the days or the end date first")
    elif action == "skip":
        if c.status != "active" or c.next_run_at is None:
            raise HTTPException(409, "Only an active campaign has a next run to skip")
        was = c.next_run_at
        c.next_run_at = gc.next_occurrence(was, c.send_time, c.days, c.tz, c.start_date, c.end_date)
        c.last_note = f"The run of {was.astimezone(gc.zone_of(c.tz)).strftime('%d %b %H:%M')} was skipped by you."
        if c.next_run_at is None:
            c.status = "finished"
    else:  # run-now
        if c.status == "finished":
            raise HTTPException(409, "This campaign has finished")
        outcome, text = gc.launch(db, c, now)
        if outcome == "busy":
            raise HTTPException(409, "This number is still sending another message to groups. Try again when it has finished (see History).")
        if outcome != "started":
            raise HTTPException(409, text or "Nothing to send")
    c.updated_at = now
    _audit(db, ctx, f"gcampaign.{action}", c.name)
    db.commit()
    return get_campaign(c.id, ctx, db)


@router.delete("/{campaign_id}")
def delete_campaign(campaign_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    c = _own(db, ctx, campaign_id)
    stopped = gc.cancel_jobs_of(db, c.id)
    name = c.name
    db.delete(c)
    _audit(db, ctx, "gcampaign.delete", name)
    db.commit()
    return {"ok": True, "stoppedRuns": stopped}


# kept for the budget line of the editor and the list (one number, one day)
@router.get("/budget/{instance_id}")
def budget(instance_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    _inst(db, ctx, instance_id)
    return gc.sent_summary(db, instance_id)
