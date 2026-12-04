"""AI auto-reply for the PERSONAL chats and GROUPS of a linked number (not outreach to leads: that has its own pipeline).

Opt-in per number, and only after the owner confirmed a scope (personal / groups / everything) in the page. It is built to be conservative, because an assistant
that answers a personal number by itself can annoy people and get the number banned:
  * only messages that arrive AFTER it was switched on and are less than 2 minutes old (never the backlog), only text;
  * it waits ~6 s so several quick messages are answered once, and 4-12 s more before sending (it is not instant);
  * it stays silent for 30 minutes after the owner wrote in that chat themselves (a person took over);
  * at most 8 replies an hour in one chat and 100 a day per number, plus the workspace's message quota and AI allowance;
  * groups: only when the number is mentioned or its message is replied to (unless the owner explicitly chose "every message");
  * never in a chat that gets a daily group campaign post (a group or a person that is a target of an unfinished campaign): the post is a broadcast of the owner;
  * never in a chat of an Outreach lead (Outreach answers those), never to someone who asked to stop, never in a chat the owner paused;
  * anything sensitive / unknown is NOT answered: the owner gets a notification instead;
  * Dry-run (Outreach settings) is honoured: the AI writes what it WOULD send into the activity log and sends nothing;
  * it writes as the person (the sender name of the Outreach setup): no "automated reply" line, nothing that says it is an assistant or an AI (replies that would are not sent).
Every decision (sent / dry / skipped + why / failed) is written to `ai_chat_log`, which the page shows."""
import asyncio
import logging
import random
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_

from . import access, ai, assetlib, chatlog, gcampaign, media, storage, wa_client as wa
from .config import settings
from .db import SessionLocal
from .deps import rds
from .models import AiChatLog, Instance, Lead, Tenant, WaChat, WaMessage
from .quota import day_start, refund, reserve_message

log = logging.getLogger("chatai")

DEBOUNCE_S = 4
PAUSE_S = (2.0, 6.0)          # the short pause before sending, so the answer does not appear in the same instant
SLOW_REPLY_S = 30           # a reply later than this is written to the log as a warning, with where the time went
MAX_AGE_S = 240            # a message older than this is backlog (the number was offline): never answered. Waiting for the cooldown / a busy chat must not push a real message over it
HUMAN_QUIET_MIN = 30
COOLDOWN_S = 8             # the minimum gap between two answers in one chat: a message that arrives inside it WAITS for the rest of the gap, it is never dropped
LOCK_WAIT_S = 100          # how long a message waits while another answer for the same chat is being written
PER_CHAT_PER_HOUR = 8
MODES = ("off", "personal", "groups", "all")
STOP_RE = re.compile(r"^\s*(stop|unsubscribe|band karo|mat bhejo|msg mat karo|don'?t (message|text)( me)?)[.! ]*$", re.I)

_tasks: set[asyncio.Task[None]] = set()
_OLD_BANNER = re.compile(r"^\(Automated reply from [^)\n]*\)\s*", re.I)       # the line older replies started with (removed): never shown to the model again


# ---------------------------------------------------------------- pure rules (unit-tested)
def is_addressed(body: str, mentions: list[str], quoted_id: str, own_wa_ids: set[str], my_digits: str) -> bool:
    """In a group: is this message meant for the number's assistant? A reply to one of OUR messages, an @mention of our number, or '@<our number>' in the text.
    (WhatsApp may mention people by privacy id: those mentions cannot be matched and simply count as 'not addressed', which is the safe side.)"""
    if quoted_id and quoted_id in own_wa_ids:
        return True
    if my_digits:
        if any(chatlog.digits_of(m) == my_digits for m in mentions):
            return True
        if f"@{my_digits}" in re.sub(r"[\s+\-()]", "", body or ""):
            return True
    return False


def decide(*, mode: str, groups_all: bool, kind: str, age_s: float, text: str, muted: bool, is_lead: bool, human_recent: bool, addressed: bool,
           cooldown_left: float, hour_count: int, day_count: int, day_cap: int, announce_blocked: bool, campaign_chat: bool = False) -> str:
    """'' = answer it. Otherwise the reason it is skipped; a reason starting with '~' is a normal, silent one (not written to the activity log)."""
    if mode not in MODES or mode == "off":
        return "~off"
    if (kind == "group" and mode not in ("groups", "all")) or (kind != "group" and mode not in ("personal", "all")):
        return "~scope"
    if campaign_chat:
        return "~campaign"          # a chat that gets a daily campaign post: the AI never speaks there (replies to a broadcast are for the owner)
    if not (text or "").strip():
        return "~no_text"
    if age_s > MAX_AGE_S:
        return "~old"
    if is_lead:
        return "~lead"
    if muted:
        return "~muted"
    if STOP_RE.match(text):
        return "They asked to stop: the AI will not answer this chat any more"
    if kind == "group" and not groups_all and not addressed:
        return "~not_addressed"
    if announce_blocked:
        return "Only admins can post in this group and this number is not an admin"
    if human_recent:
        return f"You wrote in this chat in the last {HUMAN_QUIET_MIN} minutes, so the AI stays out of it"
    if cooldown_left > 0:
        return "~cooldown"
    if hour_count >= PER_CHAT_PER_HOUR:
        return f"Limit: at most {PER_CHAT_PER_HOUR} AI replies an hour in one chat"
    if day_count >= day_cap:
        return f"Limit: {day_cap} AI replies a day for this number"
    return ""


# ---------------------------------------------------------------- the worker side
def schedule(inst_id: str, rec: dict[str, Any], mentions: list[str]) -> None:
    """Called by the webhook for every incoming message of a number with the AI switched on. Returns at once; the work runs in the background."""
    t = asyncio.create_task(_run(inst_id, rec, mentions))
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def _run(inst_id: str, rec: dict[str, Any], mentions: list[str]) -> None:
    lock = f"chatai:lock:{inst_id}:{rec.get('chat_id')}"
    got = False
    try:
        await asyncio.sleep(DEBOUNCE_S)
        waited = 0.0
        while True:
            got = bool(rds.set(lock, "1", nx=True, ex=150))
            if got or waited >= LOCK_WAIT_S:
                break
            await asyncio.sleep(2)          # an answer for this chat is being written right now: this message is answered after it (it used to be silently dropped)
            waited += 2
        if got:
            await handle(inst_id, rec, mentions)
        else:
            log.warning("chat AI: a message waited %.0f s for a busy chat and was not answered", waited)
    except Exception:  # noqa: BLE001  a bug here must never disturb the webhook or the number
        log.exception("chat AI failed")
    finally:
        if got:
            try:
                rds.delete(lock)
            except Exception:  # noqa: BLE001
                pass


def _log(db: Any, inst: Instance, chat: WaChat | None, rec: dict[str, Any], status: str, reason: str = "", reply: str = "") -> None:
    try:
        db.add(AiChatLog(tenant_id=inst.tenant_id, instance_id=inst.id, chat_id=rec["chat_id"], chat_name=(chat.name if chat else "")[:200], kind=rec.get("kind", "individual"),
                         incoming=(rec.get("body") or "")[:300], reply=reply[:1200], status=status, reason=reason[:200]))
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("could not write the AI log")


def _who(m: WaMessage, chat: WaChat) -> str:
    if m.direction == "out":
        return "me"
    if chat.kind == "group":
        return m.author_name or (("+" + m.author_phone) if m.author_phone else "") or "Member"
    return chat.name or "Them"


_DECLINED_REASONS = ("This needs you", "The message looks like an attempt", "Held back by the safety filter", "The answer would have said")
HELD = "[a message that was not answered: it is left for the owner personally]"


def mask_declined(body: str, declined: set[str]) -> str:
    """A message the AI declined (it needed the owner, looked like an order to the AI, or the answer was held back) is shown to the model as a neutral placeholder in later turns.
    Otherwise one strange message would sit in the conversation for the next 14 messages and make the model refuse every normal question after it (or carry its orders forward)."""
    return HELD if body and body[:300] in declined else body


def _declined(db: Any, inst_id: str, chat_id: str) -> set[str]:
    rows = db.query(AiChatLog.incoming).filter(AiChatLog.instance_id == inst_id, AiChatLog.chat_id == chat_id, AiChatLog.status.in_(("skipped", "sent")),
                                               AiChatLog.created_at >= datetime.now(timezone.utc) - timedelta(days=3),
                                               or_(*[AiChatLog.reason.like(r + "%") for r in _DECLINED_REASONS])).all()
    return {r[0] for r in rows if r[0]}


def _history(db: Any, inst: Instance, chat: WaChat, last_wa_id: str | None = None, owner: str = "") -> list[dict[str, str]]:
    """The recent conversation, oldest first, ENDING with the message being answered (message times are whole seconds, so a reply that arrives in the same second as our
    previous message could otherwise sort before it)."""
    rows = list(reversed(db.query(WaMessage).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat.chat_id).order_by(WaMessage.created_at.desc()).limit(14).all()))
    if last_wa_id:
        trigger = [m for m in rows if m.wa_id == last_wa_id]
        rows = [m for m in rows if m.wa_id != last_wa_id] + trigger
    declined = _declined(db, inst.id, chat.chat_id)
    out: list[dict[str, str]] = []
    for m in rows:                       # only COPIES are changed for the model: the stored messages are never touched
        body = chatlog.preview_text(m.body, m.media_kind)
        if m.direction == "in" and m.wa_id != last_wa_id:
            body = mask_declined(m.body, declined) if m.body in declined or (m.body or "")[:300] in declined else body
        elif m.direction == "out":
            body = _OLD_BANNER.sub("", body)
            if body and ai.botspeak(body, owner):       # an old reply from before the rules changed ("I'm sara's assistant") would be copied by the model
                body = "[an earlier reply]"
        out.append({"who": _who(m, chat)[:60], "body": body[:500]})
    return out


def _human_wrote(db: Any, inst_id: str, chat_id: str, since: datetime) -> bool:
    """Did the OWNER (not the AI) write in this chat since `since`? The AI's own messages come back from the gateway as `message.sent` too, so those are matched by text and ignored."""
    ai_texts = {r[0] for r in db.query(AiChatLog.reply).filter(AiChatLog.instance_id == inst_id, AiChatLog.chat_id == chat_id, AiChatLog.status == "sent", AiChatLog.created_at >= since - timedelta(hours=1)).all()}
    rows = db.query(WaMessage.body, WaMessage.source).filter(WaMessage.instance_id == inst_id, WaMessage.chat_id == chat_id, WaMessage.direction == "out", WaMessage.source != "ai",
                                                            WaMessage.created_at >= since).all()
    return any(body not in ai_texts for body, _src in rows)


async def _send_part(db: Any, sid: str, chat_id: str, part: Any, quoted_id: str) -> dict[str, Any]:
    """One WhatsApp message of a reply: the text, or one file of the library (variants rotate, bytes come from the cache). Raises WAError / StorageError."""
    from . import outreach as og

    if settings.outreach_fake_send:
        return {"messageId": f"fake-{random.randint(10**8, 10**9)}"}
    if part.kind == "text":
        return await wa.send_text(sid, chat_id, part.text, part.link_preview, quoted_id=quoted_id)
    _vid, backend, key, mime = assetlib.choose_variant(db, part.asset)
    data = await assetlib.read_file(backend, key)
    async with og._sem():
        return await wa.send_media(sid, chat_id, part.kind, data=data, mimetype=mime, filename=f"{(part.asset.label or 'document')[:60]}.pdf", caption=part.text, quoted_id=quoted_id)


async def handle(inst_id: str, rec: dict[str, Any], mentions: list[str]) -> None:
    chat_id, wa_id = rec["chat_id"], rec.get("wa_id")
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        inst = db.get(Instance, inst_id)
        if inst is None or inst.ai_mode == "off" or not inst.sync_chats or inst.status != "ready" or not inst.openwa_id:
            return
        when = chatlog.to_datetime(rec.get("ts"))
        # a NEWER message of this chat (message time is in whole seconds: two in the same second tie and are answered together) is answered by its own task
        if db.query(WaMessage.id).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat_id, WaMessage.direction == "in", WaMessage.created_at > when).first():
            return
        chat = db.query(WaChat).filter(WaChat.instance_id == inst.id, WaChat.chat_id == chat_id).first()
        tenant = db.get(Tenant, inst.tenant_id)
        if chat is None or tenant is None or access.trial_expired(tenant) or tenant.status != "active":
            return
        kind = chat.kind
        if inst.ai_since and when < inst.ai_since:
            return
        age = (now - when).total_seconds()
        is_lead = kind != "group" and db.query(Lead.id).filter(Lead.tenant_id == tenant.id, Lead.whatsapp == chatlog.digits_of(chat_id)).first() is not None
        human = _human_wrote(db, inst.id, chat_id, now - timedelta(minutes=HUMAN_QUIET_MIN))
        own_ids = {r[0] for r in db.query(WaMessage.wa_id).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat_id, WaMessage.direction == "out", WaMessage.wa_id.isnot(None))
                   .order_by(WaMessage.created_at.desc()).limit(200).all()}
        mine = db.query(AiChatLog).filter(AiChatLog.instance_id == inst.id, AiChatLog.status.in_(("sent", "dry")))
        last_one = mine.filter(AiChatLog.chat_id == chat_id).order_by(AiChatLog.created_at.desc()).first()
        cooldown_left = max(0.0, COOLDOWN_S - (now - last_one.created_at).total_seconds()) if last_one else 0.0
        if cooldown_left > 0:               # the previous answer of this chat went out a moment ago: wait for the rest of the gap (this message used to be silently dropped here)
            await asyncio.sleep(cooldown_left + 0.3)
            db.expire_all()
            if db.query(WaMessage.id).filter(WaMessage.instance_id == inst.id, WaMessage.chat_id == chat_id, WaMessage.direction == "in", WaMessage.created_at > when).first():
                return                      # a newer message arrived meanwhile: its own task answers both
            cooldown_left = 0.0
        hour_count = mine.filter(AiChatLog.chat_id == chat_id, AiChatLog.created_at >= now - timedelta(hours=1)).count()
        day_count = mine.filter(AiChatLog.created_at >= day_start()).count()
        reason = decide(mode=inst.ai_mode, groups_all=inst.ai_groups_all, kind=kind, age_s=age, text=rec.get("body", ""), muted=chat.ai_muted, is_lead=is_lead, human_recent=human,
                        addressed=is_addressed(rec.get("body", ""), mentions, rec.get("quoted_id", ""), own_ids, re.sub(r"\D", "", inst.phone or "")),
                        cooldown_left=cooldown_left, hour_count=hour_count, day_count=day_count, day_cap=settings.chat_ai_daily_max,
                        announce_blocked=bool(chat.announce and chat.is_admin is False), campaign_chat=gcampaign.chat_in_campaign(db, inst.id, chat_id))
        if reason:
            if not reason.startswith("~"):
                _log(db, inst, chat, rec, "skipped", reason)
                if STOP_RE.match(rec.get("body", "")):
                    chat.ai_muted = True
                    db.commit()
            return

        # ---- write the answer
        from . import outreach as og
        from .groupsend import _dry_run

        p = og.profile_of(db, tenant.id)
        owner = (p.sender_name or tenant.name or "the owner")[:60]
        pool, tpls = assetlib.reply_pool(db, tenant.id, assetlib.normalize_media(p.media))  # the owner's templates and files (empty while 'AI replies may attach files' is off)
        try:
            out = await ai.write_chat_reply(p, tenant.name, owner=owner, instructions=inst.ai_instructions, group=kind == "group", history=_history(db, inst, chat, wa_id, owner), assets=pool, templates=tpls)
        except ai.AILimitError as e:
            _log(db, inst, chat, rec, "skipped", f"AI allowance: {str(e)[:150]}")
            return
        except ai.AIError as e:
            _log(db, inst, chat, rec, "failed", f"AI error: {str(e)[:150]}")
            return
        reply = (out.get("reply") or "").strip()
        label = chat.name or ("+" + chatlog.digits_of(chat_id) if kind != "group" else "a group")
        holding = ""
        if out["needs_human"]:
            guard = str(out.get("guard") or "")
            og.notify(db, tenant.id, "needs_human", f"AI needs you in {label}", (f"{guard}. " if guard else "") + (rec.get("body") or "")[:200], link="chats")
            if kind == "group":          # in a group it stays silent (the owner is told)
                _log(db, inst, chat, rec, "skipped", guard[:200] or "This needs you: the AI did not answer")
                return
            # one-to-one: a person wrote to this number, so something always goes back (the owner asked for it): the AI's own short reply, else a safe standard one
            holding = "This needs you: a short reply was sent and you were told" + (f" ({guard[:90]})" if guard else "")
            if not reply:
                reply = ai.fallback_reply(rec.get("body") or "", p.company_name or tenant.name, "refuse" if guard == ai.GUARD_INJECTION else "hold")
            out["attach"], out["template"] = [], None
        tpl, files = (assetlib.resolve_reply_extras(db, tenant.id, pool, tpls, out.get("template"), out.get("attach") or []) if (pool or tpls) and not holding else (None, []))
        if tpl:
            reply = media.compose_text(reply, tpl["body"]) or tpl["name"]  # the template's text goes out exactly as the owner wrote it
        if out["skip"] or not reply:
            if kind != "group" or inst.ai_groups_all is False:
                _log(db, inst, chat, rec, "skipped", "The AI decided no reply was needed")
            return
        text = media.append_links(reply, [a.link_url for a in files if a.kind == "link"])
        extra = (holding + (" · " if holding and (tpl or files) else "")) + (f"Template “{tpl['name']}”" if tpl else "") + (" · " if tpl and files else "") + (f"{len(files)} file(s): " + ", ".join(a.label[:30] for a in files) if files else "")
        written_at = datetime.now(timezone.utc)
        if _dry_run(db, tenant.id):
            _log(db, inst, chat, rec, "dry", ("Dry-run is ON (Outreach settings): written, not sent. " + extra)[:200], text)
            return

        # ---- send it like a person would: a short pause, and not if the owner just stepped in
        sid, tid, inst_pk = inst.openwa_id, tenant.id, inst.id
        await asyncio.sleep(random.uniform(*PAUSE_S))
        db.expire_all()
        if _human_wrote(db, inst_pk, chat_id, datetime.now(timezone.utc) - timedelta(minutes=HUMAN_QUIET_MIN)):
            _log(db, inst, chat, rec, "skipped", "You wrote in this chat while the AI was preparing its answer", text)
            return
        quoted = (wa_id or "") if kind == "group" else ""
        parts, _skipped = og.plan_parts(text, files, "reply", "")  # text first; the first file carries the text as its caption when it is short enough; more files follow as their own messages
        done = 0
        problem = ""
        for i, part in enumerate(parts):
            try:
                ev = reserve_message(db, tid, inst_pk, None)  # every WhatsApp message counts against the plan, not just the first
            except HTTPException as e:
                problem = f"Plan limit: {str(e.detail)[:150]}"
                break
            if i and not settings.outreach_fake_send:
                await asyncio.sleep(random.uniform(*media.PART_GAP_SECONDS))  # human-like pause between the parts
            try:
                res = await _send_part(db, sid, chat_id, part, quoted if i == 0 else "")
            except (wa.WAError, storage.StorageError) as e:
                if not (isinstance(e, wa.WAError) and e.status == 503):  # 503 = no answer, it may have gone out: keep it counted and never retry
                    refund(db, ev)
                problem = f"{'WhatsApp' if isinstance(e, wa.WAError) else 'Storage'}: {str(e)[:150]}"
                break
            done += 1
            wid = chatlog.norm_wa_id(str(res.get("messageId") or res.get("id") or "")) or None
            chatlog.store(db, inst, {"chat_id": chat_id, "kind": kind, "direction": "out", "body": part.text, "media_kind": part.kind if part.kind != "text" else None, "wa_id": wid, "ts": None,
                                     "author": "", "author_name": "", "author_phone": "", "chat_name": "", "media_mime": "", "media_name": (part.asset.label[:60] if part.asset else ""), "media_size": None,
                                     "quoted_id": quoted if i == 0 else "", "quoted_body": ""}, source="ai")
        if not done:
            _log(db, inst, chat, rec, "skipped" if problem.startswith("Plan") else "failed", problem, text)
        else:
            took = (datetime.now(timezone.utc) - when).total_seconds()      # from the moment the person wrote to the moment the answer went out
            if took > SLOW_REPLY_S:
                log.warning("chat AI answered in %.0f s (limit %s): wrote %.0f s after the message, then paused %s", took, SLOW_REPLY_S, (written_at - when).total_seconds(), PAUSE_S)
            _log(db, inst, chat, rec, "sent", (extra + (" · " if extra else "") + f"answered in {took:.0f} s" + (f" · stopped after part {done}: {problem}" if problem else ""))[:200], text)
