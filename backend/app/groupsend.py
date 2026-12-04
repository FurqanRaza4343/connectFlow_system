"""Send ONE message to several WhatsApp groups (and chosen people) of a number, safely.

Mass posting is exactly what gets WhatsApp numbers banned, so this is deliberately slow and conservative:
  * a job serves its groups ONE AT A TIME with a random gap (default 45-120 s, never below GROUP_SEND_GAP_MIN_FLOOR);
  * at most GROUP_SEND_MAX_GROUPS groups per job and GROUP_SEND_DAILY_MAX group messages per number per UTC day;
  * every message is counted against the plan's daily message quota (like any other message) and refunded when it fails;
  * the gateway's own warm-up / cold-reach caps still apply: when it answers 429 the job PAUSES and resumes by itself the next UTC day;
  * Dry-run (Outreach settings) is honoured: nothing is sent, the groups are marked 'skipped';
  * a group where only admins may post and the number is not an admin is skipped up front;
  * an uncertain result (the gateway did not answer) is never retried automatically: it could create a duplicate post.

The worker loop (`groupsend_loop`, registered in worker.py) claims a job with FOR UPDATE SKIP LOCKED and a time lease in `next_at`, so several worker
replicas never serve the same job twice."""
import asyncio
import base64
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import access, assetlib, chatlog, wa_client as wa
from .config import settings
from .db import SessionLocal
from .models import GroupSend, GroupSendItem, Instance, OutreachProfile, Tenant, WaChat
from .quota import day_start, messages_today, refund, reserve_message

log = logging.getLogger("groupsend")

MAX_TEXT = 4096
STALE_SENDING_S = 600
NEW_NUMBER_DAYS = 7


# ---------------------------------------------------------------- pure helpers (unit-tested)
def clean_gaps(gap_min: int | None, gap_max: int | None) -> tuple[int, int]:
    floor = max(5, settings.group_send_gap_min_floor)
    lo = max(floor, int(gap_min if gap_min is not None else 45))
    hi = max(lo, int(gap_max if gap_max is not None else max(lo, 120)))
    if hi > 900:
        raise HTTPException(422, "The gap between two groups can be at most 15 minutes (900 seconds)")
    return lo, hi


def next_gap(lo: int, hi: int, rnd: Any = random.uniform) -> float:
    return float(rnd(lo, hi))


def next_utc_midnight(now: datetime) -> datetime:
    d = (now.astimezone(timezone.utc) + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return d


def estimate_minutes(n: int, lo: int, hi: int) -> int:
    """Rough time for n groups: (n-1) gaps of the average length."""
    return max(0, round(max(0, n - 1) * (lo + hi) / 2 / 60))


def check_text(text: str, has_asset: bool) -> str:
    t = (text or "").strip()
    limit = 1024 if has_asset else MAX_TEXT
    if not t and not has_asset:
        raise HTTPException(422, "Write the message first")
    if len(t) > limit:
        raise HTTPException(422, f"The message can be at most {limit} characters{' when a picture is attached (it becomes the caption)' if has_asset else ''}")
    return t


# ---------------------------------------------------------------- limits and preview
def sent_today(db: Session, instance_id: str) -> int:
    return db.query(func.count(GroupSendItem.id)).join(GroupSend, GroupSend.id == GroupSendItem.send_id).filter(
        GroupSend.instance_id == instance_id, GroupSendItem.status == "sent", GroupSendItem.sent_at >= day_start()).scalar() or 0


def _dry_run(db: Session, tenant_id: str) -> bool:
    op = db.get(OutreachProfile, tenant_id)
    return op is None or bool(op.dry_run)  # no Outreach profile yet = the default, which is dry-run ON


STATUS_TEXT_MAX = 900                 # a WhatsApp Status text (the one-off send and the daily campaigns share it)
STATUS_QUEUED = "Status: waiting to be posted"   # written on a campaign run's job; the worker posts the Status and replaces it with the outcome
STATUS_STALE = timedelta(minutes=30)


def status_check_text(text: str) -> None:
    if len((text or "").strip()) > STATUS_TEXT_MAX:
        raise HTTPException(422, f"A Status text can be at most {STATUS_TEXT_MAX} characters. Shorten the message or untick the Status option.")


def status_warnings(db: Session, tenant_id: str, inst: Instance) -> list[str]:
    w = ["Your WhatsApp Status is shown to your contacts, not to the groups: WhatsApp has no Status for groups. It goes out right away, before the groups (which follow one by one)."]
    if not inst.sync_chats:
        w.append("'Keep all chats' is off for this number, so the Status audience is only your leads and the numbers in Status settings.")
    if _dry_run(db, tenant_id):
        w.append("Dry-run is ON: the Status will not be posted either.")
    return w


async def status_too(db: Session, tenant: Tenant, inst: Instance, job: GroupSend, text: str, asset_id: str | None) -> None:
    """The same text (and picture) as a WhatsApp Status, through the same number. Never fails the group send: the outcome is written on the job (status_post_id / status_note)."""
    from . import status_engine as se

    note = ""
    try:
        if _dry_run(db, tenant.id):
            note = "Dry-run is ON: the Status was not posted."
        else:
            data: dict[str, Any] = {"kind": "text", "caption": text}
            bg = ""
            if asset_id:
                found = assetlib.assets_by_ids(db, tenant.id, [asset_id])
                if found:
                    _vid, backend, key, mime = assetlib.choose_variant(db, found[0])
                    raw = await assetlib.read_file(backend, key)
                    if mime in ("image/png", "image/jpeg", "image/webp") and len(raw) <= se.MAX_UPLOAD:
                        bg = await se.save_upload(tenant.id, f"data:{mime};base64,{base64.b64encode(raw).decode()}")
                        data = {"kind": "image", "plain": True, "caption": text}
                    else:
                        note = "The picture is too big for a Status (3 MB limit): the Status was posted as text. "
            post = await se.create_post(db, tenant, data, action="post", bg_upload=bg, instance_id=inst.id, chat_audience=True)
            job.status_post_id = post.id
            note += "Status posted." if post.state == "posted" else (post.error or f"Status state: {post.state}")
    except se.StatusError as e:
        note = f"Status was not posted: {str(e)[:200]}"
    except Exception:  # noqa: BLE001
        log.exception("status post from a group send failed")
        db.rollback()
        note = "Status was not posted (unexpected error)."
    job.status_note = note[:300]
    db.commit()


def groups_for(db: Session, tenant_id: str, instance_id: str, chat_ids: list[str]) -> list[WaChat]:
    ids = list(dict.fromkeys(c for c in chat_ids if isinstance(c, str) and c.endswith("@g.us")))
    rows = db.query(WaChat).filter(WaChat.tenant_id == tenant_id, WaChat.instance_id == instance_id, WaChat.chat_id.in_(ids), WaChat.kind == "group").all() if ids else []
    by_id = {r.chat_id: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def preview(db: Session, tenant: Tenant, inst: Instance, chat_ids: list[str], text: str, asset_id: str | None, gap_min: int | None, gap_max: int | None) -> dict[str, Any]:
    """Everything the person should see BEFORE pressing send. No side effects."""
    lo, hi = clean_gaps(gap_min, gap_max)
    clean = check_text(text, bool(asset_id))
    groups = groups_for(db, tenant.id, inst.id, chat_ids)
    if not groups:
        raise HTTPException(422, "Choose at least one group")
    if len(groups) > settings.group_send_max_groups:
        raise HTTPException(422, f"At most {settings.group_send_max_groups} groups per send (a short list is safer for your number)")
    warnings: list[str] = []
    blocked = [g for g in groups if g.announce and g.is_admin is False]
    if blocked:
        warnings.append(f"{len(blocked)} group(s) only allow admins to post and this number is not an admin: they will be skipped.")
    unknown = [g for g in groups if g.announce is None]
    if unknown:
        warnings.append(f"{len(unknown)} group(s) have no details yet (admin-only posting is unknown). Press 'Refresh groups' first for a more accurate check.")
    if _dry_run(db, tenant.id):
        warnings.append("Dry-run is ON (Outreach settings): nothing will actually be sent. Turn it off there when you are ready.")
    age = (datetime.now(timezone.utc) - inst.created_at).days if inst.created_at else 999
    if age < NEW_NUMBER_DAYS:
        warnings.append(f"This number was linked {age} day(s) ago. WhatsApp limits new numbers (about 20 messages a day at first, and only a few first-time chats a day), so part of this may wait until tomorrow.")
    remaining_day = max(0, settings.group_send_daily_max - sent_today(db, inst.id))
    remaining_plan = max(0, tenant.plan.max_msgs_day - messages_today(db, tenant.id))
    if len(groups) > remaining_day:
        warnings.append(f"Daily group-send limit: {remaining_day} left today for this number (limit {settings.group_send_daily_max}). The rest continues tomorrow.")
    if len(groups) > remaining_plan:
        warnings.append(f"Your {tenant.plan.name} plan allows {tenant.plan.max_msgs_day} messages a day, {remaining_plan} left today. The rest waits until tomorrow.")
    if len(set(g.name.strip().lower() for g in groups if g.name)) < len(groups):
        warnings.append("Some groups have the same name: check the list.")
    return {"groups": [{"chatId": g.chat_id, "name": g.name or g.chat_id, "skip": bool(g.announce and g.is_admin is False)} for g in groups], "count": len(groups), "gapMin": lo, "gapMax": hi,
            "estimatedMinutes": estimate_minutes(len(groups), lo, hi), "warnings": warnings, "text": clean, "assetId": asset_id,
            "dryRun": _dry_run(db, tenant.id), "remainingToday": min(remaining_day, remaining_plan)}


def create(db: Session, tenant: Tenant, inst: Instance, user_id: str | None, chat_ids: list[str], text: str, asset_id: str | None, gap_min: int | None, gap_max: int | None) -> GroupSend:
    if access.trial_expired(tenant):
        raise HTTPException(402, access.TRIAL_ENDED_MSG)
    if inst.over_limit:
        raise HTTPException(403, "This number is over your plan's limit and is paused.")
    if inst.status != "ready":
        raise HTTPException(409, f"This number is not connected (status: {inst.status}). Link it from WhatsApp numbers first.")
    if asset_id:
        found = assetlib.assets_by_ids(db, tenant.id, [asset_id])
        if not found or found[0].kind != "image":
            raise HTTPException(422, "Choose an image from your media library (only pictures can be sent to groups for now)")
    pv = preview(db, tenant, inst, chat_ids, text, asset_id, gap_min, gap_max)
    active = db.query(GroupSend.id).filter(GroupSend.instance_id == inst.id, GroupSend.status.in_(("running", "paused"))).first()
    if active:
        raise HTTPException(409, "This number already has a group send in progress. Wait for it to finish or cancel it first.")
    now = datetime.now(timezone.utc)
    job = GroupSend(tenant_id=tenant.id, instance_id=inst.id, created_by=user_id, text=pv["text"], asset_id=asset_id, status="running", gap_min=pv["gapMin"], gap_max=pv["gapMax"],
                    next_at=now + timedelta(seconds=random.uniform(4, 12)), total=pv["count"])
    db.add(job)
    db.flush()
    for i, g in enumerate(pv["groups"]):
        db.add(GroupSendItem(send_id=job.id, tenant_id=tenant.id, chat_id=g["chatId"], group_name=g["name"][:200], position=i))
    db.commit()
    return job


def _notify(db: Session, tenant_id: str, type_: str, title: str, body: str = "") -> None:
    try:
        from .outreach import notify
        notify(db, tenant_id, type_, title, body, link="chats")
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("group-send notification failed")


def _finish(db: Session, job: GroupSend) -> None:
    job.status, job.finished_at, job.next_at, job.resume_at = "done", datetime.now(timezone.utc), None, None
    job.note = ""
    db.commit()
    _notify(db, job.tenant_id, "info", "Group send finished", f"{job.sent} sent, {job.failed} failed, {job.skipped} skipped (of {job.total} groups).")


def set_state(db: Session, job: GroupSend, action: str) -> GroupSend:
    if action == "pause" and job.status == "running":
        job.status, job.resume_at, job.note = "paused", None, "Paused by you."
    elif action == "resume" and job.status == "paused":
        job.status, job.resume_at, job.note, job.next_at = "running", None, "", datetime.now(timezone.utc) + timedelta(seconds=3)
    elif action == "cancel" and job.status in ("running", "paused"):
        job.status, job.finished_at, job.next_at, job.resume_at, job.note = "cancelled", datetime.now(timezone.utc), None, None, "Cancelled by you."
        db.query(GroupSendItem).filter(GroupSendItem.send_id == job.id, GroupSendItem.status == "pending").update({"status": "skipped", "error": "Cancelled"}, synchronize_session=False)
        job.skipped = db.query(func.count(GroupSendItem.id)).filter(GroupSendItem.send_id == job.id, GroupSendItem.status == "skipped").scalar() or 0
    else:
        raise HTTPException(409, f"A {job.status} send cannot be {action}d")
    db.commit()
    return job


# ---------------------------------------------------------------- the worker
async def tick() -> bool:
    """Serve at most one group of one due job. True when something was done (the loop then comes back quickly)."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.query(GroupSend).filter(GroupSend.status == "paused", GroupSend.resume_at.isnot(None), GroupSend.resume_at <= now).update(
            {"status": "running", "resume_at": None, "note": "", "next_at": now}, synchronize_session=False)
        db.commit()
        job = db.query(GroupSend).filter(GroupSend.status == "running", GroupSend.next_at <= now).order_by(GroupSend.next_at).with_for_update(skip_locked=True).first()
        if job is None:
            return False
        job.next_at = now + timedelta(minutes=10)  # lease: nobody else serves this job while we work (a crash frees it after 10 min)
        job_id = job.id
        db.commit()
    return await _serve_one(job_id)


def _pause(db: Session, job: GroupSend, note: str, resume_at: datetime | None) -> None:
    job.status, job.note, job.resume_at, job.next_at = "paused", note[:300], resume_at, None
    db.commit()


async def _serve_one(job_id: str) -> bool:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        job = db.get(GroupSend, job_id)
        if job is None or job.status != "running":
            return True
        item = db.query(GroupSendItem).filter(GroupSendItem.send_id == job.id, GroupSendItem.status == "pending").order_by(GroupSendItem.position).first()
        if item is None:
            _finish(db, job)
            return True
        tenant, inst = db.get(Tenant, job.tenant_id), db.get(Instance, job.instance_id)
        if tenant is None or inst is None:
            job.status, job.note, job.finished_at = "cancelled", "The number or workspace no longer exists.", now
            db.commit()
            return True
        if tenant.status != "active" or access.trial_expired(tenant):
            _pause(db, job, "Your workspace cannot send right now (suspended or trial ended).", None)
            return True
        if inst.status != "ready" or inst.over_limit or not inst.openwa_id:
            _pause(db, job, f"The number is not connected (status: {inst.status}). Retrying in 10 minutes; it resumes by itself when the number is back.", now + timedelta(minutes=10))
            return True
        item.status, item.claimed_at = "sending", now
        db.commit()

        def settle(status: str, error: str = "") -> None:
            item.status, item.error = status, error[:300]
            if status == "sent":
                item.sent_at = datetime.now(timezone.utc)
                job.sent += 1
            elif status == "failed":
                job.failed += 1
            elif status == "skipped":
                job.skipped += 1

        def back_to_pending() -> None:
            item.status, item.claimed_at = "pending", None

        chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == item.chat_id).first()
        if _dry_run(db, tenant.id):
            settle("skipped", "Dry-run is ON (Outreach settings): nothing was sent.")
            gap = 1.0
        elif chat is not None and chat.announce and chat.is_admin is False:
            settle("skipped", "Only admins can post in this group and this number is not an admin.")
            gap = 2.0
        elif sent_today(db, inst.id) >= settings.group_send_daily_max:
            back_to_pending()
            _pause(db, job, f"Daily group-send limit reached ({settings.group_send_daily_max} per number). It resumes tomorrow (UTC).", next_utc_midnight(now))
            return True
        else:
            try:
                ev = reserve_message(db, tenant.id, inst.id, None)
            except HTTPException as e:
                back_to_pending()
                _pause(db, job, str(e.detail), next_utc_midnight(now))
                return True
            try:
                if settings.outreach_fake_send:
                    res: dict[str, Any] = {"id": f"fake-{item.id[:12]}"}
                elif job.asset_id:
                    assets = assetlib.assets_by_ids(db, tenant.id, [job.asset_id])
                    if not assets:
                        raise wa.WAError(422, "The picture was removed from the media library")
                    _vid, backend, key, mime = assetlib.choose_variant(db, assets[0])
                    data = await assetlib.read_file(backend, key)
                    res = await wa.send_media(inst.openwa_id, item.chat_id, "image", data=data, mimetype=mime, caption=job.text)
                else:
                    res = await wa.send_text(inst.openwa_id, item.chat_id, job.text)
                settle("sent")
                db.commit()      # the message is out: make that a fact BEFORE the chat log is touched (a failing log insert rolls back the open transaction)
                try:
                    chatlog.record(db, inst, {"chat_id": item.chat_id, "kind": "group" if item.chat_id.endswith("@g.us") else "individual", "direction": "out", "body": job.text, "media_kind": "image" if job.asset_id else None,
                                              "wa_id": (str(res.get("id") or res.get("messageId") or "") or None), "ts": None, "author": "", "author_name": "", "chat_name": ""}, source="groupsend")
                except IntegrityError:
                    db.rollback()    # the gateway's webhook stored this very message first (same WhatsApp id): nothing to add
                except Exception:  # noqa: BLE001  the log is a convenience: never undo a successful send because of it
                    db.rollback()
                    log.exception("could not log a group message")
                gap = next_gap(job.gap_min, job.gap_max)
            except wa.WAError as e:
                if e.status == 429:  # the gateway's own warm-up / cold-reach cap: not a failure, try again tomorrow
                    refund(db, ev)
                    back_to_pending()
                    _pause(db, job, f"WhatsApp's safety limit for this number was reached ({str(e)[:120]}). It resumes tomorrow (UTC).", next_utc_midnight(now))
                    return True
                if e.status == 503:  # no real answer: it may or may not have been posted. Never retry automatically (a duplicate post is worse).
                    settle("failed", f"Unsure whether it was sent ({str(e)[:120]}). Check the group before sending again.")
                else:
                    refund(db, ev)
                    settle("failed", f"{str(e)[:200]}")
                gap = next_gap(job.gap_min, job.gap_max)
            except Exception as e:  # noqa: BLE001  storage / unexpected: give the quota back, record, carry on with the next group
                log.exception("group send item failed")
                refund(db, ev)
                settle("failed", f"{e.__class__.__name__}: {str(e)[:150]}")
                gap = next_gap(job.gap_min, job.gap_max)
        remaining = db.query(func.count(GroupSendItem.id)).filter(GroupSendItem.send_id == job.id, GroupSendItem.status == "pending").scalar() or 0
        if remaining == 0:
            db.commit()
            _finish(db, job)
        else:
            job.next_at = datetime.now(timezone.utc) + timedelta(seconds=gap)
            db.commit()
    return True


def housekeeping() -> None:
    """A group that stayed 'sending' for 10 minutes (the worker died mid-send) is marked failed, never retried; jobs without work left are closed."""
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        stale = db.query(GroupSendItem).filter(GroupSendItem.status == "sending", GroupSendItem.claimed_at < now - timedelta(seconds=STALE_SENDING_S)).all()
        for it in stale:
            it.status, it.error = "failed", "Unsure whether it was sent (the sender stopped). Check the group before sending again."
            job = db.get(GroupSend, it.send_id)
            if job is not None:
                job.failed += 1
        db.commit()
        for job in db.query(GroupSend).filter(GroupSend.status == "running").all():
            left = db.query(func.count(GroupSendItem.id)).filter(GroupSendItem.send_id == job.id, GroupSendItem.status.in_(("pending", "sending"))).scalar() or 0
            if left == 0:
                _finish(db, job)


async def groupsend_loop() -> None:
    last_hk = 0.0
    while True:
        worked = False
        try:
            worked = await tick()
            if time.time() - last_hk > 60:
                last_hk = time.time()
                await asyncio.to_thread(housekeeping)
        except Exception:  # noqa: BLE001
            log.exception("group send loop error")
        await asyncio.sleep(1 if worked else 3)
