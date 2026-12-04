"""Live check of the GlobalGPT connection (needs the real key; costs about 141 credits for the picture, about 500-1000 more with --video). Prints no key.

    GLBGPT_API_KEY=sk-glb-... python scripts/glb_smoke.py [--video] [--save out.jpg]        (from backend/, or inside the api container where the key is already set)

It answers the three questions that decide whether AI Creativity works with the owner's plan: does the key work, what does a picture / a clip cost
(GlobalGPT's own estimate and what the task really used), and does a vertical picture come back as a usable JPEG.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app import glbgpt  # noqa: E402
from app.config import settings  # noqa: E402


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", action="store_true", help="also make one 5 s vertical clip")
    ap.add_argument("--save", default="", help="write the picture to this file")
    a = ap.parse_args()
    if not glbgpt.configured():
        print("GLBGPT_API_KEY is empty")
        return 2
    print(f"base {settings.glbgpt_base_url}  image model {settings.glbgpt_image_model}  video model {settings.glbgpt_video_model}")
    async with httpx.AsyncClient(base_url=settings.glbgpt_base_url, timeout=30.0, headers={"Authorization": f"Bearer {settings.glbgpt_api_key.strip()}"}) as c:
        for kind in ("image", "video"):
            r = await c.get("/models", params={"type": kind})
            print(f"GET /models?type={kind}: HTTP {r.status_code}", end="")
            if r.status_code == 200:
                d = r.json()
                rows = d.get("data") if isinstance(d, dict) else d
                ids = [m.get("id") for m in (rows or []) if isinstance(m, dict)]
                print(f", {len(ids)} models, e.g. {', '.join(map(str, ids[:6]))}")
            else:
                print(f"  {r.text[:160]}")
        if r.status_code in (401, 403):
            print("The key is refused (or the plan has no API access). Stop here.")
            return 1
    est = await glbgpt.estimate(settings.glbgpt_image_model, prompt="a calm tea shop at dawn", aspect_ratio="9:16")
    print(f"estimate for one picture: {est if est is not None else 'not available'} credits")
    try:
        data, credits = await glbgpt.make_image("A calm, modern tea shop at dawn, soft light. Vertical 9:16, no text, no logos.")
    except glbgpt.GlbError as e:
        print(f"PICTURE FAILED ({e.kind}): {e}")
        return 1
    print(f"picture OK: {len(data) / 1024:.0f} KB JPEG, {credits} credits used")
    if a.save:
        Path(a.save).write_bytes(data)
        print(f"saved to {a.save}")
    if a.video:
        try:
            clip, vc = await glbgpt.make_video("A slow, smooth camera move over a tea shop counter at dawn. Vertical, no text.", seconds=5)
        except glbgpt.GlbError as e:
            print(f"VIDEO FAILED ({e.kind}): {e}")
            return 1
        print(f"video OK: {len(clip) / 1024 / 1024:.1f} MB mp4, {vc} credits used")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
