"""Status studio: ONE post made with AI pictures or an AI video, planned first and made only after the owner approved the plan.

The owner presses "Write it all with AI". Instead of spending credits at once, the studio
  1. READS the workspace's data (the knowledge base = the RAG context, the current offers, the recent posts) and proposes a NEW idea together with the visuals
     (2-3 different picture directions, or a short story with a length)                                        -> ``plan``
  2. shows that plan; the owner edits a prompt / the story / the length by hand, or tells the AI what to change   -> ``plan`` again (with ``feedback``)
  3. the owner says how many pictures (or which length of video) and presses make: only now GlobalGPT is called    -> ``make_pictures`` / ``make_video``
  4. the pictures come back as candidates (kept 2 hours, only in Redis); the owner picks the ones to keep         -> ``use_pictures`` creates the draft post(s)

Money rules are the same as everywhere in AI Creativity (status_creativity.budget): the credits of the month, the daily and monthly picture limits and the plan's video switch.
A plan itself costs one text-AI call and no credits. Nothing here posts anything: the result is always a draft the owner reviews in the composer."""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from . import access, ai, glbgpt, status_creativity as cre, status_engine as eng, status_render as render
from .deps import rds
from .models import OutreachProfile, StatusPost, Tenant
from .storage import get_storage

log = logging.getLogger("connectflow.status.studio")

CAND_TTL = 2 * 3600
THUMB = (360, 640)


# ---------------------------------------------------------------- what the owner may still make
def limits(db: Session, tenant: Tenant, p: Any, kind: str) -> dict[str, Any]:
    """The numbers the page shows next to the plan: how many pictures (or which video lengths) the credits and the limits allow right now, and why not when nothing is allowed."""
    b = cre.budget(db, tenant, p)
    out: dict[str, Any] = {"creditsLeft": b["creditsLeft"], "problem": ""}
    if kind == "video":
        out.update({"videoCredits": b["videoCredits"], "videoCosts": cre.video_cost_table(), "minSeconds": ai.PLAN_MIN_SECONDS, "maxSeconds": ai.PLAN_MAX_SECONDS, "videosAllowed": b["videosAllowed"]})
        if not b["available"]:
            out["problem"] = "AI Creativity is not set up on this server yet."
        elif not b["videosAllowed"]:
            out["problem"] = "Videos are not included in your plan or are switched off (Status > Brand kit > AI Creativity)."
        elif b["creditsLeft"] < cre.video_credits_for(ai.PLAN_MIN_SECONDS):
            out["problem"] = f"Only {b['creditsLeft']} credits are left this month: not enough for a video (about {cre.video_credits_for(ai.PLAN_MIN_SECONDS)} for the shortest)."
        return out
    afford = b["creditsLeft"] // max(1, b["imageCredits"])
    top = max(0, min(ai.PLAN_MAX_IMAGES, b["imagesLeftToday"], b["imagesLeftMonth"], afford)) if b["available"] else 0
    out.update({"maxImages": top, "imageCredits": b["imageCredits"], "imagesLeftToday": b["imagesLeftToday"], "imagesLeftMonth": b["imagesLeftMonth"]})
    if not b["available"]:
        out["problem"] = "AI Creativity is not set up on this server yet."
    elif top == 0:
        out["problem"] = ("The daily limit of AI pictures is reached (Status > Brand kit)." if b["imagesLeftToday"] <= 0 else
                          "The monthly limit of AI pictures is reached (Status > Brand kit)." if b["imagesLeftMonth"] <= 0 else
                          f"This month's AI Creativity credits are used up ({b['creditsLeft']} left, a picture needs about {b['imageCredits']}).")
    return out


def _check_kind(kind: str) -> str:
    if kind not in ("picture", "video"):
        raise eng.StatusError(422, "kind must be picture or video")
    return kind


def _context(db: Session, tenant: Tenant) -> tuple[OutreachProfile, Any, str]:
    op = db.get(OutreachProfile, tenant.id) or OutreachProfile(tenant_id=tenant.id)
    return op, eng.get_profile(db, tenant.id), op.company_name or tenant.name


# ---------------------------------------------------------------- 1 + 2: the plan (and a changed plan)
async def plan(db: Session, tenant: Tenant, *, kind: str, prompt: str = "", current: dict[str, Any] | None = None, feedback: str = "") -> dict[str, Any]:
    """A plan for one post, or (with ``current`` + ``feedback``) the same plan changed as the owner asked. No credits are spent."""
    if access.trial_expired(tenant):
        raise eng.StatusError(402, access.TRIAL_ENDED_MSG)
    kind = _check_kind(kind)
    op, p, company = _context(db, tenant)
    lim = limits(db, tenant, p, kind)
    if lim["problem"]:
        raise eng.StatusError(402, lim["problem"])
    cur = ai.normalize_plan(current, kind) if current else None
    try:
        out = await ai.status_plan(op, company, offers=p.offers, prompt=prompt.strip()[:800], recent=eng.recent_headlines(db, tenant.id), language=p.language, kind=kind, current=cur,
                                   feedback=feedback.strip()[:600])
    except ai.AILimitError:
        raise
    except ai.AIError as e:
        raise eng.StatusError(502, str(e)) from e
    eng.bump_usage(db, tenant.id, eng.tz_of(db, tenant.id), copies=1)
    return {**out, "limits": lim}


# ---------------------------------------------------------------- 3: pictures
def _thumb(raw: bytes) -> str:
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as im:
        im = im.convert("RGB")
        im.thumbnail(THUMB)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=78)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def _one_picture(prompt: str, salt: str) -> tuple[bytes, int]:
    try:
        return await glbgpt.make_image(f"{prompt[:600]}. {cre.STYLE}", salt=salt)
    except glbgpt.GlbError as e:
        if e.kind != "policy":
            raise
        return await glbgpt.make_image(f"A calm, abstract, brand-friendly background in soft colours. {cre.STYLE}", salt=salt)     # its safety rules disliked the scene


def _card_thumb(tenant: Tenant, p: Any, idea: dict[str, Any], raw: bytes, branded: bool, template: str) -> str:
    """What the finished post will look like (the picture with the words, the brand colours and the logo drawn on it) as a small data URL, so the owner judges the REAL result and not a bare
    background. The same card renderer and the same template as the draft that is made later. Falls back to the bare picture when the renderer is not there."""
    if not render.renderer_available():
        return _thumb(raw)
    try:
        f = eng.settle(eng.clean_fields({**idea, "mode": "ai", "kind": "image", "template": template, "image_prompt": "", "plain": not branded, "btn_link": p.button_link}), True)
        png = render.render_card(eng.card_options(f, p, tenant, "data:image/jpeg;base64," + base64.b64encode(raw).decode(), eng._pixel_size(raw)))
        return _thumb(png)
    except Exception:  # noqa: BLE001 - a preview must never lose the picture that was paid for
        log.warning("the card preview of a studio picture could not be drawn", exc_info=True)
        return _thumb(raw)


async def make_pictures(db: Session, tenant: Tenant, plan_raw: dict[str, Any], count: int, *, round_: int = 0, branded: bool = True, template: str = "") -> dict[str, Any]:
    """The owner approved: make ``count`` pictures from the first ``count`` prompts of the plan (together, so it takes about as long as one). -> candidates to choose from.
    ``round_`` changes with every "make them again" so GlobalGPT's idempotency (a retry of the SAME request is never charged twice) does not hand back the old pictures."""
    if access.trial_expired(tenant):
        raise eng.StatusError(402, access.TRIAL_ENDED_MSG)
    pl = ai.normalize_plan(plan_raw, "picture")
    if not pl["images"]:
        raise eng.StatusError(422, "The plan has no picture prompt")
    count = max(1, min(count, len(pl["images"]), ai.PLAN_MAX_IMAGES))
    _op, p, _company = _context(db, tenant)
    lim = limits(db, tenant, p, "picture")
    if lim["problem"]:
        raise eng.StatusError(402, lim["problem"])
    if count > lim["maxImages"]:
        raise eng.StatusError(402, f"You can make {lim['maxImages']} picture(s) now (credits and limits), not {count}. Choose fewer.")
    salt = f"studio{round_}"
    picks = pl["images"][:count]
    results = await asyncio.gather(*[_one_picture(x["prompt"], salt) for x in picks], return_exceptions=True)
    made: list[dict[str, Any]] = []
    first_error: glbgpt.GlbError | None = None
    tz = eng.tz_of(db, tenant.id)
    for x, r in zip(picks, results):
        if isinstance(r, glbgpt.GlbError):
            first_error = first_error or r
            log.warning("a studio picture was not made for a workspace: %s", r)
            continue
        if isinstance(r, BaseException):
            log.error("a studio picture failed unexpectedly", exc_info=r)
            continue
        data, credits = r
        eng.bump_usage(db, tenant.id, tz, images=1, credits=credits)           # the credits are spent whatever happens next
        cid = secrets.token_urlsafe(12)
        rds.set(f"status:cand:{tenant.id}:{cid}", base64.b64encode(data).decode(), ex=CAND_TTL)
        rds.set(f"status:cand:{tenant.id}:{cid}:p", x["prompt"][:600], ex=CAND_TTL)
        made.append({"id": cid, "title": x["title"], "prompt": x["prompt"], "thumb": await asyncio.to_thread(_card_thumb, tenant, p, pl["idea"], data, branded, template or eng.pick_template(pl["idea"], p)), "credits": credits})
    if first_error is not None and first_error.kind in ("key", "credits"):
        eng._notify(db, tenant.id, "failed", "AI Creativity could not make a picture", str(first_error)[:200])
    if not made:
        raise eng.StatusError(502, f"{cre._friendly(first_error) if first_error else 'The pictures could not be made.'} No credits were used.")
    note = f"{len(picks) - len(made)} of {len(picks)} pictures could not be made ({cre._friendly(first_error) if first_error else 'error'})" if len(made) < len(picks) else ""
    return {"candidates": made, "note": note, "ttlMinutes": CAND_TTL // 60, "limits": limits(db, tenant, p, "picture")}


def _post_fields(p: Any, idea: dict[str, Any], brief: str, image_prompt: str, template: str = "") -> dict[str, Any]:
    text = brief.strip()[:800]
    return {**idea, "mode": "prompt" if text else "ai", "prompt": text, "kind": "image", "template": template or eng.pick_template(idea, p), "image_prompt": image_prompt[:300],
            "cta": idea.get("cta") or (p.button_text if p.button_link else ""), "btn_link": p.button_link}


def _when(when: datetime | None) -> datetime | None:
    now = datetime.now(timezone.utc)
    if when and when > now + timedelta(days=45):
        raise eng.StatusError(422, "You can plan at most 45 days ahead")
    return when if (when and when >= now) else None


async def use_pictures(db: Session, tenant: Tenant, plan_raw: dict[str, Any], candidate_ids: list[str], *, brief: str = "", when: datetime | None = None, branded: bool = True,
                       template: str = "") -> list[StatusPost]:
    """The owner chose these pictures: each becomes a DRAFT post with the planned words (nothing is posted). The ones not chosen simply expire."""
    pl = ai.normalize_plan(plan_raw, "picture")
    if not pl["idea"]["headline"]:
        raise eng.StatusError(422, "The plan has no idea")
    when = _when(when)
    _op, p, _c = _context(db, tenant)
    ids = list(dict.fromkeys(candidate_ids))[: ai.PLAN_MAX_IMAGES]
    blobs: list[tuple[str, bytes]] = []
    for cid in ids:
        raw = rds.get(f"status:cand:{tenant.id}:{cid}")
        if not raw:
            raise eng.StatusError(410, "A picture was kept for only 2 hours and is gone. Make the pictures again.")
        blobs.append((cid, base64.b64decode(raw)))
    posts: list[StatusPost] = []
    for cid, data in blobs:
        key = await get_storage().put(tenant.id, data, "jpg", "image")
        credit = rds.get(f"status:cand:{tenant.id}:{cid}:credit") or ""          # a CC BY picture from the web: its author is named under the post (the owner can edit it)
        idea = {**pl["idea"], "caption": f"{pl['idea']['caption']}\n\n{credit}".strip()[:900]} if credit else pl["idea"]
        f = {**_post_fields(p, idea, brief, rds.get(f"status:cand:{tenant.id}:{cid}:p") or "", template), "plain": not branded}
        s = await eng.create_post(db, tenant, f, style="ai", bg_key=key)
        if when:
            s.scheduled_at = when
            db.commit()
            db.refresh(s)
        posts.append(s)
        rds.delete(f"status:cand:{tenant.id}:{cid}", f"status:cand:{tenant.id}:{cid}:p", f"status:cand:{tenant.id}:{cid}:credit", f"status:cand:{tenant.id}:{cid}:thumb")
    return posts


# ---------------------------------------------------------------- 3: the video
async def make_video(db: Session, tenant: Tenant, plan_raw: dict[str, Any], seconds: int, *, brief: str = "", when: datetime | None = None) -> StatusPost:
    """The owner approved the story and the length: make the clip. A draft post with the words as its caption; raises a readable StatusError when it cannot be made."""
    if access.trial_expired(tenant):
        raise eng.StatusError(402, access.TRIAL_ENDED_MSG)
    pl = ai.normalize_plan(plan_raw, "video")
    v = pl["video"] or {}
    if not v.get("prompt") or not pl["idea"]["headline"]:
        raise eng.StatusError(422, "The plan has no video prompt")
    when = _when(when)
    _op, p, _c = _context(db, tenant)
    lim = limits(db, tenant, p, "video")
    if lim["problem"]:
        raise eng.StatusError(402, lim["problem"])
    seconds = max(ai.PLAN_MIN_SECONDS, min(ai.PLAN_MAX_SECONDS, int(seconds)))
    s = await cre.video_post(db, tenant, p, _post_fields(p, pl["idea"], brief, v["prompt"]), prompt=v["prompt"], seconds=seconds)
    if when:
        s.scheduled_at = when
        db.commit()
        db.refresh(s)
    return s
