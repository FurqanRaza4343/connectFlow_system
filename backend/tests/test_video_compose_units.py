"""The ffmpeg video composer: real ffmpeg on tiny synthetic clips (skipped when ffmpeg is not installed; set FFMPEG_BIN_TEST to a binary to run it on a machine without one)."""
import asyncio
import base64
import io
import os
import shutil
import subprocess

import pytest
from PIL import Image

from app import video_compose as vc
from app.config import settings

BIN = os.environ.get("FFMPEG_BIN_TEST") or shutil.which("ffmpeg") or ""
pytestmark = pytest.mark.skipif(not BIN, reason="ffmpeg is not installed")


@pytest.fixture(autouse=True)
def _bin(monkeypatch):
    monkeypatch.setattr(settings, "ffmpeg_bin", BIN)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100_000_000)       # another test lowers PIL's global limit (media.process_image)


def clip(seconds=2, size="540x960", color="red") -> bytes:
    p = subprocess.run([BIN, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=24:d={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"],
                       capture_output=True, check=True)
    return p.stdout


def png(w, h, color, alpha=255) -> bytes:
    b = io.BytesIO()
    Image.new("RGBA", (w, h), (*color, alpha)).save(b, "PNG")
    return b.getvalue()


def run(c):
    return asyncio.run(c)


def test_clips_logo_and_closing_card_become_one_720x1280_video():
    out = run(vc.compose([clip(2, color="red"), clip(2, "720x1280", "blue"), clip(1, "1280x720", "green")], logo=png(300, 120, (255, 255, 255)), outro_png=png(1080, 1920, (10, 20, 120))))
    assert out[4:8] == b"ftyp" and len(out) < vc.MAX_BYTES
    secs = run(vc.probe_seconds(out))
    assert 6.9 < secs < 7.9, secs                                     # 2 + 2 + 1 + the closing card (2.5 s)
    p = subprocess.run([BIN, "-hide_banner", "-i", "-"], input=out, capture_output=True)
    assert b"720x1280" in p.stderr and b"h264" in p.stderr


def test_without_a_logo_or_closing_card_it_still_joins_the_clips():
    out = run(vc.compose([clip(1), clip(1)]))
    assert 1.8 < run(vc.probe_seconds(out)) < 2.4


def test_nothing_to_join_and_broken_clips_give_readable_errors():
    with pytest.raises(vc.VideoError):
        run(vc.compose([]))
    with pytest.raises(vc.VideoError) as e:
        run(vc.compose([b"this is not a video"]))
    assert "could not be joined" in str(e.value)


def test_the_logo_of_the_workspace_is_read_from_its_data_url():
    good = "data:image/png;base64," + base64.b64encode(png(40, 20, (1, 2, 3))).decode()
    assert vc.logo_png(good)[:4] == b"\x89PNG"
    svg = "data:image/svg+xml;base64," + base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"><rect width="100" height="50" fill="#06c"/></svg>').decode()
    assert (vc.logo_png(svg) or b"")[:4] == b"\x89PNG"
    assert vc.logo_png(None) is None and vc.logo_png("") is None and vc.logo_png("data:text/html;base64,AAAA") is None and vc.logo_png("data:image/png;base64,@@@") is None
