"""WhatsApp Status "AI Creativity": GlobalGPT makes the pictures (and, if the workspace allows it, short videos) of a post or a whole campaign.

What the owner asked for: switch it on, say what they want (pictures, or pictures and videos), and the AI decides by itself how many of each the plan allows, makes the best it can, and
asks nothing. So the decisions live here, in plain code, and they are cheap to explain:

  * a post is only ever made with a GlobalGPT picture while the WORKSPACE has room: the daily and the monthly picture limits of its Status settings, and its monthly GlobalGPT credits
    (the smaller of what the workspace set and what its ConnectFlow plan allows). When something runs out the post becomes a free designed card, never an error.
  * a campaign gets its mix up front (``plan_visuals``): videos first (few, they cost about 7 pictures each), then as many pictures as the credits and the limits allow, spread over the whole
    campaign (not all at the start); the rest are free cards. The plan is written on the campaign so the operator can see it.
  * nothing is spent twice: GlobalGPT tasks carry an Idempotency-Key, and the credits of every finished task are added to ``status_usage_daily.credits``.

The pictures are plain backgrounds (a calm, text-free scene); the headline is drawn on top by our own renderer, so words are always sharp and in the right language.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import glbgpt, status_engine as eng
from .config import settings
from .models import StatusPost, StatusUsageDaily, Tenant
from .storage import StorageError, get_storage

log = logging.getLogger("connectflow.status.creativity")

STYLE = ("Vertical 9:16 composition for a WhatsApp Status. Calm, uncluttered, soft natural light, with open space in the middle and lower third where text will be placed. "
         "No text, no letters, no numbers, no logos, no watermark. Photographic, high quality.")
VIDEO_STYLE = ("Vertical 9:16 short clip for a WhatsApp Status: one smooth, slow camera move, calm and professional, no text, no logos, no watermark, no sudden cuts.")
MAX_VIDEOS = 4                          # per campaign: videos are slow and cost about 7 pictures each


def available() -> bool:
    return glbgpt.configured()


def _month_start(db: Session, tenant_id: str) -> Any:
    return eng.local_date(datetime.now(timezone.utc), eng.tz_of(db, tenant_id)).replace(day=1)


def month_used(db: Session, tenant_id: str) -> dict[str, int]:
    r = db.query(func.coalesce(func.sum(StatusUsageDaily.images), 0), func.coalesce(func.sum(StatusUsageDaily.credits), 0)).filter(
        StatusUsageDaily.tenant_id == tenant_id, StatusUsageDaily.day >= _month_start(db, tenant_id)).one()
    t = db.get(StatusUsageDaily, (tenant_id, eng.local_date(datetime.now(timezone.utc), eng.tz_of(db, tenant_id))))
    return {"images": int(r[0]), "credits": int(r[1]), "today_images": int(t.images) if t else 0}


def budget(db: Session, tenant: Tenant, p: Any) -> dict[str, Any]:
    """What this workspace may still make this month."""
    lim = eng.plan_limits(tenant.plan_id)
    ceiling = int(lim["creditsPerMonth"])
    cap = min(max(0, int(p.creativity_credits)), ceiling)
    used = month_used(db, tenant.id)
    return {"available": available(), "creditsBudget": cap, "creditsPlan": ceiling, "creditsUsed": used["credits"], "creditsLeft": max(0, cap - used["credits"]),
            "imagesLeftMonth": max(0, int(p.image_monthly_cap) - used["images"]), "imagesLeftToday": max(0, int(p.image_daily_cap) - used["today_images"]),
            "videosAllowed": bool(lim["videos"] and p.creativity_video), "imageCredits": settings.glbgpt_image_credits, "videoCredits": settings.glbgpt_video_credits}


def image_prompt(f: dict[str, Any]) -> str:
    """What GlobalGPT is asked to draw: the AI's own one-sentence scene when there is one, else the words of the post."""
    scene = re.sub(r"\s+", " ", str(f.get("image_prompt") or "")).strip()
    if not scene:
        idea = " - ".join(x for x in (str(f.get("headline") or "").strip(), str(f.get("sub") or "").strip()) if x)
        scene = f"A background picture that suits this marketing message: {idea[:200]}" if idea else "A calm, modern business background scene"
    return f"{scene[:600]}. {STYLE}"


def _friendly(e: glbgpt.GlbError) -> str:
    return {"key": "AI Creativity is not available right now (the GlobalGPT key was refused: the operator has been told).",
            "credits": "AI Creativity is out of GlobalGPT credits right now.", "busy": "GlobalGPT is busy right now.", "policy": "GlobalGPT refused this picture (its safety rules).",
            "slow": "GlobalGPT took too long.", "input": "GlobalGPT did not accept the request."}.get(e.kind, "GlobalGPT could not make it.")


async def background(db: Session, tenant: Tenant, p: Any, f: dict[str, Any], *, daily: bool = True) -> tuple[str, str]:
    """A GlobalGPT picture for one post. -> (storage key, "") or ("", why a designed card was made instead). Never raises."""
    if not available():
        return "", "AI Creativity is not set up on this server yet. A designed card was used."
    b = budget(db, tenant, p)
    if daily and b["imagesLeftToday"] <= 0:
        return "", "The daily limit of AI pictures is reached (Status settings). A designed card was used."
    if b["imagesLeftMonth"] <= 0:
        return "", "The monthly limit of AI pictures is reached (Status settings). A designed card was used."
    if b["creditsLeft"] < b["imageCredits"]:
        return "", "This month's AI Creativity credits are used up. A designed card was used."
    prompt = image_prompt(f)
    try:
        try:
            data, credits = await glbgpt.make_image(prompt)
        except glbgpt.GlbError as e:
            if e.kind != "policy":
                raise
            data, credits = await glbgpt.make_image(f"A calm, abstract, brand-friendly background in soft colours. {STYLE}")   # its safety rules disliked the scene: a neutral one is always acceptable
    except glbgpt.GlbError as e:
        log.warning("AI picture was not made for a workspace: %s", e)
        if e.kind in ("key", "credits"):
            eng._notify(db, tenant.id, "failed", "AI Creativity could not make a picture", str(e)[:200])
        return "", f"{_friendly(e)} A designed card was used."
    eng.bump_usage(db, tenant.id, eng.tz_of(db, tenant.id), images=1, credits=credits)       # the credits are spent whatever happens to the file next
    try:
        key = await get_storage().put(tenant.id, data, "jpg", "image")
    except StorageError as e:
        log.warning("an AI picture could not be stored for a workspace: %s", e)
        return "", f"The AI picture could not be saved ({str(e)[:80]}). A designed card was used."
    return key, ""


# ---------------------------------------------------------------- a whole campaign
def _spread(n: int, k: int) -> list[int]:
    from .status_campaigns import spread
    return spread(n, k)


def plan_visuals(db: Session, tenant: Tenant, p: Any, n_posts: int, style: str) -> dict[str, Any]:
    """Which of ``n_posts`` (numbered 1..n) get a GlobalGPT video, a GlobalGPT picture, or stay a free card, by what the plan and the credits allow.
    style: "ai" = pictures, "aivid" = pictures and videos. -> {"video": [n..], "image": [n..], "why": text}"""
    out: dict[str, Any] = {"video": [], "image": [], "why": ""}
    if style not in ("ai", "aivid") or n_posts < 1:
        return out
    if not available():
        out["why"] = "AI Creativity is not set up on this server yet: free designed cards are used."
        return out
    b = budget(db, tenant, p)
    left, vid_c, img_c = b["creditsLeft"], b["videoCredits"], b["imageCredits"]
    videos = 0
    if style == "aivid" and b["videosAllowed"]:
        videos = min(MAX_VIDEOS, max(1, n_posts // 6), left // (vid_c + img_c) if left else 0)    # a few videos, at most one post in six, and always some credits left for pictures
    left -= videos * vid_c
    images = max(0, min(n_posts - videos, b["imagesLeftMonth"], left // img_c if img_c else 0))
    order = _spread(n_posts, videos + images) if videos + images else []          # the posts that get something, spread over the whole campaign (0-based positions)
    vid_pos = set(_spread(len(order), videos)) if videos else set()
    chosen = [n + 1 for n in order]
    out["video"] = [chosen[i] for i in sorted(vid_pos)]
    out["image"] = [x for i, x in enumerate(chosen) if i not in vid_pos]
    parts = []
    if out["video"]:
        parts.append(f"{len(out['video'])} short video(s)")
    if out["image"]:
        parts.append(f"{len(out['image'])} AI picture(s)")
    free = n_posts - len(out["video"]) - len(out["image"])
    why = ", ".join(parts) or "no AI visuals"
    why += f" and {free} free designed card(s)" if free else ""
    why += f" (about {len(out['video']) * vid_c + len(out['image']) * img_c} of your {b['creditsLeft']} credits left this month)."
    if style == "aivid" and not b["videosAllowed"]:
        why += " Videos are not included in this plan or are switched off."
    out["why"] = why
    return out


# GlobalGPT's own estimates for kling-v3 at 720p (POST /tasks/estimate, read 2026-12-04): seconds -> credits. A clip costs about 140 credits a second, not less for longer ones:
# a 15 s clip was charged 2100. Other models / resolutions are scaled by the configured 5 s price (GLBGPT_VIDEO_CREDITS) over 700.
VIDEO_RATE = ((3, 500), (4, 600), (5, 700), (6, 900), (8, 1200), (10, 1400), (12, 1700), (15, 2100))


def video_credits_for(seconds: int) -> int:
    """What a clip of this length is expected to cost: the rate card above (straight lines between its points), scaled to the configured 5 s price."""
    s = max(VIDEO_RATE[0][0], min(VIDEO_RATE[-1][0], int(seconds)))
    base: float = VIDEO_RATE[-1][1]
    for (a, ca), (b, cb) in zip(VIDEO_RATE, VIDEO_RATE[1:]):
        if a <= s <= b:
            base = ca + (cb - ca) * (s - a) / (b - a)
            break
    return max(1, round(base * settings.glbgpt_video_credits / 700))


def video_cost_table() -> dict[int, int]:
    """Credits for every whole second the studio offers (the page shows the price of the length the slider is on)."""
    return {s: video_credits_for(s) for s in range(VIDEO_RATE[0][0], VIDEO_RATE[-1][0] + 1)}


async def video_post(db: Session, tenant: Tenant, p: Any, f: dict[str, Any], *, prompt: str = "", seconds: int = 5, campaign_id: str | None = None, plan_theme: str = "",
                     plan_day: int = 0) -> StatusPost:
    """A post whose picture is a short GlobalGPT video (kept in ``image_key``). The words go into the caption (a video has nothing drawn on it).
    Raises ``eng.StatusError`` with a sentence the owner can read when the video cannot be made (the caller decides what to do instead)."""
    if not available():
        raise eng.StatusError(503, "AI Creativity is not set up on this server yet.")
    b = budget(db, tenant, p)
    need = video_credits_for(seconds)
    if not b["videosAllowed"]:
        raise eng.StatusError(402, "Videos are not included in this plan or are switched off (Brand kit).")
    if b["creditsLeft"] < need:
        raise eng.StatusError(402, f"A {seconds}-second video needs about {need} credits and this month only {b['creditsLeft']} are left (Brand kit > AI Creativity).")
    scene = re.sub(r"\s+", " ", prompt or str(f.get("image_prompt") or f.get("headline") or "a calm business scene")).strip()[:900]
    try:
        data, credits = await glbgpt.make_video(f"{scene}. {VIDEO_STYLE}", seconds=seconds)
    except glbgpt.GlbError as e:
        log.warning("AI video was not made for a workspace: %s", e)
        if e.kind in ("key", "credits"):
            eng._notify(db, tenant.id, "failed", "AI Creativity could not make a video", str(e)[:200])
        raise eng.StatusError(502, f"{_friendly(e)} No credits were used.") from e
    eng.bump_usage(db, tenant.id, eng.tz_of(db, tenant.id), images=1, credits=credits)
    return await save_video_post(db, tenant, f, data, campaign_id=campaign_id, plan_theme=plan_theme, plan_day=plan_day)


async def save_video_post(db: Session, tenant: Tenant, f: dict[str, Any], data: bytes, *, campaign_id: str | None = None, plan_theme: str = "", plan_day: int = 0) -> StatusPost:
    """Keeps the finished mp4 and makes the draft post that carries it (the words go into the caption)."""
    try:
        key = await get_storage().put(tenant.id, data, "mp4", "video")
    except StorageError as e:
        log.warning("an AI video could not be stored for a workspace: %s", e)
        raise eng.StatusError(502, f"The video was made but could not be saved ({str(e)[:80]}). Its credits were used.") from e
    words = "\n\n".join(x for x in (str(f.get("headline") or ""), str(f.get("sub") or ""), str(f.get("caption") or "")) if x)[:900]
    clean = eng.clean_fields({**f, "kind": "image", "caption": words})
    clean["kind"] = "video"
    s = StatusPost(tenant_id=tenant.id, state="draft", campaign_id=campaign_id, plan_theme=plan_theme[:12], plan_day=plan_day, bg_key="", bg_is_upload=False, image_key=key, error="", **clean)
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


async def create_video_post(db: Session, tenant: Tenant, p: Any, f: dict[str, Any], *, campaign_id: str | None = None, plan_theme: str = "", plan_day: int = 0) -> StatusPost | None:
    """``video_post`` for the automatic paths (a campaign, "write it all" without a plan): None when the video could not be made, the caller then makes a picture or a card instead."""
    if not available():
        return None
    try:
        return await video_post(db, tenant, p, f, campaign_id=campaign_id, plan_theme=plan_theme, plan_day=plan_day)
    except eng.StatusError:
        return None
