"""Joins the AI clips of a story video into ONE branded vertical video with ffmpeg: the clips one after the other, the workspace's logo in a corner, and a closing card
(logo, name, call to action, contact) drawn by our own card renderer, so the words are sharp and in the right language (the AI video model cannot write text).

Input and output are bytes; the work is done in a temporary folder with fixed argument lists (no shell, nothing from the owner is ever put into a command line).
Output: 720 x 1280, 24 fps, H.264 yuv420p, `faststart`, and at most MAX_BYTES (WhatsApp refuses bigger Status videos). The sound track is the voice-over when the owner chose one (each spoken line is
placed at the start of its scene, sped up a little when it is longer than the scene, silence elsewhere); otherwise there is no sound track (a Status video plays fine silent)."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import tempfile

from .config import settings

log = logging.getLogger("connectflow.video")

W, H, FPS = 720, 1280, 24
OUTRO_SECONDS = 2.5
MAX_BYTES = 15 * 1024 * 1024
TIMEOUT_S = 240


class VideoError(Exception):
    """A readable reason the video could not be put together."""


def available() -> bool:
    return shutil.which(settings.ffmpeg_bin) is not None


def logo_png(data_url: str | None) -> bytes | None:
    """The workspace logo (a data URL: png / jpeg / webp / svg) as PNG bytes with a transparent background, or None when there is none or it cannot be read."""
    import base64
    import re

    if not data_url:
        return None
    m = re.match(r"^data:image/(png|jpeg|webp|svg\+xml);base64,(.+)$", data_url, re.S)
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(2))
        if m.group(1) == "svg+xml":
            import resvg_py
            raw = bytes(resvg_py.svg_to_bytes(svg_string=raw.decode("utf-8", "replace"), width=600))
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGBA")
            im.thumbnail((600, 600))
            out = io.BytesIO()
            im.save(out, "PNG")
            return out.getvalue()
    except Exception:  # noqa: BLE001 - a logo that cannot be read simply means "no logo"
        log.warning("the workspace logo could not be read for a video", exc_info=True)
        return None


async def _run(args: list[str], cwd: str) -> None:
    proc = await asyncio.create_subprocess_exec(settings.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", *args, cwd=cwd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), timeout=TIMEOUT_S)
    except asyncio.TimeoutError as e:
        proc.kill()
        raise VideoError("Putting the video together took too long.") from e
    if proc.returncode != 0:
        log.error("ffmpeg failed: %s", (err or b"").decode("utf-8", "replace")[-600:])
        raise VideoError("The clips could not be joined into one video.")


def wordmark_png(name: str, accent: str = "#004ecb") -> bytes | None:
    """The company NAME as a small dark rounded badge with a transparent background (used instead of a logo when the workspace has none or the owner chose 'company name only'),
    drawn by the same renderer as the cards. None when there is no name or the renderer is missing."""
    from .status_render import esc, is_hex

    text = " ".join((name or "").split())[:24]
    if not text:
        return None
    try:
        import resvg_py
    except ImportError:
        return None
    size = 56
    width = int(len(text) * size * 0.66 + 140)
    dot = accent if is_hex(accent) else "#004ecb"
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="120" viewBox="0 0 {width} 120"><rect width="{width}" height="120" rx="60" fill="#000" fill-opacity="0.55"/>'
           f'<circle cx="62" cy="60" r="17" fill="{dot}"/><text x="96" y="78" font-size="{size}" font-weight="700" fill="#fff" font-family="DejaVu Sans, sans-serif">{esc(text)}</text></svg>')
    try:
        return bytes(resvg_py.svg_to_bytes(svg_string=svg, width=width, font_family="DejaVu Sans"))
    except Exception:  # noqa: BLE001 - a name badge that cannot be drawn simply means no badge
        log.warning("the company name badge could not be drawn", exc_info=True)
        return None


async def compose(clips: list[bytes], *, logo: bytes | None = None, wordmark: bytes | None = None, outro_png: bytes | None = None, voice: list[bytes | None] | None = None) -> bytes:
    """The clips (mp4 bytes, any size) -> one branded mp4. `logo` (PNG with transparency) or else `wordmark` (the company-name badge): drawn top right over every clip.
    `outro_png`: a 1080 x 1920 card shown for OUTRO_SECONDS at the end. `voice`: one mp3 (or None) per clip, then one for the closing card: the spoken lines."""
    if not clips:
        raise VideoError("There are no clips to join.")
    if not available():
        raise VideoError("Video editing is not installed on this server (ffmpeg).")
    with tempfile.TemporaryDirectory(prefix="cfvid-") as d:
        args: list[str] = []
        for i, c in enumerate(clips):
            with open(os.path.join(d, f"c{i}.mp4"), "wb") as f:
                f.write(c)
            args += ["-i", f"c{i}.mp4"]
        n = len(clips)
        idx = n
        mark = logo or wordmark
        mark_filter = "scale=-1:150" if logo else "scale=w=520:h=84:force_original_aspect_ratio=decrease"
        if mark:
            with open(os.path.join(d, "mark.png"), "wb") as f:
                f.write(mark)
            args += ["-i", "mark.png"]
            mark_i, idx = idx, idx + 1
        if outro_png:
            with open(os.path.join(d, "outro.png"), "wb") as f:
                f.write(outro_png)
            args += ["-loop", "1", "-t", str(OUTRO_SECONDS), "-i", "outro.png"]
            outro_i, idx = idx, idx + 1
        parts = [f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={FPS},format=yuv420p,setsar=1[v{i}]" for i in range(n)]
        parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[main]")
        last = "main"
        if mark:
            parts.append(f"[{mark_i}:v]{mark_filter}[lg]")
            parts.append(f"[{last}][lg]overlay=W-w-36:40[branded]")
            last = "branded"
        if outro_png:
            parts.append(f"[{outro_i}:v]scale={W}:{H},fps={FPS},format=yuv420p,setsar=1,fade=t=in:st=0:d=0.4[outro]")
            parts.append(f"[{last}][outro]concat=n=2:v=1:a=0[final]")
            last = "final"
        audio = ["-an"]
        if voice and any(voice):
            seg_len = [await probe_seconds(c) for c in clips] + ([OUTRO_SECONDS] if outro_png else [])
            labels: list[str] = []
            for j, dur in enumerate(seg_len):
                vb = voice[j] if j < len(voice) else None
                if vb:
                    with open(os.path.join(d, f"v{j}.mp3"), "wb") as f:
                        f.write(vb)
                    args += ["-i", f"v{j}.mp3"]
                    vd = await probe_seconds(vb)
                    tempo = min(1.3, max(1.0, vd / max(0.5, dur - 0.35))) if vd else 1.0      # a line longer than its scene is sped up a little (never more than 30 %), the rest is cut
                    parts.append(f"[{idx}:a]aresample=44100,aformat=channel_layouts=mono,adelay=200," + (f"atempo={tempo:.3f}," if tempo > 1.001 else "") + f"apad=whole_dur={dur:.3f},atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[a{j}]")
                    idx += 1
                else:
                    parts.append(f"anullsrc=r=44100:cl=mono:d={dur:.3f},asetpts=PTS-STARTPTS[a{j}]")
                labels.append(f"[a{j}]")
            parts.append("".join(labels) + f"concat=n={len(labels)}:v=0:a=1[aout]")
            audio = ["-map", "[aout]", "-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-ac", "1"]
        out = os.path.join(d, "out.mp4")
        for crf, maxrate in ((26, "3M"), (31, "1800k"), (35, "1000k")):
            await _run([*args, "-filter_complex", ";".join(parts), "-map", f"[{last}]", *audio, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-maxrate", maxrate, "-bufsize", "6M",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", "out.mp4"], d)
            size = os.path.getsize(out)
            if size <= MAX_BYTES:
                with open(out, "rb") as f:
                    return f.read()
            log.warning("the joined video is %s bytes, encoding it smaller", size)
        raise VideoError("The finished video is too big for a WhatsApp Status even when compressed; use fewer or shorter scenes.")


async def probe_seconds(data: bytes) -> float:
    """The length of an mp4 in seconds (read from ffmpeg's own banner), 0.0 when it cannot be read."""
    import re

    if not available():
        return 0.0
    with tempfile.TemporaryDirectory(prefix="cfvid-") as d:
        with open(os.path.join(d, "x.mp4"), "wb") as f:
            f.write(data)
        proc = await asyncio.create_subprocess_exec(settings.ffmpeg_bin, "-hide_banner", "-i", "x.mp4", cwd=d, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _o, err = await proc.communicate()
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", (err or b"").decode("utf-8", "replace"))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
