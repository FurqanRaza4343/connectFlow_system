"""Where a finished Status draft goes: the owner's WhatsApp Status, some WhatsApp groups / people, or both. The last step of the Status agent, run by the server right after the owner pressed
Approve on the card that showed exactly this post, these chats and this time.

  * Status: posted now (`status_engine.post_now`, which honours dry-run, the daily limit and the audience) or put on the calendar for the chosen time.
  * Groups / people: a ONE-TIME group campaign (`gcampaign`): it becomes an ordinary `GroupSend` job at its time, so every safety rule of group sending applies (a gap of 45-120 s between two
    chats, the number's daily cap, the plan's message quota, dry-run, groups where only admins may post, people who said STOP). The picture is the finished post, kept in the media library.
  * A video goes to the Status only (group sends carry pictures and text).
Nothing here is reachable except through the agent's approval; the chats come from the owner's own list (`gcampaign.clean_targets` refuses anything that is not in it)."""
from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from . import access, assetlib, gcampaign as gc, groupsend as gs, media, status_engine as eng, storage
from .models import Asset, GroupCampaign, Instance, StatusPost, Tenant, WaChat
from .outreach import profile_of

log = logging.getLogger("connectflow.status.publish")

DESTINATIONS = ("status", "both", "groups")
MAX_UNFINISHED_CAMPAIGNS = 20            # the same limit the Chats & groups page applies (routers/gcampaigns.py)


def destination_of(answer: str | None) -> str:
    """What the owner answered to "where should it go?": 'status' | 'both' | 'groups' ('' when there is no answer or it was 'keep it as a draft')."""
    a = (answer or "").lower()
    if not a or "draft" in a:
        return ""
    groups = "group" in a or "people" in a
    status = "status" in a
    if groups and status and "only group" not in a and "groups only" not in a:
        return "both"
    if groups:
        return "groups"
    return "status"


def _http(e: HTTPException) -> eng.StatusError:
    return eng.StatusError(e.status_code, str(e.detail))


def ready_instance(db: Session, tenant: Tenant, instance_id: str) -> Instance:
    inst = db.query(Instance).filter(Instance.id == instance_id, Instance.tenant_id == tenant.id).first()
    if inst is None:
        raise eng.StatusError(404, "That WhatsApp number was not found.")
    if inst.over_limit:
        raise eng.StatusError(403, "This number is over your plan's limit and is paused.")
    if inst.status != "ready" or not inst.openwa_id:
        raise eng.StatusError(409, f"The number '{inst.label}' is not connected (status: {inst.status}). Link it from WhatsApp numbers first.")
    return inst


def targets_of(db: Session, tenant: Tenant, inst: Instance, chat_ids: list[str]) -> list[dict[str, str]]:
    """The chosen groups / people, checked against the number's own chat list (names and kinds come from there)."""
    region = (profile_of(db, tenant.id).default_country or "PK").upper()
    try:
        return gc.clean_targets(db, tenant, inst, [SimpleNamespace(chatId=str(c), phone="", name="") for c in chat_ids[: gc.MAX_TARGETS_HARD + 1]], region)
    except HTTPException as e:
        raise _http(e) from e


def audience_view(db: Session, tenant: Tenant, instance_id: str, chat_ids: list[str]) -> dict[str, Any]:
    """What the approval card shows about the chats: the names, which will be skipped (admin-only groups) and the warnings."""
    inst = ready_instance(db, tenant, instance_id)
    targets = targets_of(db, tenant, inst, chat_ids)
    group_ids = [t["chatId"] for t in targets if t["kind"] == "group"]
    blocked = {r.chat_id for r in db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id.in_(group_ids)).all() if r.announce and r.is_admin is False} if group_ids else set()
    return {"instanceId": inst.id, "number": inst.label, "targets": [{**t, "skip": t["chatId"] in blocked} for t in targets],
            "warnings": gc.target_warnings(db, tenant.id, inst, targets, False), "perDay": gc.max_targets()}


# ---------------------------------------------------------------- the picture of the groups' message
async def _asset_of(db: Session, tenant: Tenant, user_id: str, png: bytes, label: str) -> Asset:
    """The finished post as a picture of the media library (what a group send needs). The same picture is not stored twice; the plan's media limits apply."""
    try:
        media.validate_upload(png, "image/png")
        jpeg, thumb, _w, _h = await asyncio.to_thread(media.process_image, png)
    except media.MediaError as e:
        raise eng.StatusError(422, f"The picture of this post could not be prepared for groups: {e}") from e
    sha = hashlib.sha256(jpeg).hexdigest()
    have = db.query(Asset).filter(Asset.tenant_id == tenant.id, Asset.kind == "image", Asset.sha256 == sha).first()
    if have is not None and have.storage_key:
        return have
    t = db.query(Tenant).filter(Tenant.id == tenant.id).with_for_update(of=Tenant).populate_existing().first()
    if t is None:
        raise eng.StatusError(404, "workspace not found")
    u = assetlib.usage(db, t.id, t.plan)
    if u["count"] >= u["limitCount"] or u["bytes"] + len(jpeg) > u["limitBytes"]:
        db.rollback()
        raise eng.StatusError(402, f"Your {t.plan.name} plan has no room left in the media library for this picture. Delete something there or upgrade, then try again.")
    st = storage.get_storage()
    a = Asset(tenant_id=tenant.id, kind="image", label=("Status: " + label)[:120], tags=[], mime="image/jpeg", size_bytes=len(jpeg), sha256=sha, storage_backend=st.name, created_by=user_id)
    db.add(a)
    db.commit()                                  # the reservation counts against the plan limits from here on
    aid = a.id
    try:
        a.storage_key = await st.put(tenant.id, jpeg, "jpg", "image")
        a.thumb_key = await st.put(tenant.id, thumb, "jpg", "image")
        db.commit()
    except BaseException:  # noqa: BLE001 - storage trouble or a closed connection: release the reservation
        db.rollback()
        gone = db.get(Asset, aid)
        if gone is not None:
            db.delete(gone)
            db.commit()
        raise eng.StatusError(502, "The picture could not be stored for the groups. Try again in a minute.") from None
    return a


async def group_message(db: Session, tenant: Tenant, user_id: str, s: StatusPost, inst: Instance, p: Any) -> tuple[str, str | None]:
    """(text, media-library picture id) the groups receive: the finished picture with the caption, or the words alone for a text post."""
    if s.kind == "video":
        raise eng.StatusError(422, "A video can only go to your Status for now: groups get pictures and text. Choose 'Only my Status'.")
    caption = eng.full_caption(s, p, inst.phone or "")
    if s.kind == "text" or not s.image_key:
        words = "\n\n".join(x for x in (s.headline, s.sub, caption) if x)
        try:
            return gs.check_text(words[: gs.MAX_TEXT], False), None
        except HTTPException as e:
            raise _http(e) from e
    png = await storage.get_storage().get(s.image_key)
    a = await _asset_of(db, tenant, user_id, png, s.headline or "post")
    return caption, a.id                                   # full_caption already keeps it within the 1024 characters a picture caption may have


# ---------------------------------------------------------------- the one-time campaign
def one_time_campaign(db: Session, tenant: Tenant, user_id: str, inst: Instance, targets: list[dict[str, str]], text: str, asset_id: str | None, run_at: datetime, name: str) -> GroupCampaign:
    """One post to these chats at `run_at` (now = the next tick, within 15 s). It finishes by itself after that one run."""
    if db.query(GroupCampaign).filter(GroupCampaign.tenant_id == tenant.id, GroupCampaign.status != "finished").count() >= MAX_UNFINISHED_CAMPAIGNS:
        raise eng.StatusError(422, f"You already have {MAX_UNFINISHED_CAMPAIGNS} unfinished group campaigns. Delete or finish one in Chats & groups first.")
    try:
        posts = gc.clean_posts(db, tenant.id, [SimpleNamespace(text=text, assetId=asset_id)], False)
        lo, hi = gs.clean_gaps(None, None)
    except HTTPException as e:
        raise _http(e) from e
    tz = gc.tz_of_tenant(db, tenant.id)
    local = run_at.astimezone(gc.zone_of(tz))
    now = datetime.now(timezone.utc)
    c = GroupCampaign(tenant_id=tenant.id, created_by=user_id, instance_id=inst.id, name=name[:120], status="active", posts=posts, targets=targets, send_time=local.strftime("%H:%M"), days=list(range(7)),
                      tz=tz, start_date=local.date(), end_date=local.date(), repeat=False, gap_min=lo, gap_max=hi, also_status=False, next_index=0, runs=0, last_note="", next_run_at=run_at,
                      created_at=now, updated_at=now)
    db.add(c)
    db.commit()
    return c


# ---------------------------------------------------------------- the whole step
async def publish(db: Session, tenant: Tenant, user_id: str, *, post_id: str, destination: str, when: datetime | None, instance_id: str = "", chat_ids: list[str] | None = None) -> dict[str, Any]:
    """Everything is checked first (the post, the number, the chats, the picture); then the Status, then the groups. A part that fails is reported next to the part that worked."""
    if destination not in DESTINATIONS:
        raise eng.StatusError(422, "destination must be status, both or groups")
    if access.trial_expired(tenant):
        raise eng.StatusError(402, access.TRIAL_ENDED_MSG)
    s = eng.get_post(db, tenant.id, post_id)
    if s.state not in ("draft", "scheduled", "failed"):
        raise eng.StatusError(409, f'A "{s.state}" post cannot be sent again from here.')
    now = datetime.now(timezone.utc)
    if when is not None and when > now + timedelta(days=45):
        raise eng.StatusError(422, "You can plan at most 45 days ahead.")
    run_at = when if (when is not None and when > now + timedelta(minutes=1)) else None          # None = right now
    wants_status, wants_groups = destination in ("status", "both"), destination in ("groups", "both")
    inst: Instance | None = None
    targets: list[dict[str, str]] = []
    text, asset_id = "", None
    if wants_groups:
        if not chat_ids:
            raise eng.StatusError(422, "Choose at least one group or person first.")
        inst = ready_instance(db, tenant, instance_id)
        targets = targets_of(db, tenant, inst, list(chat_ids))
        text, asset_id = await group_message(db, tenant, user_id, s, inst, eng.get_profile(db, tenant.id))
    out: dict[str, Any] = {"ok": True, "destination": destination, "when": run_at.isoformat() if run_at else "now", "status": None, "groups": None}
    if wants_status:
        try:
            if run_at is None:
                r = await eng.post_now(db, tenant.id, s.id, manual=True)
                out["status"] = {"ok": bool(r.get("posted")), "state": "dry-run" if r.get("dryRun") else "posted" if r.get("posted") else "waiting",
                                 "note": "Dry-run is ON (Outreach settings): nothing was posted." if r.get("dryRun") else ""}
            else:
                eng.schedule_post(db, tenant.id, s.id, run_at)
                out["status"] = {"ok": True, "state": "scheduled", "note": ""}
        except eng.StatusError as e:
            out["status"] = {"ok": False, "state": "failed", "note": str(e)}
    if wants_groups and inst is not None:
        try:
            c = one_time_campaign(db, tenant, user_id, inst, targets, text, asset_id, run_at or now, f"Agent: {s.headline or 'post'}")
            skipped = [t for t in audience_view(db, tenant, inst.id, [x["chatId"] for x in targets])["targets"] if t["skip"]]
            out["groups"] = {"ok": True, "campaignId": c.id, "count": len(targets), "skipped": len(skipped), "state": "scheduled" if run_at else "starting",
                             "minutes": gs.estimate_minutes(len(targets), c.gap_min, c.gap_max), "note": "Dry-run is ON (Outreach settings): nothing will really be sent." if gs._dry_run(db, tenant.id) else ""}
        except eng.StatusError as e:
            out["groups"] = {"ok": False, "state": "failed", "note": str(e)}
    out["ok"] = all(x is None or x["ok"] for x in (out["status"], out["groups"]))
    return out
