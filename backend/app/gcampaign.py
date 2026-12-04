"""Group campaigns: a repeating post to WhatsApp groups (and chosen people) of one number.

A campaign is a schedule (a time of day, the weekdays, optional start / end dates) plus a list of posts (a picture from the media library and/or a text) that
rotate: the 1st run sends post 1, the 2nd run post 2 ... and after the last post it starts again (or stops). Every run becomes an ordinary `GroupSend` job, so
nothing here can bypass the rules of group sending: the gap between two chats, the daily cap per number, the plan's message quota, the gateway's warm-up
limits, dry-run (nothing is sent), groups where only admins may post, and people who sent STOP.

`tick_campaigns` (called by the worker every few seconds) starts the runs that are due. A run that could not start is never silently lost:
  * the number is busy with another send  -> it is retried on the next tick until GRACE has passed;
  * the number is not connected / the picture was removed / the trial ended -> the run is recorded as skipped (history + a notification), the schedule moves on;
  * the system was down for longer than GRACE -> the run is recorded as skipped (the post is NOT sent hours late), the schedule moves on."""
import asyncio
import logging
import random
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import String, cast
from sqlalchemy.orm import Session

from . import access, assetlib, chatlog, groupsend as gs
from .config import settings
from .db import SessionLocal
from .leadtools import normalize_phone
from .models import GroupCampaign, GroupSend, GroupSendItem, Instance, Lead, OutreachProfile, Tenant, WaChat

log = logging.getLogger("gcampaign")

MAX_POSTS = 30
MAX_TARGETS_HARD = 100
GRACE = timedelta(hours=3)
TICK_SECONDS = 15
MAX_CAPTION = 1024


# ---------------------------------------------------------------- pure helpers (unit-tested)
def parse_time(s: str) -> tuple[int, int]:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (s or "").strip())
    if not m:
        raise HTTPException(422, "Choose the time of day like 10:00")
    return int(m.group(1)), int(m.group(2))


def clean_days(days: list[int] | None) -> list[int]:
    out = sorted({int(d) for d in (days if days is not None else range(7)) if isinstance(d, int) and 0 <= d <= 6})
    if not out:
        raise HTTPException(422, "Choose at least one day of the week")
    return out


def check_zone(name: str) -> str:
    """An IANA time zone name the owner chose for a campaign (Asia/Karachi ...), or a clear refusal."""
    n = (name or "").strip()
    try:
        if not n:
            raise ValueError("empty")
        ZoneInfo(n)
    except Exception:  # noqa: BLE001  unknown name, bad characters, missing tz data
        raise HTTPException(422, "Unknown time zone. Choose one from the list, for example Asia/Karachi.") from None
    return n


def zone_of(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def next_occurrence(after: datetime, send_time: str, days: list[int], tz: str, start: date | None, end: date | None) -> datetime | None:
    """The first moment strictly after `after` (UTC) at `send_time` (wall clock in `tz`) on one of `days` (Monday = 0), not before `start` and not after `end`. None = no more runs."""
    zone = zone_of(tz)
    h, m = parse_time(send_time)
    d = after.astimezone(zone).date()
    if start and d < start:
        d = start
    for _ in range(400):
        if end and d > end:
            return None
        if d.weekday() in days:
            cand = datetime(d.year, d.month, d.day, h, m, tzinfo=zone).astimezone(timezone.utc)
            if cand > after:
                return cand
        d += timedelta(days=1)
    return None


def slot_index(n_posts: int, next_index: int, repeat: bool) -> int | None:
    """Which post goes out now. None = the list is used up (a campaign that does not repeat)."""
    if n_posts <= 0:
        return None
    if repeat:
        return next_index % n_posts
    return next_index if next_index < n_posts else None


def upcoming(n_posts: int, next_index: int, repeat: bool, send_time: str, days: list[int], tz: str, start: date | None, end: date | None, first_at: datetime | None,
             now: datetime, count: int = 10) -> list[dict[str, Any]]:
    """The next runs as they will happen: [{at, post}] (post = 0-based index into the posts)."""
    out: list[dict[str, Any]] = []
    at = first_at or next_occurrence(now, send_time, days, tz, start, end)
    idx = next_index
    while at is not None and len(out) < count:
        i = slot_index(n_posts, idx, repeat)
        if i is None:
            break
        out.append({"at": at.isoformat(), "post": i})
        idx += 1
        at = next_occurrence(at, send_time, days, tz, start, end)
    return out


def max_targets() -> int:
    """One run must fit into one day of the number's group-message allowance."""
    return max(1, min(MAX_TARGETS_HARD, max(settings.group_send_daily_max, settings.group_send_max_groups)))


# ---------------------------------------------------------------- validation of what the owner typed
def tz_of_tenant(db: Session, tenant_id: str) -> str:
    p = db.get(OutreachProfile, tenant_id)
    name = (p.timezone if p else "") or "UTC"
    try:
        ZoneInfo(name)
        return name
    except Exception:  # noqa: BLE001
        return "UTC"


def clean_posts(db: Session, tenant_id: str, raw: list[Any], also_status: bool = False) -> list[dict[str, Any]]:
    if not raw:
        raise HTTPException(422, "Add at least one post")
    if len(raw) > MAX_POSTS:
        raise HTTPException(422, f"At most {MAX_POSTS} posts in one campaign")
    ids = [p.assetId for p in raw if p.assetId]
    found = {a.id: a for a in assetlib.assets_by_ids(db, tenant_id, ids)}
    out: list[dict[str, Any]] = []
    for n, p in enumerate(raw, 1):
        text = (p.text or "").strip()
        if p.assetId:
            a = found.get(p.assetId)
            if a is None or a.kind != "image":
                raise HTTPException(422, f"Post {n}: choose a picture from your media library (only pictures can be sent for now)")
            if len(text) > MAX_CAPTION:
                raise HTTPException(422, f"Post {n}: the text can be at most {MAX_CAPTION} characters when a picture is attached (it becomes the caption)")
        elif not text:
            raise HTTPException(422, f"Post {n} is empty: write a text or choose a picture")
        elif len(text) > gs.MAX_TEXT:
            raise HTTPException(422, f"Post {n}: the text can be at most {gs.MAX_TEXT} characters")
        if also_status and len(text) > gs.STATUS_TEXT_MAX:
            raise HTTPException(422, f"Post {n}: a WhatsApp Status text can be at most {gs.STATUS_TEXT_MAX} characters. Shorten the text or untick 'Also post to my Status'.")
        out.append({"text": text, "assetId": p.assetId or None})
    return out


def clean_targets(db: Session, tenant: Tenant, inst: Instance, raw: list[Any], region: str) -> list[dict[str, str]]:
    """Groups (must be in this number's list) and people (an existing chat, or a typed phone number). Duplicates are dropped."""
    candidates = [t.chatId.strip() for t in raw if t.chatId and t.chatId.strip()]
    rows = {c.chat_id: c for c in db.query(WaChat).filter(WaChat.tenant_id == tenant.id, WaChat.instance_id == inst.id, WaChat.chat_id.in_(candidates))} if candidates else {}
    own = re.sub(r"\D", "", inst.phone or "")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for t in raw:
        cid = (t.chatId or "").strip()
        row = rows.get(cid) if cid else None
        if cid.endswith("@g.us"):
            if row is None or row.kind != "group":
                raise HTTPException(422, "A group you chose is not in this number's list. Press 'Refresh groups' and choose again.")
            entry = {"chatId": cid, "name": row.name or "Group", "kind": "group"}
        else:
            if row is not None and row.kind == "individual":
                digits = chatlog.digits_of(cid)
            elif cid.endswith("@c.us"):
                digits = chatlog.digits_of(cid)
            else:
                digits, _ = normalize_phone(t.phone or cid, region)
            if not digits or not (8 <= len(digits) <= 15):
                raise HTTPException(422, f"'{(t.phone or cid)[:40]}' is not a valid WhatsApp number. Write it with the country code, for example +92 300 1234567.")
            if own and digits == own:
                raise HTTPException(422, "That is the number you are sending from. Choose another person.")
            cid = row.chat_id if (row is not None and row.kind == "individual") else f"{digits}@c.us"
            known = rows.get(cid) or db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == cid).first()
            name = (t.name or "").strip() or (known.name if known is not None and known.name else "") or f"+{digits}"
            entry = {"chatId": cid, "name": name[:120], "kind": "individual"}
        if cid in seen:
            continue
        seen.add(cid)
        out.append(entry)
    if not out:
        raise HTTPException(422, "Choose at least one group or person")
    if len(out) > max_targets():
        raise HTTPException(422, f"At most {max_targets()} groups and people in one campaign: the number may send only {settings.group_send_daily_max} group messages a day. Make a second campaign for the rest.")
    return out


# ---------------------------------------------------------------- running
def _record_missed(db: Session, c: GroupCampaign, now: datetime, reason: str) -> None:
    """A run that did not happen is written to the history (a job without groups) and the owner is told."""
    db.add(GroupSend(tenant_id=c.tenant_id, instance_id=c.instance_id, text="", status="cancelled", note=reason[:300], gap_min=c.gap_min, gap_max=c.gap_max, total=0,
                     campaign_id=c.id, post_index=None, finished_at=now))
    c.last_note = reason[:300]
    try:
        from .outreach import notify
        notify(db, c.tenant_id, "info", f"Campaign '{c.name[:60]}' did not run today", reason, link="chats")
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("could not notify about a missed campaign run")


def launch(db: Session, c: GroupCampaign, now: datetime) -> tuple[str, str]:
    """Start one run: make the job for the next post. Returns (outcome, text): started (job id) | busy | missed (why) | finished. Does not touch the schedule."""
    tenant, inst = db.get(Tenant, c.tenant_id), db.get(Instance, c.instance_id)
    if tenant is None or inst is None:
        return "missed", "The number or the workspace no longer exists."
    if tenant.status != "active":
        return "missed", "The workspace is suspended."
    if access.trial_expired(tenant):
        return "missed", access.TRIAL_ENDED_MSG
    if inst.over_limit:
        return "missed", f"The number '{inst.label}' is over your plan's limit and is paused."
    if inst.status != "ready" or not inst.openwa_id:
        return "missed", f"The number '{inst.label}' was not connected (status: {inst.status}). Link it again from WhatsApp numbers."
    idx = slot_index(len(c.posts or []), c.next_index, c.repeat)
    if idx is None:
        return "finished", ""
    post = c.posts[idx]
    asset_id = post.get("assetId") or None
    if asset_id and not assetlib.assets_by_ids(db, c.tenant_id, [asset_id]):
        return "missed", f"The picture of post {idx + 1} was removed from the media library. Open the campaign and choose another picture."
    if db.query(GroupSend.id).filter(GroupSend.instance_id == inst.id, GroupSend.status.in_(("running", "paused"))).first():
        return "busy", ""
    targets = c.targets or []
    digits = [chatlog.digits_of(t["chatId"]) for t in targets if t.get("kind") == "individual"]
    stopped = {w for (w,) in db.query(Lead.whatsapp).filter(Lead.tenant_id == c.tenant_id, Lead.whatsapp.in_(digits), Lead.status == "stop").all()} if digits else set()
    job = GroupSend(tenant_id=c.tenant_id, instance_id=inst.id, created_by=c.created_by, text=post.get("text") or "", asset_id=asset_id, status="running", gap_min=c.gap_min, gap_max=c.gap_max,
                    next_at=now + timedelta(seconds=random.uniform(4, 12)), total=len(targets), campaign_id=c.id, post_index=idx,
                    status_note=gs.STATUS_QUEUED if c.also_status else "")   # the worker posts the Status right after this (see post_pending_statuses)
    db.add(job)
    db.flush()
    skipped = 0
    for i, t in enumerate(targets):
        stop = t.get("kind") == "individual" and chatlog.digits_of(t["chatId"]) in stopped
        skipped += 1 if stop else 0
        db.add(GroupSendItem(send_id=job.id, tenant_id=c.tenant_id, chat_id=t["chatId"], group_name=(t.get("name") or "")[:200], position=i,
                             status="skipped" if stop else "pending", error="This person opted out (STOP)." if stop else ""))
    job.skipped = skipped
    c.runs += 1
    c.last_run_at = now
    c.last_note = ""
    c.next_index = (c.next_index + 1) % len(c.posts) if c.repeat else c.next_index + 1
    if not c.repeat and c.next_index >= len(c.posts):
        c.status = "finished"
        c.next_run_at = None
    db.flush()
    return "started", job.id


def advance_schedule(c: GroupCampaign, now: datetime, slot: datetime | None) -> None:
    """Move next_run_at to the first occurrence after now (never after the slot we just served, never in the past)."""
    if c.status != "active":
        return
    nxt = next_occurrence(max(now, slot or now), c.send_time, c.days or list(range(7)), c.tz, c.start_date, c.end_date)
    if nxt is None:
        c.status, c.next_run_at = "finished", None
        c.last_note = c.last_note or "The end date was reached."
    else:
        c.next_run_at = nxt


def run_due(db: Session, c: GroupCampaign, now: datetime) -> str:
    slot = c.next_run_at or now
    if now - slot > GRACE:
        _record_missed(db, c, now, f"The post planned for {slot.astimezone(zone_of(c.tz)).strftime('%d %b %H:%M')} could not be sent in time (the system was not running). It was not sent late; the next one is on schedule.")
        advance_schedule(c, now, slot)
        return "missed"
    outcome, text = launch(db, c, now)
    if outcome == "busy":
        return "busy"                      # try again on the next tick (until GRACE has passed)
    if outcome == "missed":
        _record_missed(db, c, now, text)
    advance_schedule(c, now, slot)
    return outcome


def tick_campaigns(now: datetime | None = None) -> int:
    """Start every due run. Several workers are safe (rows are claimed with SKIP LOCKED inside one transaction)."""
    now = now or datetime.now(timezone.utc)
    started = 0
    with SessionLocal() as db:
        rows = db.query(GroupCampaign).filter(GroupCampaign.status == "active", GroupCampaign.next_run_at <= now).order_by(GroupCampaign.next_run_at).limit(20).with_for_update(skip_locked=True).all()
        for c in rows:
            try:
                if run_due(db, c, now) == "started":
                    started += 1
                db.commit()
            except Exception:  # noqa: BLE001  one broken campaign must not stop the others
                db.rollback()
                log.exception("campaign %s failed to run", c.id)
    return started


STATUS_POSTING = "Status: being posted"
_status_tasks: set[asyncio.Task[None]] = set()


def claim_pending_statuses(now: datetime | None = None) -> list[str]:
    """Jobs of campaigns that asked for a Status and whose Status is not posted yet. Each is CLAIMED (note -> 'being posted') so that two workers never post it twice;
    one that waited longer than STATUS_STALE (the system was down) is not posted late, and a claim that never finished (a crash) is cleared."""
    now = now or datetime.now(timezone.utc)
    out: list[str] = []
    with SessionLocal() as db:
        for j in db.query(GroupSend).filter(GroupSend.campaign_id.isnot(None), GroupSend.status_note.in_((gs.STATUS_QUEUED, STATUS_POSTING))).order_by(GroupSend.created_at).limit(20).all():
            age = now - j.created_at
            if j.status_note == STATUS_POSTING:
                if age > gs.STATUS_STALE:
                    j.status_note = "Status: not confirmed (the system restarted while posting it). Check your WhatsApp Status."
                continue
            if age > gs.STATUS_STALE:
                j.status_note = "Status was not posted: it was too late (the system was busy). The groups were sent."
                continue
            if db.query(GroupSend).filter(GroupSend.id == j.id, GroupSend.status_note == gs.STATUS_QUEUED).update({"status_note": STATUS_POSTING}, synchronize_session=False):
                out.append(j.id)
        db.commit()
    return out


async def _post_status(job_id: str) -> None:
    try:
        with SessionLocal() as db:
            job = db.get(GroupSend, job_id)
            if job is None:
                return
            tenant, inst = db.get(Tenant, job.tenant_id), db.get(Instance, job.instance_id)
            if tenant is None or inst is None or job.status == "cancelled":
                job.status_note = "Status was not posted: the run was cancelled."
                db.commit()
                return
            await gs.status_too(db, tenant, inst, job, (job.text or "").strip(), job.asset_id)
    except Exception:  # noqa: BLE001
        log.exception("campaign status post failed")


async def gcampaign_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(tick_campaigns)
            for jid in await asyncio.to_thread(claim_pending_statuses):
                t = asyncio.create_task(_post_status(jid))        # its own task: a slow Status must not delay the other campaigns
                _status_tasks.add(t)
                t.add_done_callback(_status_tasks.discard)
        except Exception:  # noqa: BLE001
            log.exception("group campaign loop error")
        await asyncio.sleep(TICK_SECONDS)


# ---------------------------------------------------------------- what to tell the owner before a campaign is saved
def target_warnings(db: Session, tenant_id: str, inst: Instance, targets: list[dict[str, str]], also_status: bool, exclude_id: str | None = None) -> list[str]:
    """Plain sentences about what could go wrong with this list on this number (the campaign editor and the Status agent's approval card show the same ones)."""
    w: list[str] = []
    if gs._dry_run(db, tenant_id):
        w.append("Test mode (dry-run) is ON in Outreach settings: nothing will really be sent until you turn it off.")
    if also_status:
        w.extend(gs.status_warnings(db, tenant_id, inst))
    if inst.status != "ready":
        w.append(f"The number '{inst.label}' is not connected right now (status: {inst.status}). The campaign will skip its runs until you link it again.")
    n = len(targets)
    others = planned_per_day(db, inst.id, exclude_id)
    cap = settings.group_send_daily_max
    if n + others > cap:
        w.append(f"This number may send {cap} group messages a day. This campaign sends {n}" + (f" and your other active campaigns on it send {others}" if others else "") + ". The rest waits for the next day, so some posts will arrive late.")
    ids = [t["chatId"] for t in targets if t["kind"] == "group"]
    if ids:
        rows = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id.in_(ids)).all()
        blocked = [r.name or "a group" for r in rows if r.announce and r.is_admin is False]
        if blocked:
            w.append(f"{len(blocked)} group(s) only let admins post and this number is not an admin, so they will be skipped: " + ", ".join(blocked[:3]) + ("…" if len(blocked) > 3 else ""))
    people = [t for t in targets if t["kind"] == "individual"]
    if people:
        known = {r.chat_id for r in db.query(WaChat.chat_id).filter(WaChat.instance_id == inst.id, WaChat.chat_id.in_([t["chatId"] for t in people]))}
        cold = [t for t in people if t["chatId"] not in known]
        if cold:
            w.append(f"{len(cold)} person(s) have never chatted with this number. Messaging people who do not know you is what gets WhatsApp numbers restricted: write only to people who expect your message.")
    age = (datetime.now(timezone.utc) - inst.created_at).days if inst.created_at else 999
    if age < gs.NEW_NUMBER_DAYS:
        w.append(f"This number was linked {age} day(s) ago. WhatsApp limits new numbers, so part of each run may wait until the next day.")
    return w


# ---------------------------------------------------------------- numbers for the editor
def planned_per_day(db: Session, instance_id: str, exclude_id: str | None = None) -> int:
    """How many group messages the OTHER active campaigns of this number send on a day they run (they share the number's daily allowance)."""
    q = db.query(GroupCampaign).filter(GroupCampaign.instance_id == instance_id, GroupCampaign.status == "active")
    if exclude_id:
        q = q.filter(GroupCampaign.id != exclude_id)
    return sum(len(c.targets or []) for c in q.all())


def used_by_campaigns(db: Session, tenant_id: str, asset_id: str) -> list[str]:
    """Names of the unfinished campaigns whose posts use this picture (the media library refuses to delete it meanwhile)."""
    rows = db.query(GroupCampaign.name).filter(GroupCampaign.tenant_id == tenant_id, GroupCampaign.status != "finished", cast(GroupCampaign.posts, String).like(f"%{asset_id}%")).all()
    return [n for (n,) in rows]


def chat_in_campaign(db: Session, instance_id: str, chat_id: str) -> bool:
    """Is this chat (a group or a person) a target of an unfinished campaign of the number? The chat AI stays silent there: a campaign post is a broadcast, and an AI that
    answers the replies to it would speak for the owner to everyone in the group."""
    person = "" if chat_id.endswith("@g.us") else chatlog.digits_of(chat_id)
    for (targets,) in db.query(GroupCampaign.targets).filter(GroupCampaign.instance_id == instance_id, GroupCampaign.status != "finished").all():
        for t in targets or []:
            cid = t.get("chatId") or ""
            if cid == chat_id or (person and t.get("kind") != "group" and chatlog.digits_of(cid) == person):
                return True
    return False


def cancel_jobs_of(db: Session, campaign_id: str) -> int:
    n = 0
    for j in db.query(GroupSend).filter(GroupSend.campaign_id == campaign_id, GroupSend.status.in_(("running", "paused"))).all():
        gs.set_state(db, j, "cancel")
        n += 1
    return n


def sent_summary(db: Session, instance_id: str) -> dict[str, int]:
    return {"dailyMax": settings.group_send_daily_max, "sentToday": gs.sent_today(db, instance_id), "plannedByCampaigns": planned_per_day(db, instance_id)}
