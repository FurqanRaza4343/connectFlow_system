"""GlobalGPT (glbgpt.com) as the picture and video maker for the WhatsApp Status "AI Creativity".

GlobalGPT has one OpenAI-style API (https://www.glbgpt.com/home/api/docs): chat on /v1/chat/completions, and pictures / videos as asynchronous TASKS:

    POST /v1/tasks            {"model", "prompt", "aspect_ratio", "images"?, "resolution"?, "duration"?, ...}  + header Idempotency-Key   -> a task (id, status)
    GET  /v1/tasks/{id}       status queued | processing | succeeded | failed; on success ``output.url`` is the picture / the mp4 (kept 30 days)
    POST /v1/tasks/estimate   the credits a task would cost, without making it

Billing is in CREDITS (one 1K picture ~141, a 5 s Kling clip ~500-1000); the account's plan gives a monthly amount of them. The key (``sk-glb-...``) is the platform's own, set by the
operator in ``infra/.env`` (GLBGPT_API_KEY); workspaces never see it. Every call here is short, bounded and never raises anything but ``GlbError`` (callers fall back to a free designed card).
Nothing else in the app knows GlobalGPT's wire format: the rest asks for ``make_image`` / ``make_video`` and gets bytes plus the credits used.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import time
from typing import Any

import httpx

from .config import settings

log = logging.getLogger("connectflow.glbgpt")

MAX_BYTES = 40 * 1024 * 1024          # a result bigger than this is refused (a 5 s clip is a few MB)
_transport: httpx.AsyncBaseTransport | None = None      # tests put an httpx.MockTransport here
ASPECTS = ("9:16", "2:3", "1:1")      # a Status is 9:16; if a model refuses it the next closest one is tried (the picture is then scaled to fill the story)


class GlbError(Exception):
    """GlobalGPT could not give a result. ``kind``: key | credits | busy | policy | input | down | slow | other (for the message shown to the operator)."""

    def __init__(self, message: str, kind: str = "other", status: int = 0):
        super().__init__(message)
        self.kind, self.status = kind, status


def configured() -> bool:
    return bool(settings.glbgpt_api_key.strip())


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=settings.glbgpt_base_url.rstrip("/"), timeout=timeout, transport=_transport,
                             headers={"Authorization": f"Bearer {settings.glbgpt_api_key.strip()}", "Accept": "application/json"})


def _words(resp: httpx.Response) -> str:
    try:
        d = resp.json()
        e = d.get("error") if isinstance(d, dict) else None
        return str((e.get("message") or e.get("code") or e) if isinstance(e, dict) else (e or d))[:200]
    except ValueError:
        return resp.text[:200]


def _raise_for(resp: httpx.Response) -> None:
    s = resp.status_code
    if s < 400:
        return
    if s in (401, 403):
        raise GlbError("GlobalGPT refused the server's API key (deleted, switched off, or the plan has no API access). Create a new key at glbgpt.com/home/api/keys and put it in infra/.env (GLBGPT_API_KEY).", "key", s)
    if s == 402:
        raise GlbError("GlobalGPT credits are finished for this account.", "credits", s)
    if s == 429:
        raise GlbError("GlobalGPT is busy (rate limit): try again in a minute.", "busy", s)
    if s == 400 or s == 422:
        raise GlbError(f"GlobalGPT did not accept the request: {_words(resp)}", "input", s)
    raise GlbError(f"GlobalGPT error {s}: {_words(resp)}", "down" if s >= 500 else "other", s)


async def _request(method: str, path: str, *, json: dict | None = None, headers: dict | None = None, timeout: float = 30.0, tries: int = 3) -> dict[str, Any]:
    if not configured():
        raise GlbError("GlobalGPT is not set up on this server (GLBGPT_API_KEY is empty).", "key")
    last: GlbError | None = None
    for attempt in range(tries):
        if attempt:
            await asyncio.sleep(min(2.0 * 3 ** (attempt - 1), 20.0))
        try:
            async with _client(timeout) as c:
                resp = await c.request(method, path, json=json, headers=headers)
        except (httpx.TransportError, httpx.TimeoutException) as e:
            last = GlbError(f"GlobalGPT could not be reached ({type(e).__name__}).", "down")
            continue
        try:
            _raise_for(resp)
        except GlbError as e:
            if e.kind in ("busy", "down"):       # worth another try; a bad key / bad input is not
                last = e
                continue
            raise
        try:
            d = resp.json()
        except ValueError as e:
            raise GlbError("GlobalGPT answered with something that is not JSON.", "other") from e
        return d if isinstance(d, dict) else {"data": d}
    raise last or GlbError("GlobalGPT did not answer.", "down")


def _credits_of(task: dict[str, Any]) -> int:
    for k in ("credits_charged", "credits_used", "credits_reserved", "credits"):
        v = task.get(k)
        if isinstance(v, (int, float)) and v >= 0:
            return int(v)
    return 0


async def estimate(model: str, **params: Any) -> int | None:
    """The credits a task would cost (GlobalGPT's own number), or None when it cannot be asked."""
    try:
        d = await _request("POST", "/tasks/estimate", json={"model": model, **params}, tries=1, timeout=15.0)
    except GlbError:
        return None
    for k in ("credits", "estimated_credits", "credits_estimate", "cost"):
        v = d.get(k)
        if isinstance(v, (int, float)) and v >= 0:
            return int(v)
    return None


async def _run(model: str, prompt: str, *, params: dict[str, Any], budget_s: float, poll_s: float = 6.0, salt: str = "") -> tuple[str, int]:
    """Make one task and wait for it. -> (the result url, credits used). ``salt``: a deliberate "make it again" (the same request inside an hour would hand back the old result)."""
    key = hashlib.sha1(f"{model}|{prompt}|{sorted(params.items())}|{salt}|{int(time.time() // 3600)}".encode("utf-8")).hexdigest()[:32]   # a retry within the hour is the same task: never charged twice
    task = await _request("POST", "/tasks", json={"model": model, "prompt": prompt[:4000], **params}, headers={"Idempotency-Key": key}, timeout=45.0)
    tid = str(task.get("id") or "")
    if not tid:
        raise GlbError("GlobalGPT did not return a task id.", "other")
    t0 = time.monotonic()
    while True:
        status = str(task.get("status") or "").lower()
        if status == "succeeded":
            out = task.get("output") or {}
            url = out.get("url") if isinstance(out, dict) else None
            if not url:
                raise GlbError("GlobalGPT finished but gave no result link.", "other")
            return str(url), _credits_of(task)
        if status == "failed":
            err = task.get("error") or {}
            code = str((err.get("code") if isinstance(err, dict) else err) or "")
            kind = "policy" if code == "content_policy_violation" else "busy" if code == "rate_limited" else "input" if code == "invalid_input" else "down"
            raise GlbError(f"GlobalGPT could not make it ({code or 'failed'}).", kind)
        if time.monotonic() - t0 > budget_s:
            raise GlbError(f"GlobalGPT took longer than {int(budget_s)} s: it was given up (the task {tid} may still finish and be charged).", "slow")
        await asyncio.sleep(poll_s)
        task = await _request("GET", f"/tasks/{tid}", timeout=30.0)


async def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise GlbError("GlobalGPT gave a result link that is not https.", "other")
    try:
        async with httpx.AsyncClient(timeout=120.0, transport=_transport, follow_redirects=True) as c:
            async with c.stream("GET", url) as r:
                if r.status_code >= 400:
                    raise GlbError(f"The result could not be downloaded (HTTP {r.status_code}).", "down")
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BYTES:
                        raise GlbError("The result is too large.", "other")
                return bytes(buf)
    except (httpx.TransportError, httpx.TimeoutException) as e:
        raise GlbError(f"The result could not be downloaded ({type(e).__name__}).", "down") from e


def _story_jpeg(raw: bytes) -> bytes:
    """A picture of any size / format -> a JPEG that fits the story (at most 1080 x 1920). A file Pillow cannot read is refused."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            im = im.convert("RGB")
            im.thumbnail((1080, 1920))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=90, optimize=True)
            return out.getvalue()
    except Exception as e:  # noqa: BLE001
        raise GlbError("GlobalGPT's picture could not be read.", "other") from e


async def make_image(prompt: str, *, model: str = "", salt: str = "") -> tuple[bytes, int]:
    """A vertical picture for a Status. -> (JPEG bytes, credits used). Tries 9:16, then the closest shapes a model accepts."""
    m = model or settings.glbgpt_image_model
    last: GlbError | None = None
    for ratio in ASPECTS:
        try:
            url, credits = await _run(m, prompt, params={"aspect_ratio": ratio}, budget_s=float(settings.glbgpt_image_wait_s), salt=salt)
            return _story_jpeg(await _download(url)), credits or settings.glbgpt_image_credits
        except GlbError as e:
            last = e
            if e.kind != "input":              # only "this shape is not accepted" is worth the next shape
                raise
    raise last or GlbError("GlobalGPT did not make the picture.", "other")


async def make_video(prompt: str, *, model: str = "", seconds: int = 5, image: str = "") -> tuple[bytes, int]:
    """A short vertical clip. -> (mp4 bytes, credits used). ``image`` = a public https link of the first frame (optional)."""
    m = model or settings.glbgpt_video_model
    params: dict[str, Any] = {"aspect_ratio": "9:16", "resolution": settings.glbgpt_video_resolution, "duration": max(3, min(15, int(seconds)))}
    if image.startswith("https://"):
        params["images"] = [image]
    url, credits = await _run(m, prompt, params=params, budget_s=float(settings.glbgpt_video_wait_s), poll_s=10.0)
    data = await _download(url)
    if len(data) < 20_000 or data[4:8] != b"ftyp":
        raise GlbError("GlobalGPT's clip is not a usable mp4.", "other")
    return data, credits or settings.glbgpt_video_credits


# ---------------------------------------------------------------- voice-over (text to speech)
# key -> (model, ElevenLabs voice id, language code or ""). The voices are those GlobalGPT lists for the model (GET /v1/voices?model=...); Urdu needs the v3 model.
VOICES: dict[str, tuple[str, str, str]] = {
    "en_m": ("eleven_v4_turbo", "I4UoRdEF5E8JGdw96654", ""),       # Alex: upbeat male, made for social media shorts
    "en_f": ("eleven_v4_turbo", "1qEiC6qsybMkmnNdVMbK", ""),       # Monika Sogam: English (Indian) female
    "ur_m": ("eleven-v3", "zgqefOY5FPQ3bB7OZTVR", "ur"),           # Niraj, a Hindi / Urdu narrator, with the Urdu language code (the text is written in Urdu script)
}
VOICE_RATE = {"eleven_v4_turbo": 165, "eleven-v3": 330}            # credits per 1000 characters (GlobalGPT's price list)
VOICE_LABELS = {"en_m": "English voice (man)", "en_f": "English voice (woman)", "ur_m": "Urdu voice (man)"}


def voice_credits(voice: str, text: str) -> int:
    """About what narrating this text costs (GlobalGPT bills per character); the real number is read from the task."""
    model = VOICES.get(voice, VOICES["en_f"])[0]
    return max(1, -(-len(text) * VOICE_RATE.get(model, 330) // 1000))


async def make_voice(text: str, voice: str = "en_f") -> tuple[bytes, int]:
    """One spoken line. -> (mp3 bytes, credits used). Raises GlbError (callers then say so; nothing is guessed)."""
    model, voice_id, lang = VOICES.get(voice, VOICES["en_f"])
    t = " ".join((text or "").split())[:900]
    if not t:
        raise GlbError("There is no text to speak.", "input")
    meta: dict[str, Any] = {"voice_id": voice_id}
    if lang:
        meta["language_code"] = lang
    url, credits = await _run(model, t, params={"metadata": meta}, budget_s=120.0, poll_s=2.0)
    data = await _download(url)
    if len(data) < 1500:
        raise GlbError("GlobalGPT's voice is not usable audio.", "other")
    return data, credits or voice_credits(voice, t)
