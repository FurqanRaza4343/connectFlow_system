"""Chats & groups page API: all chats of a number (opt-in copy), writing in them (text, files, voice notes), profile pictures, the number's WhatsApp groups,
and 'send to several groups' jobs (optionally together with a WhatsApp Status post)."""
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .. import access, avatars, chatai, chatlog, chatsend, groupsend as gs, wa_client as wa
from ..config import settings
from ..config_ops import ops
from ..db import get_db
from ..deps import need_role, rds, TCtx
from ..models import AiChatLog, AuditLog, GroupSend, GroupSendItem, Instance, Lead, Tenant, WaChat, WaMessage
from ..quota import day_start, refund, reserve_message

router = APIRouter(prefix="/api", tags=["chats"])
log = logging.getLogger("chats")

SEND_PER_MIN = 20          # messages typed on this page, per number per minute (a person cannot type faster; a runaway script can)
MAX_VOICE_BYTES = 8 * 1024 * 1024
STATUS_TEXT_MAX = gs.STATUS_TEXT_MAX
_upload_sem: asyncio.Semaphore | None = None


def _inst(db: Session, ctx: TCtx, instance_id: str) -> Instance:
    inst = db.query(Instance).filter(Instance.id == instance_id, Instance.tenant_id == ctx.tenant.id).first()
    if not inst:
        raise HTTPException(404, "number not found")
    return inst


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _uploads() -> asyncio.Semaphore:
    """At most 2 file sends at a time on this server: a 15 MB file becomes ~20 MB of base64 and ~100 MB of working memory on its way to the gateway."""
    global _upload_sem
    if _upload_sem is None:
        _upload_sem = asyncio.Semaphore(2)
    return _upload_sem


# ---------------------------------------------------------------- per-number switch
@router.get("/chats/status")
def chats_status(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    out = []
    for i in db.query(Instance).filter(Instance.tenant_id == ctx.tenant.id).order_by(Instance.created_at).all():
        n_chats = db.query(func.count(WaChat.id)).filter(WaChat.instance_id == i.id, WaChat.kind == "individual").scalar() or 0
        n_groups = db.query(func.count(WaChat.id)).filter(WaChat.instance_id == i.id, WaChat.kind == "group").scalar() or 0
        n_msgs = db.query(func.count(WaMessage.id)).filter(WaMessage.instance_id == i.id).scalar() or 0
        out.append({"id": i.id, "label": i.label, "phone": i.phone, "status": i.status, "syncChats": i.sync_chats, "syncedAt": _iso(i.chats_synced_at), "showAvatars": i.show_avatars,
                    "chats": n_chats, "groups": n_groups, "messages": n_msgs, "retentionDays": ops.retention_chatlog_days})
    return out


class ToggleIn(BaseModel):
    instanceId: str
    enabled: bool


@router.post("/chats/sync-toggle")
async def sync_toggle(body: ToggleIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """'Keep all chats' on/off for one number (owner/admin). Turning it on also makes the gateway deliver the messages typed on the phone."""
    inst = _inst(db, ctx, body.instanceId)
    if body.enabled and not inst.sent_webhook and inst.openwa_id:
        try:
            await wa.add_webhook(inst.openwa_id, ["message.sent"])
            inst.sent_webhook = True
        except wa.WAError as e:
            raise HTTPException(502, f"WhatsApp gateway: {str(e)[:160]}")
    inst.sync_chats = body.enabled
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="chats.sync_on" if body.enabled else "chats.sync_off", detail=inst.label))
    db.commit()
    return {"ok": True, "syncChats": inst.sync_chats}


@router.post("/chats/avatars-toggle")
def avatars_toggle(body: ToggleIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Profile pictures on/off for one number. Off by default: every picture is an extra lookup WhatsApp sees, and a flood of lookups is what its anti-abuse looks for."""
    inst = _inst(db, ctx, body.instanceId)
    inst.show_avatars = body.enabled
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="chats.avatars_on" if body.enabled else "chats.avatars_off", detail=inst.label))
    db.commit()
    return {"ok": True, "showAvatars": inst.show_avatars}


class InstanceIn(BaseModel):
    instanceId: str


@router.post("/chats/sync")
async def sync_now(body: InstanceIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Pull the gateway's chat list, groups and the recent stored messages of the newest chats into the copy (needs 'Keep all chats' on)."""
    inst = _inst(db, ctx, body.instanceId)
    if not inst.sync_chats:
        raise HTTPException(409, "Turn on 'Keep all chats' for this number first")
    if inst.status != "ready":
        raise HTTPException(409, f"This number is not connected (status: {inst.status})")
    try:
        return await chatlog.sync_from_gateway(inst.id)
    except wa.WAError as e:
        raise HTTPException(502, f"WhatsApp gateway: {str(e)[:160]}")


# ---------------------------------------------------------------- AI auto-reply for this number's personal chats / groups
class AiSettingsIn(BaseModel):
    instanceId: str
    mode: str = Field(pattern="^(off|personal|groups|all)$")
    groupsAll: bool = False
    disclose: bool = False          # kept so that older pages still work: the "automated reply" line no longer exists, this is ignored
    instructions: str = Field(default="", max_length=1500)
    confirm: bool = False


def _persona(db: Session, inst: Instance) -> str:
    """The name the AI writes under: the sender name of the Outreach setup (the workspace name when there is none)."""
    from .. import outreach as og
    t = db.get(Tenant, inst.tenant_id)
    return ((og.profile_of(db, inst.tenant_id).sender_name or (t.name if t else "")) or "").strip()[:60]


def _silent_groups(db: Session, inst: Instance) -> dict[str, Any]:
    """How many groups this number is in, and the ones where the AI stays silent (the owner switched it off there): a count and the first few names."""
    base = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.kind == "group")
    silent = base.filter(WaChat.ai_muted.is_(True))
    names = [n or "Group" for (n,) in silent.with_entities(WaChat.name).order_by(func.lower(WaChat.name)).limit(6).all()]
    return {"total": base.count(), "silent": silent.count(), "silentNames": names}


def _ai_out(db: Session, inst: Instance) -> dict[str, Any]:
    rows = db.query(AiChatLog.status, func.count(AiChatLog.id)).filter(AiChatLog.instance_id == inst.id, AiChatLog.created_at >= day_start()).group_by(AiChatLog.status).all()
    return {"mode": inst.ai_mode, "groupsAll": inst.ai_groups_all, "disclose": False, "persona": _persona(db, inst), "instructions": inst.ai_instructions, "since": _iso(inst.ai_since),
            "dryRun": gs._dry_run(db, inst.tenant_id), "today": {k: int(v) for k, v in rows}, "syncChats": inst.sync_chats, "groups": _silent_groups(db, inst),
            "limits": {"perChatHour": chatai.PER_CHAT_PER_HOUR, "dailyMax": settings.chat_ai_daily_max, "humanQuietMin": chatai.HUMAN_QUIET_MIN}}


@router.get("/chats/ai")
def ai_get(instance_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return _ai_out(db, _inst(db, ctx, instance_id))


@router.post("/chats/ai")
def ai_set(body: AiSettingsIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Switch the chat AI on/off for one number. Turning it ON needs an explicit confirmation of the scope (personal / groups / everything): the AI will
    then send WhatsApp messages from this number by itself."""
    inst = _inst(db, ctx, body.instanceId)
    if body.mode != "off":
        if access.trial_expired(ctx.tenant):
            raise HTTPException(402, access.TRIAL_ENDED_MSG)
        if not inst.sync_chats:
            raise HTTPException(409, "Turn on 'Keep all chats' for this number first: the AI reads the conversation from it.")
        if not body.confirm:
            raise HTTPException(422, "Please confirm that the AI may answer by itself from this number.")
        if body.groupsAll and body.mode == "personal":
            raise HTTPException(422, "'Every group message' only makes sense when groups are included.")
    changed = (body.mode != inst.ai_mode) or (body.groupsAll != inst.ai_groups_all)
    inst.ai_mode, inst.ai_groups_all, inst.ai_disclose, inst.ai_instructions = body.mode, bool(body.groupsAll and body.mode in ("groups", "all")), False, body.instructions.strip()
    if body.mode != "off" and changed:
        inst.ai_since = datetime.now(timezone.utc)  # only messages from now on are ever answered
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="chats.ai_set", detail=f"{inst.label}: {inst.ai_mode}{' +every group message' if inst.ai_groups_all else ''}"))
    db.commit()
    return _ai_out(db, inst)


class AiMuteIn(BaseModel):
    instanceId: str
    chatId: str
    muted: bool


@router.post("/chats/ai-mute")
def ai_mute(body: AiMuteIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    """The AI stays quiet in this one chat (or may answer there again)."""
    n = db.query(WaChat).filter(WaChat.tenant_id == ctx.tenant.id, WaChat.instance_id == body.instanceId, WaChat.chat_id == body.chatId).update({"ai_muted": body.muted}, synchronize_session=False)
    if not n:
        raise HTTPException(404, "chat not found")
    db.commit()
    return {"ok": True, "muted": body.muted}


class AiGroupsIn(BaseModel):
    instanceId: str
    silence: list[str] = Field(default_factory=list, max_length=2000)    # groups where the AI must stay silent from now on
    allow: list[str] = Field(default_factory=list, max_length=2000)      # groups where it may answer again


@router.post("/chats/ai-groups")
def ai_groups(body: AiGroupsIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Edit, in one go, the groups where the AI stays silent: everything not listed keeps its current setting, so the AI keeps answering in all the other groups.
    Only groups of this workspace's number are touched (a chat id that is not one of its groups is ignored)."""
    inst = _inst(db, ctx, body.instanceId)
    silence = {c for c in body.silence if 0 < len(c) <= 80}
    allow = {c for c in body.allow if 0 < len(c) <= 80}
    if silence & allow:
        raise HTTPException(422, "A group cannot be both silenced and allowed.")
    base = db.query(WaChat).filter(WaChat.tenant_id == ctx.tenant.id, WaChat.instance_id == inst.id, WaChat.kind == "group")
    n_off = base.filter(WaChat.chat_id.in_(silence), WaChat.ai_muted.is_(False)).update({"ai_muted": True}, synchronize_session=False) if silence else 0
    n_on = base.filter(WaChat.chat_id.in_(allow), WaChat.ai_muted.is_(True)).update({"ai_muted": False}, synchronize_session=False) if allow else 0
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="chats.ai_groups", detail=f"{inst.label}: AI silent in {n_off} more group(s), allowed again in {n_on}"))
    db.commit()
    return {**_ai_out(db, inst), "silenced": n_off, "allowed": n_on}


@router.get("/chats/ai-log")
def ai_log(instance_id: str, limit: int = Query(40, ge=1, le=100), ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    _inst(db, ctx, instance_id)
    rows = db.query(AiChatLog).filter(AiChatLog.tenant_id == ctx.tenant.id, AiChatLog.instance_id == instance_id).order_by(AiChatLog.created_at.desc()).limit(limit).all()
    return {"items": [{"id": r.id, "chatId": r.chat_id, "chatName": r.chat_name or r.chat_id, "kind": r.kind, "incoming": r.incoming, "reply": r.reply, "status": r.status, "reason": r.reason, "at": _iso(r.created_at)} for r in rows]}


# ---------------------------------------------------------------- chats
@router.get("/chats")
def list_chats(instance_id: str = "", kind: str = "all", q: str = "", limit: int = Query(80, ge=1, le=200), offset: int = Query(0, ge=0),
               ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    qy = db.query(WaChat).filter(WaChat.tenant_id == ctx.tenant.id, WaChat.last_message_at.isnot(None))
    if instance_id:
        qy = qy.filter(WaChat.instance_id == instance_id)
    if kind in ("group", "individual"):
        qy = qy.filter(WaChat.kind == kind)
    term = q.strip()
    if term:
        like = f"%{term[:60]}%"
        qy = qy.filter(or_(WaChat.name.ilike(like), WaChat.chat_id.ilike(like), WaChat.last_body.ilike(like)))
    total = qy.count()
    rows = qy.order_by(WaChat.last_message_at.desc()).offset(offset).limit(limit).all()
    nums = {c.chat_id.split("@")[0] for c in rows if c.kind == "individual"}
    leads = {w: lid for lid, w in db.query(Lead.id, Lead.whatsapp).filter(Lead.tenant_id == ctx.tenant.id, Lead.whatsapp.in_(nums)).all()} if nums else {}
    nameless: dict[str, dict[str, str]] = {}
    for c in rows:
        if c.kind == "individual" and not c.name:
            nameless.setdefault(c.instance_id, {})[c.chat_id] = ""
    for iid, ids in nameless.items():
        ids.update(chatlog.lookup_names(db, iid, list(ids)))
    return {"total": total, "items": [{
        "instanceId": c.instance_id, "chatId": c.chat_id, "kind": c.kind,
        "name": c.name or (nameless.get(c.instance_id, {}).get(c.chat_id) or ("+" + chatlog.digits_of(c.chat_id) if c.kind == "individual" else "Group (name loading…)")), "aiMuted": c.ai_muted,
        "lastBody": c.last_body, "lastDirection": c.last_direction, "lastAt": _iso(c.last_message_at), "unread": c.unread,
        "leadId": leads.get(c.chat_id.split("@")[0]) if c.kind == "individual" else None} for c in rows]}


def _messages_out(db: Session, instance_id: str, rows: list[WaMessage]) -> list[dict[str, Any]]:
    """Messages as the page shows them: with the sender's name (own name in the message, else another message of theirs, else the address book) and phone."""
    known: dict[str, str] = {}
    for m in rows:
        if m.author and m.author_name:
            known[m.author] = m.author_name
    missing = [m.author for m in rows if m.author and m.author not in known]
    if missing:
        known.update(chatlog.lookup_names(db, instance_id, list(dict.fromkeys(missing))))
    out = []
    for m in rows:
        phone = m.author_phone or chatlog.phone_of(m.author)
        out.append({"id": m.id, "waId": m.wa_id or "", "direction": m.direction, "body": m.body, "mediaKind": m.media_kind, "mime": m.media_mime, "fileName": m.media_name, "size": m.media_size,
                    "author": m.author, "authorName": m.author_name or known.get(m.author, ""), "authorPhone": phone, "at": _iso(m.created_at), "source": m.source,
                    "quoted": {"id": m.quoted_id, "body": m.quoted_body} if (m.quoted_id or m.quoted_body) else None})
    return out


@router.get("/chats/messages")
def chat_messages(instance_id: str, chat_id: str, limit: int = Query(80, ge=1, le=200), before: str = "", ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    _inst(db, ctx, instance_id)
    qy = db.query(WaMessage).filter(WaMessage.tenant_id == ctx.tenant.id, WaMessage.instance_id == instance_id, WaMessage.chat_id == chat_id)
    if before:
        try:
            qy = qy.filter(WaMessage.created_at < datetime.fromisoformat(before.replace("Z", "+00:00")))
        except ValueError:
            raise HTTPException(422, "bad `before` time")
    rows = qy.order_by(WaMessage.created_at.desc()).limit(limit).all()
    return {"items": _messages_out(db, instance_id, list(reversed(rows)))}


class ReadIn(BaseModel):
    instanceId: str
    chatId: str


@router.post("/chats/read")
def mark_read(body: ReadIn, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, bool]:
    db.query(WaChat).filter(WaChat.tenant_id == ctx.tenant.id, WaChat.instance_id == body.instanceId, WaChat.chat_id == body.chatId).update({"unread": 0}, synchronize_session=False)
    db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- writing in a chat (text, file, voice note)
def _prepare_send(db: Session, ctx: TCtx, instance_id: str, chat_id: str, quoted_id: str) -> tuple[Instance, WaChat, str]:
    """Every rule a typed message must pass BEFORE anything is counted or sent. Only chats that already exist in the list can be written to:
    starting conversations with new numbers is outreach (with its own limits and opt-out handling), not a chat window."""
    inst = _inst(db, ctx, instance_id)
    if access.trial_expired(ctx.tenant):
        raise HTTPException(402, access.TRIAL_ENDED_MSG)
    if inst.over_limit:
        raise HTTPException(403, "This number is over your plan's limit and is paused.")
    if inst.status != "ready" or not inst.openwa_id:
        raise HTTPException(409, f"This number is not connected (status: {inst.status}). Link it from WhatsApp numbers first.")
    chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == chat_id, WaChat.tenant_id == ctx.tenant.id).first()
    if chat is None:
        raise HTTPException(404, "This chat is not in your list. Open it from the list first.")
    if chat.kind == "individual":
        lead = db.query(Lead.status).filter(Lead.tenant_id == ctx.tenant.id, Lead.whatsapp == chatlog.digits_of(chat.chat_id)).first()
        if lead is not None and lead.status == "stop":
            raise HTTPException(409, "This person opted out (STOP) and must not be messaged.")
    elif chat.announce and chat.is_admin is False:
        raise HTTPException(409, "Only admins can post in this group, and this number is not an admin.")
    quoted = ""
    if quoted_id:
        if not db.query(WaMessage.id).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat.chat_id, WaMessage.wa_id == quoted_id).first():
            raise HTTPException(422, "The message you are replying to was not found.")
        quoted = quoted_id
    try:
        k = f"chat:send:{inst.id}:{int(time.time() // 60)}"
        n = int(rds.incr(k))
        if n == 1:
            rds.expire(k, 120)
        if n > SEND_PER_MIN:
            raise HTTPException(429, f"Too many messages in a minute (limit {SEND_PER_MIN}). Wait a moment.")
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001  no Redis: the plan quota below still applies
        log.warning("send rate limit unavailable")
    return inst, chat, quoted


async def _deliver(db: Session, ctx: TCtx, inst: Instance, chat: WaChat, *, body: str, media_kind: str | None, media_mime: str, media_name: str, media_size: int | None,
                   quoted_id: str, send: Callable[[], Awaitable[dict[str, Any]]]) -> WaMessage:
    """Count the message against the plan, send it, log it. A definite failure gives the quota back; an unsure one (the gateway did not answer) does not
    and is never retried automatically: it may have gone out."""
    ev = reserve_message(db, ctx.tenant.id, inst.id, None)  # 429 when the plan's daily limit is used up
    try:
        res: dict[str, Any] = {"messageId": f"fake-{int(time.time() * 1000)}"} if settings.outreach_fake_send else await send()
    except wa.WAError as e:
        if e.status == 503:
            raise HTTPException(502, "Not sure whether it was sent (WhatsApp did not answer). Check your phone before sending it again.")
        refund(db, ev)
        if e.status == 429:
            raise HTTPException(429, f"Not sent: WhatsApp's safety limit for this number was reached ({str(e)[:120]}). Try again later.")
        if e.status == 413:
            raise HTTPException(413, "The file is too large for WhatsApp.")
        raise HTTPException(502, f"WhatsApp gateway: {str(e)[:200]}")
    except Exception:  # noqa: BLE001
        refund(db, ev)
        log.exception("chat send failed")
        raise HTTPException(500, "Could not send. Nothing was counted.")
    wa_id = chatlog.norm_wa_id(str(res.get("messageId") or res.get("id") or "")) or None
    rec = {"chat_id": chat.chat_id, "kind": chat.kind, "direction": "out", "body": body, "media_kind": media_kind, "wa_id": wa_id, "ts": None, "author": "", "author_name": "", "author_phone": "",
           "chat_name": "", "media_mime": media_mime, "media_name": media_name, "media_size": media_size, "quoted_id": quoted_id, "quoted_body": ""}
    if quoted_id:
        q = db.query(WaMessage.body, WaMessage.media_kind).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat.chat_id, WaMessage.wa_id == quoted_id).first()
        if q:
            rec["quoted_body"] = chatlog.preview_text(q[0], q[1])[:300]
    row = chatlog.store(db, inst, rec, source="manual")
    if row is None:  # the gateway's own `message.sent` was logged first
        row = db.query(WaMessage).filter(WaMessage.instance_id == inst.id, WaMessage.wa_id == wa_id).first() if wa_id else None
    if row is None:
        raise HTTPException(502, "Sent, but it could not be shown here. Reload the chat.")
    return row


class SendIn(BaseModel):
    instanceId: str
    chatId: str = Field(min_length=3, max_length=80)
    text: str = Field(min_length=1, max_length=4096)
    quotedId: str = Field(default="", max_length=120)


@router.post("/chats/send", status_code=201)
async def chat_send_text(body: SendIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "Write a message first")
    inst, chat, quoted = _prepare_send(db, ctx, body.instanceId, body.chatId, body.quotedId)
    sid, cid = inst.openwa_id or "", chat.chat_id  # plain values: the ORM objects expire when the quota reservation commits
    row = await _deliver(db, ctx, inst, chat, body=text[:chatlog.MAX_BODY], media_kind=None, media_mime="", media_name="", media_size=None, quoted_id=quoted,
                         send=lambda: wa.send_text(sid, cid, text, quoted_id=quoted))
    return _messages_out(db, inst.id, [row])[0]


async def _read_upload(request: Request, file: UploadFile, limit: int) -> bytes:
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > limit + 512 * 1024:  # refuse a huge upload before reading it
        raise HTTPException(413, f"The file is too large (limit {limit // (1024 * 1024)} MB).")
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"The file is too large (limit {limit // (1024 * 1024)} MB).")
    return data


@router.post("/chats/send-file", status_code=201)
async def chat_send_file(request: Request, instance_id: str = Form(...), chat_id: str = Form(...), caption: str = Form(""), quoted_id: str = Form(""), file: UploadFile = File(...),
                         ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """One picture / video / audio file / document. Its type is decided from its content (not from the name the browser claims) and must be on the allow-list."""
    caption = caption.strip()
    if len(caption) > 1024:
        raise HTTPException(422, "The caption can be at most 1024 characters")
    inst, chat, quoted = _prepare_send(db, ctx, instance_id, chat_id, quoted_id)
    data = await _read_upload(request, file, wa.MAX_MEDIA_BYTES)
    kind, mime, name = chatsend.classify(file.filename or "", data)
    sid, cid = inst.openwa_id or "", chat.chat_id
    if kind == "audio":
        caption = ""  # WhatsApp has no caption on an audio file

    async def go() -> dict[str, Any]:
        async with _uploads():
            if kind == "audio":
                return await wa.send_audio(sid, cid, data=data, mimetype=mime, ptt=False, quoted_id=quoted)
            return await wa.send_media(sid, cid, kind, data=data, mimetype=mime, filename=name, caption=caption, quoted_id=quoted)

    shown = "voice" if kind == "audio" else kind
    row = await _deliver(db, ctx, inst, chat, body=caption, media_kind=shown, media_mime=mime, media_name=name, media_size=len(data), quoted_id=quoted, send=go)
    chatsend.keep_sent(row.id, shown, mime, data)
    return _messages_out(db, inst.id, [row])[0]


@router.post("/chats/send-voice", status_code=201)
async def chat_send_voice(request: Request, instance_id: str = Form(...), chat_id: str = Form(...), quoted_id: str = Form(""), file: UploadFile = File(...),
                          ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """A voice note recorded in the browser. WhatsApp only plays Ogg/Opus as a voice note: Chrome records WebM and Safari MP4, so those are converted
    by the gateway's ffmpeg first (needs MEDIA_CONVERSION_ENABLED on the gateway)."""
    inst, chat, quoted = _prepare_send(db, ctx, instance_id, chat_id, quoted_id)
    data = await _read_upload(request, file, MAX_VOICE_BYTES)
    fmt = chatsend.sniff_audio(data)
    if not fmt:
        raise HTTPException(415, "This recording is not in a format we can send.")
    sid, cid = inst.openwa_id or "", chat.chat_id
    mime = "audio/ogg; codecs=opus"
    if fmt != "ogg-opus":
        if not await wa.conversion_available(sid):
            raise HTTPException(503, "Voice notes need the audio converter on the server, and it is not switched on yet. Ask your administrator.")
        try:
            data, mime = await wa.convert_voice(sid, data)
        except wa.WAError as e:
            raise HTTPException(422 if e.status in (400, 413) else 502, f"The recording could not be converted ({str(e)[:100]}).")
    out_bytes = data

    async def go() -> dict[str, Any]:
        async with _uploads():
            return await wa.send_audio(sid, cid, data=out_bytes, mimetype=mime, ptt=True, quoted_id=quoted)

    row = await _deliver(db, ctx, inst, chat, body="", media_kind="voice", media_mime="audio/ogg", media_name="voice-note.ogg", media_size=len(out_bytes), quoted_id=quoted, send=go)
    chatsend.keep_sent(row.id, "voice", "audio/ogg", out_bytes)
    return _messages_out(db, inst.id, [row])[0]


# ---------------------------------------------------------------- profile picture and message files (served from our server)
def _no_store(status: int) -> Response:
    return Response(status_code=status, headers={"Cache-Control": "no-store", "Retry-After": "60"})


@router.get("/chats/avatar")
async def chat_avatar(instance_id: str, chat_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> Response:
    """The small JPEG profile picture of a chat or group (404 = none, 503 = WhatsApp is busy: the page shows the initials either way)."""
    inst = _inst(db, ctx, instance_id)
    if not avatars.CHAT_ID_RE.match(chat_id):
        raise HTTPException(422, "bad chat id")
    chat = db.query(WaChat.kind).filter(WaChat.instance_id == inst.id, WaChat.chat_id == chat_id).first()
    if chat is None:
        raise HTTPException(404, "chat not found")
    known, pic = avatars.cached(inst.id, chat_id)
    if not inst.show_avatars:  # pictures are switched off for this number: nothing is ever asked from WhatsApp (an old cached copy is not shown either)
        return Response(status_code=404, headers={"Cache-Control": "no-store"})
    if not known and (inst.status != "ready" or not inst.openwa_id):
        return _no_store(503)
    try:
        pic = pic if known else await avatars.get_avatar(inst.id, inst.openwa_id or "", chat_id, chat[0] == "group")
    except avatars.Later:
        return _no_store(503)
    except wa.WAError:
        return _no_store(502)
    if pic is None:
        return Response(status_code=404, headers={"Cache-Control": "private, max-age=21600"})
    return Response(pic, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=21600", "X-Content-Type-Options": "nosniff"})


@router.get("/chats/media")
async def chat_media(instance_id: str, message_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> Response:
    """The file of one message: our small copy when we sent it, otherwise the one the gateway downloaded when it arrived (it keeps them for a limited time)."""
    inst = _inst(db, ctx, instance_id)
    m = db.query(WaMessage).filter(WaMessage.id == message_id, WaMessage.instance_id == inst.id, WaMessage.tenant_id == ctx.tenant.id).first()
    if m is None or not m.media_kind:
        raise HTTPException(404, "no file")
    if m.direction == "out":
        got = chatsend.get_sent(m.id)
        if got:
            ctype, headers = chatsend.serve_headers(got[1], m.media_name or "file")
            return Response(got[0], media_type=ctype, headers=headers)
    if not m.wa_id or not inst.openwa_id:
        raise HTTPException(404, "The file is not available")
    try:
        data, gw_type, gw_name = await wa.get_media(inst.openwa_id, m.chat_id, m.wa_id)
    except wa.WAError as e:
        if e.status in (400, 404):
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=300"})
        raise HTTPException(502, "WhatsApp gateway could not return the file")
    ctype, headers = chatsend.serve_headers(m.media_mime or gw_type, m.media_name or gw_name or "file")
    return Response(data, media_type=ctype, headers=headers)


# ---------------------------------------------------------------- groups
def _group_out(g: WaChat) -> dict[str, Any]:
    return {"chatId": g.chat_id, "name": g.name or "Group (name loading…)", "members": g.members, "isAdmin": g.is_admin, "announce": g.announce, "lastAt": _iso(g.last_message_at), "detailsAt": _iso(g.details_at),
            "aiMuted": g.ai_muted}


@router.get("/groups")
def list_groups(instance_id: str, q: str = "", ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    _inst(db, ctx, instance_id)
    qy = db.query(WaChat).filter(WaChat.tenant_id == ctx.tenant.id, WaChat.instance_id == instance_id, WaChat.kind == "group")
    if q.strip():
        qy = qy.filter(WaChat.name.ilike(f"%{q.strip()[:60]}%"))
    rows = qy.order_by(func.lower(WaChat.name)).limit(1000).all()
    return {"items": [_group_out(g) for g in rows], "total": len(rows)}


async def _details_task(instance_id: str, ids: list[str]) -> None:
    try:
        await chatlog.refresh_group_details(instance_id, ids)
    except Exception:  # noqa: BLE001
        logging.getLogger("chatlog").exception("group details task failed")


@router.post("/groups/refresh")
async def refresh_groups(body: InstanceIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Re-read the group list from WhatsApp (names appear at once); members / admin-only / 'am I admin' fill in over the next minute."""
    inst = _inst(db, ctx, body.instanceId)
    if inst.status != "ready" or not inst.openwa_id:
        raise HTTPException(409, f"This number is not connected (status: {inst.status})")
    try:
        groups = await wa.list_groups(inst.openwa_id)
    except wa.WAError as e:
        raise HTTPException(503 if e.status in (408, 429, 503) else 502, f"WhatsApp did not answer ({str(e)[:100]}). Wait a minute and try again.")
    ids: list[str] = []
    for g in groups:
        gid = chatlog._s(g.get("id"), 80)
        if gid.endswith("@g.us"):
            chatlog.upsert_chat(db, inst, gid, "group", chatlog._s(g.get("name"), 200))
            ids.append(gid)
    db.commit()
    stale = [i for (i,) in db.query(WaChat.chat_id).filter(WaChat.instance_id == inst.id, WaChat.kind == "group", WaChat.chat_id.in_(ids)).order_by(WaChat.details_at.asc().nullsfirst()).all()] if ids else []
    if stale:
        asyncio.create_task(_details_task(inst.id, stale))
    return {"groups": len(ids), "detailsComing": len(stale[:80])}


# ---------------------------------------------------------------- group sends
class GroupSendIn(BaseModel):
    instanceId: str
    chatIds: list[str] = Field(min_length=1, max_length=50)
    text: str = Field(default="", max_length=5000)
    assetId: str | None = None
    gapMin: int | None = Field(default=None, ge=5, le=900)
    gapMax: int | None = Field(default=None, ge=5, le=900)
    alsoStatus: bool = False


@router.get("/group-sends/limits")
def group_send_limits(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"maxGroups": settings.group_send_max_groups, "dailyMax": settings.group_send_daily_max, "gapFloor": settings.group_send_gap_min_floor, "dryRun": gs._dry_run(db, ctx.tenant.id),
            "planDailyMessages": ctx.tenant.plan.max_msgs_day, "statusTextMax": STATUS_TEXT_MAX}


@router.post("/group-sends/preview")
def group_send_preview(body: GroupSendIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _inst(db, ctx, body.instanceId)
    pv = gs.preview(db, ctx.tenant, inst, body.chatIds, body.text, body.assetId, body.gapMin, body.gapMax)
    if body.alsoStatus:
        pv["warnings"].extend(_status_warnings(db, ctx, inst, body))
    pv["alsoStatus"] = body.alsoStatus
    return pv


def _status_warnings(db: Session, ctx: TCtx, inst: Instance, body: GroupSendIn) -> list[str]:
    gs.status_check_text(body.text)
    return gs.status_warnings(db, ctx.tenant.id, inst)


def _job_out(j: GroupSend, items: list[GroupSendItem] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"id": j.id, "instanceId": j.instance_id, "status": j.status, "note": j.note, "text": j.text, "assetId": j.asset_id, "total": j.total, "sent": j.sent, "failed": j.failed,
                           "skipped": j.skipped, "gapMin": j.gap_min, "gapMax": j.gap_max, "nextAt": _iso(j.next_at), "resumeAt": _iso(j.resume_at), "createdAt": _iso(j.created_at), "finishedAt": _iso(j.finished_at),
                           "statusPostId": j.status_post_id, "statusNote": j.status_note, "campaignId": j.campaign_id, "postIndex": j.post_index}
    if items is not None:
        out["items"] = [{"chatId": i.chat_id, "name": i.group_name, "status": i.status, "error": i.error, "sentAt": _iso(i.sent_at)} for i in items]
    return out


@router.post("/group-sends", status_code=201)
async def group_send_create(body: GroupSendIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    inst = _inst(db, ctx, body.instanceId)
    if body.alsoStatus:
        _status_warnings(db, ctx, inst, body)  # only validates here (the text length); the warnings are for the preview
    job = gs.create(db, ctx.tenant, inst, ctx.user.id, body.chatIds, body.text, body.assetId, body.gapMin, body.gapMax)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="groupsend.create", detail=f"{job.total} groups via {inst.label}{' + status' if body.alsoStatus else ''}"))
    db.commit()
    if body.alsoStatus:
        await gs.status_too(db, ctx.tenant, inst, job, body.text.strip(), body.assetId)
    return _job_out(job)


@router.get("/group-sends")
def group_send_list(instance_id: str = "", ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    qy = db.query(GroupSend).filter(GroupSend.tenant_id == ctx.tenant.id)
    if instance_id:
        qy = qy.filter(GroupSend.instance_id == instance_id)
    return [_job_out(j) for j in qy.order_by(GroupSend.created_at.desc()).limit(30).all()]


def _job(db: Session, ctx: TCtx, job_id: str) -> GroupSend:
    j = db.query(GroupSend).filter(GroupSend.id == job_id, GroupSend.tenant_id == ctx.tenant.id).first()
    if not j:
        raise HTTPException(404, "send not found")
    return j


@router.get("/group-sends/{job_id}")
def group_send_get(job_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    j = _job(db, ctx, job_id)
    items = db.query(GroupSendItem).filter(GroupSendItem.send_id == j.id).order_by(GroupSendItem.position).all()
    return _job_out(j, items)


@router.post("/group-sends/{job_id}/{action}")
def group_send_action(job_id: str, action: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    if action not in ("pause", "resume", "cancel"):
        raise HTTPException(404, "unknown action")
    j = gs.set_state(db, _job(db, ctx, job_id), action)
    return _job_out(j)
