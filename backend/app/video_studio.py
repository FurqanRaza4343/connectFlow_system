"""Story video: 2-4 scenes with ONE story, each scene a short AI clip, joined into one branded vertical video (logo + closing card), as a DRAFT Status post.

Why scenes and not one long clip: an AI video model keeps a subject and one calm camera move together for about 3-8 seconds; asked for 15 seconds in one shot it wanders (an actual
test: a "worker, then a workshop, then the worker again" clip drifted into an empty room). So the agent writes a storyboard, every scene is its own clip (made together, so it takes
about as long as one), the SAME `style_anchor` (who, where, light, colours) is put in front of every scene prompt so the clips look like one film, and our own code adds what the model
cannot: the workspace's logo and a closing card with the call to action, drawn by the card renderer so the words are sharp and in the right language.

Voice-over: when the owner chose a voice, every scene (and the closing card) carries a short spoken line written by the agent; each line is made by a text-to-speech model (glbgpt.make_voice),
fitted to its scene by video_compose and mixed as the sound track. Branding: the logo (owner's choice), or the company NAME as a badge on every scene and on the closing card, or nothing.

Credits: every clip costs by its length (status_creativity.video_credits_for) and every spoken line by its characters, the total is shown to the owner BEFORE anything is made (the agent's approval
card). Clips and voice lines are kept for an hour in Redis, so when one part fails the retry costs only the missing part."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from . import access, ai, glbgpt, status_creativity as cre, status_engine as eng, status_render as render, status_studio as studio, video_compose
from .deps import rds
from .models import StatusPost, Tenant

log = logging.getLogger("connectflow.status.video")

MAX_SCENES = 4
MIN_SCENE_S, MAX_SCENE_S = 3, 8
MAX_TOTAL_S = 24                    # the scenes; the closing card adds 2.5 s and a Status video may be 30 s
CLIP_TTL = 3600
VOICE_KEYS = ("none", "en_m", "en_f", "ur_m")
WORDS_PER_SEC = {"en": 2.2, "ur": 1.8}      # what a calm narrator says per second (measured: 10 English words took 3.7 s)
OUTRO_SAY_WORDS = {"en": 6, "ur": 4}        # the closing card lasts only 2.5 s
BRANDS = ("logo", "name", "none")


def lang_of(voice: str) -> str:
    return "ur" if voice.startswith("ur") else "en"


def voice_of(answer: str | None) -> str:
    """What the owner answered to the voice question -> none | en_m | en_f | ur_m (no answer / 'no voice' / 'silent' = none)."""
    a = (answer or "").lower().strip()
    if not a or a.startswith("no") or any(w in a for w in ("silent", "without", "none")):
        return "none"
    if "urdu" in a or "اردو" in a:
        return "ur_m"
    if any(w in a for w in ("woman", "female", "lady", "girl")):
        return "en_f"
    return "en_m"


def brand_of(answer: str | None, has_logo: bool) -> str:
    """What the owner answered to the logo / branding question -> logo | name | none. 'No logo' still brands the video with the company NAME; only 'No branding' leaves it plain."""
    a = (answer or "").lower().strip()
    if "no brand" in a or a.startswith("none"):
        return "none"
    if has_logo and (a.startswith("yes") or a.startswith("logo uploaded")):
        return "logo"
    return "name"


def clean_plan(raw: Any) -> dict[str, Any]:
    """What the browser sends back (possibly edited by the owner) -> a plan with every limit applied. Raises StatusError(422) with a sentence the owner can read."""
    r: dict[str, Any] = raw if isinstance(raw, dict) else {}
    idea = ai.normalize_plan({"idea": r.get("idea")}, "picture")["idea"]
    voice: str = str(r["voice"]) if r.get("voice") in VOICE_KEYS else "none"
    brand: str = str(r["brand"]) if r.get("brand") in BRANDS else ("logo" if r.get("logo") else "name")
    scenes: list[dict[str, Any]] = []
    for x in r.get("scenes") or []:
        if len(scenes) >= MAX_SCENES:
            break
        if not isinstance(x, dict):
            continue
        prompt = ai._clean_line(x.get("prompt"), 700)
        if not prompt:
            continue
        sec = x.get("seconds")
        sec = int(sec) if isinstance(sec, (int, float)) and not isinstance(sec, bool) else 5
        scenes.append({"title": ai._clean_line(x.get("title"), 60) or f"Scene {len(scenes) + 1}", "prompt": prompt, "seconds": max(MIN_SCENE_S, min(MAX_SCENE_S, sec)),
                       "say": ai._clean_line(x.get("say"), 240) if voice != "none" else ""})
    if not scenes:
        raise eng.StatusError(422, "The video plan has no scenes")
    if not idea["headline"]:
        raise eng.StatusError(422, "The video plan has no idea (headline)")
    total = sum(s["seconds"] for s in scenes)
    if total > MAX_TOTAL_S:
        raise eng.StatusError(422, f"The scenes add up to {total} seconds; at most {MAX_TOTAL_S} (a Status video can be 30 s with the closing card). Shorten a scene.")
    o: dict[str, Any] = r["outro"] if isinstance(r.get("outro"), dict) else {}
    outro_say = ai._clean_line(o.get("say"), 120) if voice != "none" else ""
    if voice != "none":
        lang = lang_of(voice)
        for n, sc in enumerate(scenes, 1):
            words, room = len(sc["say"].split()), max(2, int(sc["seconds"] * WORDS_PER_SEC[lang] + 0.5))
            if words > room:
                raise eng.StatusError(422, f"Scene {n}: the spoken line has {words} words but {sc['seconds']} seconds only fits about {room}. Shorten it (scenes[{n - 1}].say).")
        if len(outro_say.split()) > OUTRO_SAY_WORDS[lang]:
            raise eng.StatusError(422, f"The closing card is only 2.5 seconds long: its spoken line (outro.say) can have at most {OUTRO_SAY_WORDS[lang]} words.")
        if not any(sc["say"] for sc in scenes):
            raise eng.StatusError(422, "The voice-over has no lines: give each scene a short spoken line (scenes[i].say), in English for an English voice and in Urdu script for the Urdu voice.")
    return {"idea": idea, "style_anchor": ai._clean_line(r.get("style_anchor"), 600), "scenes": scenes, "logo": brand == "logo", "brand": brand, "voice": voice,
            "outro": {"headline": ai._clean_line(o.get("headline"), 60), "cta": ai._clean_line(o.get("cta"), 50), "contact": ai._clean_line(o.get("contact"), 90), "say": outro_say} if (o or outro_say) else None}


def total_seconds(plan: dict[str, Any]) -> int:
    return int(sum(s["seconds"] for s in plan["scenes"]))


def credits_for(plan: dict[str, Any]) -> int:
    return int(sum(cre.video_credits_for(s["seconds"]) for s in plan["scenes"]))


def spoken_lines(plan: dict[str, Any]) -> list[str]:
    """One spoken line per scene, then the one of the closing card ('' = silence there)."""
    if plan.get("voice", "none") == "none":
        return []
    return [s.get("say") or "" for s in plan["scenes"]] + [((plan.get("outro") or {}).get("say") or "")]


def voice_credits_for(plan: dict[str, Any]) -> int:
    return int(sum(glbgpt.voice_credits(plan["voice"], t) for t in spoken_lines(plan) if t))


def _scene_prompt(plan: dict[str, Any], scene: dict[str, Any]) -> str:
    anchor = plan["style_anchor"].strip()
    return (f"{anchor}. " if anchor else "") + f"{scene['prompt']}. {cre.VIDEO_STYLE}"


def _key(tenant_id: str, prompt: str, seconds: int) -> str:
    return f"status:clip:{tenant_id}:{hashlib.sha1(f'{prompt}|{seconds}'.encode('utf-8')).hexdigest()[:24]}"


async def _clip(tenant_id: str, prompt: str, seconds: int) -> tuple[bytes, int]:
    """One scene: the kept clip when this exact scene was made in the last hour (no credits), else a new one. -> (mp4, credits used now)."""
    k = _key(tenant_id, prompt, seconds)
    kept = rds.get(k)
    if kept:
        return base64.b64decode(kept), 0
    data, credits = await glbgpt.make_video(prompt, seconds=seconds)
    rds.set(k, base64.b64encode(data).decode(), ex=CLIP_TTL)
    return data, credits or cre.video_credits_for(seconds)


def _outro_png(db: Session, tenant: Tenant, p: Any, plan: dict[str, Any], company: str = "", brand: str = "") -> bytes | None:
    """The closing card: the logo (when chosen) or the company NAME, the headline, the call to action and the contact line."""
    o = plan.get("outro")
    if not o or not render.renderer_available():
        return None
    company = company or tenant.name
    brand = brand or plan.get("brand") or ("logo" if plan.get("logo") else "name")
    footer = (getattr(p, "footer", "") or "").lower()
    contact = o["contact"] if o["contact"] and o["contact"].lower() not in footer else ""      # the profile's footer line is drawn on every card: do not print the same contact twice
    f = eng.settle(eng.clean_fields({"mode": "own", "kind": "image", "template": "gradient", "headline": o["headline"] or company, "sub": "", "badge": "", "cta": o["cta"], "caption": "",
                                     "link": contact, "btn_link": "", "plain": False}), False)
    opts = eng.card_options(f, p, tenant)
    if brand != "logo":
        opts["logo"] = ""                                     # the owner did not choose the logo for this video
    if brand == "name":
        opts["brand"] = company
    return render.render_card(opts)


def _vkey(tenant_id: str, text: str, voice: str) -> str:
    return f"status:voice:{tenant_id}:{hashlib.sha1(f'{voice}|{text}'.encode('utf-8')).hexdigest()[:24]}"


async def _voice(tenant_id: str, text: str, voice: str) -> tuple[bytes, int]:
    """One spoken line: the kept one when this exact line was made in the last hour (no credits), else a new one. -> (mp3, credits used now)."""
    k = _vkey(tenant_id, text, voice)
    kept = rds.get(k)
    if kept:
        return base64.b64decode(kept), 0
    data, credits = await glbgpt.make_voice(text, voice)
    rds.set(k, base64.b64encode(data).decode(), ex=CLIP_TTL)
    return data, credits


async def make_story_video(db: Session, tenant: Tenant, plan_raw: dict[str, Any], *, brief: str = "", when: datetime | None = None) -> StatusPost:
    """The owner approved this storyboard: make the clips, put the video together and keep it as a draft. Raises a readable StatusError."""
    if access.trial_expired(tenant):
        raise eng.StatusError(402, access.TRIAL_ENDED_MSG)
    plan = clean_plan(plan_raw)
    if not video_compose.available():
        raise eng.StatusError(503, "Video editing (ffmpeg) is not installed on this server yet.")
    _op, p, company = studio._context(db, tenant)
    b = cre.budget(db, tenant, p)
    if not b["available"]:
        raise eng.StatusError(503, "AI Creativity is not set up on this server yet.")
    if not b["videosAllowed"]:
        raise eng.StatusError(402, "Videos are not included in your plan or are switched off (Status > Brand kit).")
    prompts = [(_scene_prompt(plan, s), s["seconds"]) for s in plan["scenes"]]
    need = sum(cre.video_credits_for(sec) for pr, sec in prompts if not rds.exists(_key(tenant.id, pr, sec)))     # a scene made in the last hour costs nothing again
    lines = spoken_lines(plan)
    need += sum(glbgpt.voice_credits(plan["voice"], t) for t in lines if t and not rds.exists(_vkey(tenant.id, t, plan["voice"])))
    if need > b["creditsLeft"]:
        raise eng.StatusError(402, f"This video needs about {need} credits and only {b['creditsLeft']} are left this month (Status > Brand kit > AI Creativity). Use fewer or shorter scenes.")
    when = studio._when(when)
    results, voices = await asyncio.gather(asyncio.gather(*[_clip(tenant.id, pr, sec) for pr, sec in prompts], return_exceptions=True),
                                           asyncio.gather(*[_voice(tenant.id, t, plan["voice"]) if t else asyncio.sleep(0) for t in lines], return_exceptions=True))
    tz = eng.tz_of(db, tenant.id)
    spoken: list[bytes | None] = []
    voice_error: glbgpt.GlbError | None = None
    for t, v in zip(lines, voices):
        if not t:
            spoken.append(None)
        elif isinstance(v, BaseException):
            voice_error = voice_error or (v if isinstance(v, glbgpt.GlbError) else glbgpt.GlbError("The voice could not be made.", "other"))
            spoken.append(None)
        else:
            vdata, vcredits = v  # type: ignore[misc]
            if vcredits:
                eng.bump_usage(db, tenant.id, tz, credits=vcredits)           # spent whatever happens next
            spoken.append(vdata)
    clips: list[bytes] = []
    failed: list[str] = []
    first: glbgpt.GlbError | None = None
    for s, r in zip(plan["scenes"], results):
        if isinstance(r, BaseException):
            failed.append(s["title"])
            if isinstance(r, glbgpt.GlbError):
                first = first or r
            else:
                log.error("a story video scene failed unexpectedly", exc_info=r)
            continue
        data, credits = r
        if credits:
            eng.bump_usage(db, tenant.id, tz, images=1, credits=credits)           # spent whatever happens next
        clips.append(data)
    if first is not None and first.kind in ("key", "credits"):
        eng._notify(db, tenant.id, "failed", "AI Creativity could not make a video scene", str(first)[:200])
    if failed:
        why = cre._friendly(first) if first else "A scene could not be made."
        raise eng.StatusError(502, f"{why} Failed: {', '.join(failed)}. The scenes that worked are kept for an hour, so trying again only makes the missing one(s).")
    if voice_error is not None:
        raise eng.StatusError(502, f"{cre._friendly(voice_error)} The voice-over could not be made. The scenes and the lines that worked are kept for an hour, so trying again only makes the missing part(s).")
    brand = plan["brand"]
    logo = video_compose.logo_png(tenant.logo_data) if brand == "logo" else None
    if brand == "logo" and logo is None:
        brand = "name"                                                     # the logo cannot be read: the company name is shown instead
    badge = video_compose.wordmark_png(company, p.accent or tenant.brand_color or "") if brand == "name" else None
    outro = await asyncio.to_thread(_outro_png, db, tenant, p, plan, company, brand)
    try:
        data = await video_compose.compose(clips, logo=logo, wordmark=badge, outro_png=outro, voice=spoken or None)
    except video_compose.VideoError as e:
        raise eng.StatusError(502, f"{e} The scenes are kept for an hour; trying again does not cost credits.") from e
    f = studio._post_fields(p, plan["idea"], brief, plan["style_anchor"] or plan["scenes"][0]["prompt"])
    s = await cre.save_video_post(db, tenant, f, data)
    if when:
        s.scheduled_at = when
        db.commit()
        db.refresh(s)
    return s
