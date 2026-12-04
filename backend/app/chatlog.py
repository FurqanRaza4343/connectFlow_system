"""A copy of ALL chats of a linked number (people, groups, messages typed on the phone), for the Chats & groups page.

Strictly opt-in per number (`instances.sync_chats`): other people's messages are personal data, so nothing is stored unless the owner switches it on.
Sources: gateway webhooks (`message.received`, `message.sent`) as they happen, and an on-demand sync that asks the gateway for its chat list, group list and
the recent stored messages of the newest chats. The Baileys engine only knows what the session saw (WhatsApp sends one recent window when a number is linked),
so old history is NOT recoverable: the page says so.

The lead-gen Inbox (leads, STOP handling, AI replies) is untouched: it keeps working from the same webhook through its own code path."""
import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import wa_client as wa
from .db import SessionLocal
from .deps import rds
from .models import GroupSend, GroupSendItem, Instance, WaChat, WaMessage

log = logging.getLogger("chatlog")

MAX_BODY = 4000
MEDIA_WORD = {"image": "photo", "video": "video", "document": "document", "voice": "voice message", "audio": "voice message", "sticker": "sticker", "media": "file"}
SKIP_KINDS = {"status", "broadcast", "channel", "newsletter"}


def _s(v: object, limit: int = 4096) -> str:
    return str(v).strip()[:limit] if isinstance(v, (str, int, float)) and not isinstance(v, bool) else ""


def kind_of(chat_id: str, declared: str = "", is_group: bool | None = None) -> str:
    """individual | group | skip (status stories, broadcast lists, channels are not conversations)."""
    cid = (chat_id or "").lower()
    if cid.endswith("@newsletter") or cid.endswith("@broadcast") or cid == "status@broadcast":
        return "skip"
    if declared in SKIP_KINDS:
        return "skip"
    if is_group or declared == "group" or cid.endswith("@g.us"):
        return "group"
    return "individual"


def to_datetime(ts: object) -> datetime:
    """Gateway timestamps are unix seconds (a few paths give milliseconds); a missing or absurd value becomes 'now'."""
    try:
        n = float(ts)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    if n > 1e12:
        n /= 1000.0
    if n < 946684800 or n > 4102444800:  # before 2000 or after 2100
        return datetime.now(timezone.utc)
    return datetime.fromtimestamp(n, tz=timezone.utc)


def media_of(msg_type: str, has_media: bool = False) -> str | None:
    t = (msg_type or "").lower()
    if t in ("image", "video", "document", "sticker"):
        return t
    if t in ("audio", "voice", "ptt"):
        return "voice"
    if t in ("text", "chat", "", "unknown"):
        return "media" if has_media else None
    return t[:12]


def preview_text(body: str, media_kind: str | None) -> str:
    b = " ".join((body or "").split())
    if b:
        return b[:300]
    return f"[{MEDIA_WORD.get(media_kind or '', media_kind or 'message')}]" if media_kind else ""


def digits_of(chat_id: str) -> str:
    return re.sub(r"\D", "", (chat_id or "").split("@")[0])


def norm_wa_id(raw: str) -> str:
    """The raw WhatsApp message id. Some gateway paths answer with the serialised form `true_<chat>_<id>[_<participant>]`: keep just `<id>`."""
    r = (raw or "").strip()
    if r.startswith(("true_", "false_")):
        parts = r.split("_")
        if len(parts) >= 3 and parts[2]:
            return parts[2][:120]
    return r[:120]


def _dict(v: object) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def person_name(data: dict[str, Any]) -> str:
    """The sender's display name from a message payload: the address-book name, else the name they chose themselves (`contact.pushName`)."""
    c = _dict(data.get("contact"))
    return _s(c.get("name") or c.get("pushName") or c.get("shortName") or data.get("chatName") or data.get("pushName") or data.get("notifyName"), 120)


def phone_of(author: str, sender_phone: str = "") -> str:
    """Phone digits of a group member: the gateway's resolved number, else the digits of a plain `@c.us` id (an `@lid` id is not a phone number)."""
    sp = re.sub(r"\D", "", sender_phone or "")
    if sp:
        return sp[:20]
    a = (author or "").lower()
    return digits_of(a)[:20] if a.endswith("@c.us") or a.endswith("@s.whatsapp.net") else ""


def parse_event(event: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Gateway message payload -> a normalised record, or None when it is not a conversation message (status stories, channels, empty).
    The file bytes are never copied here: only its kind, type, name and size, so the page can show a placeholder and fetch the file on demand."""
    from_me = bool(data.get("fromMe")) or event == "message.sent"
    frm, to = _s(data.get("from")), _s(data.get("to"))
    chat_id = _s(data.get("chatId")) or (to if from_me else frm)
    if not chat_id:
        return None
    kind = kind_of(chat_id, _s(data.get("kind"), 16), bool(data.get("isGroup")))
    if kind == "skip" or data.get("isStatusBroadcast"):
        return None
    media = _dict(data.get("media"))
    body = _s(data.get("body")) or _s(data.get("text"))
    mk = media_of(_s(data.get("type"), 24).lower(), bool(data.get("hasMedia")) or bool(media))
    if not body and not mk:
        return None
    author = _s(data.get("author"), 80) if kind == "group" and not from_me else ""
    name = person_name(data)
    quoted = _dict(data.get("quotedMessage"))
    size = media.get("sizeBytes")
    return {
        "chat_id": chat_id[:80], "kind": kind, "direction": "out" if from_me else "in", "body": body[:MAX_BODY], "media_kind": mk,
        "wa_id": (norm_wa_id(_s(data.get("id")) or _s(data.get("messageId"))) or None), "ts": data.get("timestamp"), "author": author,
        "author_name": name if kind == "group" and not from_me else "",
        "author_phone": phone_of(author, _s(data.get("senderPhone"), 32)) if author else "",
        "chat_name": name[:200] if kind == "individual" and not from_me else "",
        "media_mime": _s(media.get("mimetype"), 80).split(";")[0].strip().lower() if mk else "", "media_name": _s(media.get("filename"), 200) if mk else "",
        "media_size": int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) and 0 <= size < 2**31 else None,
        "quoted_id": norm_wa_id(_s(quoted.get("id"))), "quoted_body": " ".join(_s(quoted.get("body"), 300).split()),
    }


TWIN_WINDOW_S = 90


def _outgoing_twin(db: Session, inst: Instance, rec: dict[str, Any], when: datetime) -> bool:
    """The same outgoing text/file was just logged by us (a send from this page) and now the gateway's own `message.sent` arrives for it under another id form."""
    if rec["direction"] != "out":
        return False
    q = db.query(WaMessage.id).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == rec["chat_id"], WaMessage.direction == "out",
                                      WaMessage.source.in_(("manual", "groupsend", "ai")), WaMessage.body == rec.get("body", ""),
                                      WaMessage.created_at >= when - timedelta(seconds=TWIN_WINDOW_S), WaMessage.created_at <= when + timedelta(seconds=TWIN_WINDOW_S))
    mk = rec.get("media_kind")
    q = q.filter(WaMessage.media_kind == mk) if mk else q.filter(WaMessage.media_kind.is_(None))
    return q.first() is not None


def record(db: Session, inst: Instance, rec: dict[str, Any], *, source: str = "webhook", count_unread: bool = True) -> bool:
    """Store one message (deduplicated by the WhatsApp message id) and refresh its chat row. Returns False for a duplicate."""
    return store(db, inst, rec, source=source, count_unread=count_unread) is not None


def store(db: Session, inst: Instance, rec: dict[str, Any], *, source: str = "webhook", count_unread: bool = True) -> WaMessage | None:
    """Like `record`, but returns the stored row (None for a duplicate)."""
    wa_id = rec.get("wa_id")
    if wa_id and db.query(WaMessage.id).filter(WaMessage.instance_id == inst.id, WaMessage.wa_id == wa_id).first():
        return None
    when = to_datetime(rec.get("ts"))
    if source in ("webhook", "sync") and _outgoing_twin(db, inst, rec, when):
        return None
    row = WaMessage(tenant_id=inst.tenant_id, instance_id=inst.id, chat_id=rec["chat_id"], wa_id=wa_id, direction=rec["direction"], author=rec.get("author", ""),
                    author_name=rec.get("author_name", ""), author_phone=rec.get("author_phone", ""), body=rec.get("body", ""), media_kind=rec.get("media_kind"), source=source, created_at=when,
                    media_mime=rec.get("media_mime", ""), media_name=rec.get("media_name", ""), media_size=rec.get("media_size"),
                    quoted_id=rec.get("quoted_id", ""), quoted_body=rec.get("quoted_body", ""))
    db.add(row)
    chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == rec["chat_id"]).first()
    if chat is None:
        chat = WaChat(tenant_id=inst.tenant_id, instance_id=inst.id, chat_id=rec["chat_id"], kind=rec["kind"])
        db.add(chat)
    if rec.get("chat_name") and not chat.name:
        chat.name = rec["chat_name"][:200]
    if chat.last_message_at is None or when >= chat.last_message_at:
        chat.last_message_at = when
        chat.last_body = preview_text(rec.get("body", ""), rec.get("media_kind"))
        chat.last_direction = rec["direction"]
    if rec["direction"] == "in" and count_unread:
        chat.unread = (chat.unread or 0) + 1
    elif rec["direction"] == "out":
        chat.unread = 0
    chat.updated_at = datetime.now(timezone.utc)
    db.commit()
    return row


def record_event(db: Session, inst: Instance, event: str, data: dict[str, Any]) -> None:
    """Webhook entry point: no-op unless the owner switched 'Keep all chats' on for this number. Never raises into the webhook handler."""
    if not inst.sync_chats:
        return
    try:
        rec = parse_event(event, data)
        if rec:
            record(db, inst, rec)
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("could not store a chat message")


def note_phone(db: Session, inst: Instance, phone: str) -> dict[str, int] | None:
    """The gateway told us which phone this slot is linked to (from a webhook OR a status refresh: both go through here).
    Returns what was wiped when it is a DIFFERENT account than the one the stored chats belong to, else None."""
    digits = re.sub(r"\D", "", phone or "")[:32]
    if not digits:
        return None
    inst.phone = phone[:32]
    wiped = None
    if inst.chats_phone and inst.chats_phone != digits:
        wiped = reset_for_new_number(db, inst)
    inst.chats_phone = digits
    return wiped


_GROUP_LOOKUP_TTL_S = 600
_bg: set["asyncio.Task[None]"] = set()


def spawn(coro: Any) -> None:
    """Run a coroutine in the background and keep a reference to it (an unreferenced task can be garbage-collected half way)."""
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)


async def resolve_group_name(inst_id: str, chat_id: str) -> None:
    """A message from a NEW group (or one we never saw a name for) arrives without the group's subject: ask the gateway once (members, admin-only and
    'am I admin' come with it). At most one lookup per group per 10 minutes. Never raises."""
    try:
        if not chat_id.endswith("@g.us") or not rds.set(f"gname:{inst_id}:{chat_id}", "1", nx=True, ex=_GROUP_LOOKUP_TTL_S):
            return
        await refresh_group_details(inst_id, [chat_id], pause=0)
    except Exception:  # noqa: BLE001
        log.warning("could not look up a group name")


def reset_for_new_number(db: Session, inst: Instance) -> dict[str, int]:
    """A DIFFERENT WhatsApp account was linked to this slot: the stored chats, messages, names and pictures belong to someone else's account and must not
    be shown (or sent to) under the new one. Wipes the copy, switches 'Keep all chats' and pictures off (the new account's owner has not agreed to either)
    and cancels group sends that were aimed at the old account's groups."""
    now = datetime.now(timezone.utc)
    msgs = db.query(WaMessage).filter(WaMessage.instance_id == inst.id).delete(synchronize_session=False)
    chats = db.query(WaChat).filter(WaChat.instance_id == inst.id).delete(synchronize_session=False)
    jobs = db.query(GroupSend).filter(GroupSend.instance_id == inst.id, GroupSend.status.in_(("running", "paused"))).all()
    for j in jobs:
        db.query(GroupSendItem).filter(GroupSendItem.send_id == j.id, GroupSendItem.status == "pending").update({"status": "skipped", "error": "The linked number changed"}, synchronize_session=False)
        j.status, j.finished_at, j.next_at, j.resume_at, j.note = "cancelled", now, None, None, "Cancelled: a different WhatsApp number was linked."
    inst.sync_chats, inst.show_avatars, inst.chats_synced_at = False, False, None
    db.commit()
    try:
        rds.delete(_names_key(inst.id), f"av:wait:{inst.id}")
        for k in rds.scan_iter(f"av:{inst.id}:*"):
            rds.delete(k)
    except Exception:  # noqa: BLE001
        log.warning("could not clear cached names/pictures")
    return {"messages": int(msgs), "chats": int(chats), "jobs": len(jobs)}


# ---------------------------------------------------------------- names (address book + what people call themselves)
NAMES_TTL_S = 7 * 86400


def _names_key(inst_id: str) -> str:
    return f"wa:names:{inst_id}"


def lookup_names(db: Session, inst_id: str, jids: list[str]) -> dict[str, str]:
    """jid -> display name for people we have no name for in the message row itself: the saved address-book name (refreshed by 'Load recent chats'),
    else the name of their own chat with us. Missing ones are simply absent (the page then shows their number)."""
    want = {j: digits_of(j) for j in dict.fromkeys(jids) if j}
    out: dict[str, str] = {}
    if not want:
        return out
    try:
        vals = rds.hmget(_names_key(inst_id), list(dict.fromkeys(d for d in want.values() if d)))
        by_digits = {d: v for d, v in zip(dict.fromkeys(d for d in want.values() if d), vals) if v}
    except Exception:  # noqa: BLE001  names are a convenience: a Redis hiccup must not break the thread
        by_digits = {}
    for j, d in want.items():
        if by_digits.get(d):
            out[j] = by_digits[d]
    left = [j for j in want if j not in out and want[j]]
    if left:
        rows = db.query(WaChat.chat_id, WaChat.name).filter(WaChat.instance_id == inst_id, WaChat.kind == "individual", WaChat.name != "",
                                                           WaChat.chat_id.in_([f"{want[j]}@c.us" for j in left])).all()
        known = {digits_of(cid): nm for cid, nm in rows}
        for j in left:
            if known.get(want[j]):
                out[j] = known[want[j]]
    return out


async def load_contact_names(inst_id: str, sid: str, pages: int = 3) -> int:
    """Pull the number's address book (names) from the gateway into Redis, so group members and chats show names instead of numbers."""
    mapping: dict[str, str] = {}
    for p in range(max(1, pages)):
        try:
            rows = await wa.list_contacts(sid, 1000, p * 1000)
        except wa.WAError:
            break
        for c in rows:
            nm = _s(c.get("name") or c.get("pushName") or c.get("shortName"), 120)
            if not nm:
                continue
            for key in (c.get("number"), c.get("id")):
                d = digits_of(_s(key, 80)) if _s(key, 80) else ""
                if d:
                    mapping[d] = nm
        if len(rows) < 1000:
            break
    if mapping:
        try:
            k = _names_key(inst_id)
            items = list(mapping.items())
            for i in range(0, len(items), 500):
                rds.hset(k, mapping=dict(items[i:i + 500]))
            rds.expire(k, NAMES_TTL_S)
        except Exception:  # noqa: BLE001
            log.warning("could not cache contact names")
    return len(mapping)


# ---------------------------------------------------------------- reading
def upsert_chat(db: Session, inst: Instance, chat_id: str, kind: str, name: str, ts: object = None, last_body: str = "", unread: int | None = None) -> WaChat:
    chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == chat_id).first()
    if chat is None:
        chat = WaChat(tenant_id=inst.tenant_id, instance_id=inst.id, chat_id=chat_id, kind=kind)
        db.add(chat)
    chat.kind = kind
    if name:
        chat.name = name[:200]
    if ts is not None:
        when = to_datetime(ts)
        if chat.last_message_at is None or when >= chat.last_message_at:
            chat.last_message_at = when
            if last_body:
                chat.last_body = " ".join(last_body.split())[:300]
    if unread is not None:
        chat.unread = max(0, int(unread))
    chat.updated_at = datetime.now(timezone.utc)
    return chat


async def sync_from_gateway(inst_id: str, *, history_chats: int = 25, per_chat: int = 30) -> dict[str, Any]:
    """Ask the gateway for its chat list, its groups and the recent stored messages of the newest chats. Safe to run again (deduplicated).
    Every step is guarded: WhatsApp sometimes answers 429/408 for the group list: that is reported, the rest still lands."""
    out: dict[str, Any] = {"chats": 0, "groups": 0, "messages": 0, "warnings": []}
    with SessionLocal() as db:
        inst = db.get(Instance, inst_id)
        if inst is None or not inst.openwa_id:
            raise wa.WAError(404, "number not found")
        sid, tenant_id = inst.openwa_id, inst.tenant_id
        try:
            chats = await wa.list_chats(sid, 300)
            for c in chats:
                cid = _s(c.get("id"), 80)
                kind = kind_of(cid, _s(c.get("kind"), 16), bool(c.get("isGroup")))
                if not cid or kind == "skip":
                    continue
                upsert_chat(db, inst, cid, kind, _s(c.get("name"), 200), c.get("timestamp"), _s(c.get("lastMessage"), 300), c.get("unreadCount") if isinstance(c.get("unreadCount"), int) else None)
                out["chats"] += 1
            db.commit()
        except wa.WAError as e:
            out["warnings"].append(f"chat list: {str(e)[:120]}")
        try:
            for g in await wa.list_groups(sid):
                gid = _s(g.get("id"), 80)
                if gid:
                    upsert_chat(db, inst, gid, "group", _s(g.get("name"), 200))
                    out["groups"] += 1
            db.commit()
        except wa.WAError as e:
            out["warnings"].append(f"group list: {str(e)[:120]} (try again in a minute)")
        try:
            out["names"] = await load_contact_names(inst.id, sid)
            nameless = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.kind == "individual", WaChat.name == "").limit(500).all()
            if nameless:
                got = lookup_names(db, inst.id, [c.chat_id for c in nameless])
                for nc in nameless:
                    if got.get(nc.chat_id):
                        nc.name = got[nc.chat_id][:200]
                db.commit()
        except Exception:  # noqa: BLE001  the address book is a bonus: never fail the whole sync because of it
            db.rollback()
            out["warnings"].append("address book names could not be loaded")
        newest = [r[0] for r in db.query(WaChat.chat_id).filter(WaChat.instance_id == inst.id).order_by(WaChat.last_message_at.desc().nullslast()).limit(history_chats).all()]
        for cid in newest:
            try:
                msgs = await wa.list_messages(sid, cid, per_chat)
            except wa.WAError as e:
                out["warnings"].append(f"history of one chat: {str(e)[:80]}")
                break
            for m in reversed(msgs):  # oldest first
                direction = "out" if _s(m.get("direction")).lower().startswith("out") else "in"
                rec = parse_event("message.sent" if direction == "out" else "message.received", {**m, "chatId": cid, "fromMe": direction == "out", "id": m.get("waMessageId") or m.get("id")})
                if rec and record(db, inst, rec, source="sync", count_unread=False):
                    out["messages"] += 1
            await asyncio.sleep(0.15)
        inst.chats_synced_at = datetime.now(timezone.utc)
        db.commit()
        out["total"] = db.query(func.count(WaChat.id)).filter(WaChat.instance_id == inst.id).scalar() or 0
        _ = tenant_id
    return out


async def refresh_group_details(inst_id: str, group_ids: list[str], pause: float = 0.8) -> None:
    """Members, 'only admins can post' and whether the linked number is an admin: one gateway call per group, spaced out (WhatsApp rate-limits this)."""
    with SessionLocal() as db:
        inst = db.get(Instance, inst_id)
        if inst is None or not inst.openwa_id:
            return
        me = re.sub(r"\D", "", inst.phone or "")
        for gid in group_ids[:80]:
            try:
                info = await wa.get_group(inst.openwa_id, gid)
            except wa.WAError as e:
                log.warning("group details failed (%s): %s", gid[:12], str(e)[:80])
                if e.status in (429, 503):
                    break
                continue
            parts = info.get("participants") if isinstance(info.get("participants"), list) else []
            is_admin: bool | None = None
            if me and parts:
                mine = [p for p in parts if isinstance(p, dict) and (re.sub(r"\D", "", _s(p.get("number")) or _s(p.get("id")).split("@")[0]) == me)]
                is_admin = bool(mine and (mine[0].get("isAdmin") or mine[0].get("isSuperAdmin")))
            chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == gid).first()
            if chat is not None:
                if _s(info.get("name"), 200):
                    chat.name = _s(info.get("name"), 200)
                chat.members = len(parts) if parts else chat.members
                chat.announce = bool(info.get("announce") or info.get("isAnnounce")) if ("announce" in info or "isAnnounce" in info) else chat.announce
                chat.is_admin = is_admin if is_admin is not None else chat.is_admin
                chat.details_at = datetime.now(timezone.utc)
                db.commit()
            await asyncio.sleep(pause)
