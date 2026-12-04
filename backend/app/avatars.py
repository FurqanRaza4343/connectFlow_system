"""Profile pictures (DP) of chats and groups, served from OUR server.

WhatsApp hands out a short-lived pps.whatsapp.net link. The browser never gets it (the link dies within hours and it would make every viewer's browser
call WhatsApp's CDN): we fetch the picture once, shrink it to a small JPEG, keep it in Redis for a day and serve it from /api/chats/avatar.

WhatsApp rate-limits picture lookups hard (and a flood of lookups looks like scraping), so lookups are cheap to refuse:
  * a person who has no picture / hides it is remembered for 6 hours (no second lookup);
  * a rate-limit answer from WhatsApp pauses ALL lookups of that number for 90 seconds;
  * at most 6 lookups a minute per number, ONE at a time on the whole server, with a short random pause after each (a person scrolling a list, not a scraper);
  * switched off by default per number (`instances.show_avatars`): the owner turns pictures on knowingly;
  * only chats that exist in the stored chat list can be asked for (nobody can use our number to look up arbitrary people)."""
import asyncio
import base64
import io
import logging
import random
import re
import time
from urllib.parse import urlparse

import httpx
from PIL import Image

from . import wa_client as wa
from .deps import rds

log = logging.getLogger("avatars")

TTL_OK_S = 24 * 3600
TTL_NONE_S = 6 * 3600
WAIT_S = 90
MAX_PER_MIN = 6
SIZE = 96
MAX_DOWNLOAD = 700 * 1024
MAX_PIXELS = 25_000_000
ALLOWED_HOSTS = (".whatsapp.net", ".whatsapp.com", ".fbcdn.net")
CHAT_ID_RE = re.compile(r"^[0-9A-Za-z._:-]{1,64}@(c\.us|g\.us|lid|s\.whatsapp\.net)$")

_sem: asyncio.Semaphore | None = None


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(1)
    return _sem


def host_ok(url: str) -> bool:
    """Only https links on WhatsApp's own CDN are ever fetched (the link comes from the gateway, but it is checked anyway)."""
    try:
        u = urlparse(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and u.port in (None, 443) and any(host.endswith(s) for s in ALLOWED_HOSTS) and not u.username


def shrink(data: bytes) -> bytes | None:
    """Any picture -> a small square-ish JPEG (about 3-6 KB), or None when the bytes are not a usable image."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_PIXELS:
                return None
            im = im.convert("RGB")
            im.thumbnail((SIZE, SIZE))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=72, optimize=True)
            return out.getvalue()
    except Exception:  # noqa: BLE001  PIL raises many kinds of errors for a corrupt file
        return None


def _key(inst_id: str, chat_id: str) -> str:
    return f"av:{inst_id}:{chat_id}"


def cached(inst_id: str, chat_id: str) -> tuple[bool, bytes | None]:
    """(known, picture): known=False = never looked up; known=True with None = looked up, there is no picture."""
    try:
        v = rds.get(_key(inst_id, chat_id))
    except Exception:  # noqa: BLE001
        return False, None
    if v is None:
        return False, None
    return True, (None if v == "-" else base64.b64decode(v))


def _remember(inst_id: str, chat_id: str, jpeg: bytes | None) -> None:
    try:
        rds.set(_key(inst_id, chat_id), "-" if jpeg is None else base64.b64encode(jpeg).decode(), ex=TTL_NONE_S if jpeg is None else TTL_OK_S)
    except Exception:  # noqa: BLE001
        log.warning("could not cache a picture")


def _allow_lookup(inst_id: str) -> bool:
    try:
        if rds.get(f"av:wait:{inst_id}"):
            return False
        k = f"av:rate:{inst_id}:{int(time.time() // 60)}"
        n = rds.incr(k)
        if n == 1:
            rds.expire(k, 120)
        return int(n) <= MAX_PER_MIN
    except Exception:  # noqa: BLE001  without Redis do not hammer WhatsApp
        return False


async def _download(url: str) -> bytes | None:
    if not host_ok(url):
        log.warning("refused a picture link on an unexpected host")
        return None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0), follow_redirects=False) as c:
            async with c.stream("GET", url) as r:
                if r.status_code != 200 or not (r.headers.get("content-type", "").startswith("image/")):
                    return None
                buf = bytearray()
                async for part in r.aiter_bytes():
                    buf += part
                    if len(buf) > MAX_DOWNLOAD:
                        return None
                return bytes(buf)
    except httpx.HTTPError:
        return None


class Later(Exception):
    """Not an answer yet (WhatsApp is rate-limiting or too many lookups): the browser should try again later."""


async def get_avatar(inst_id: str, sid: str, chat_id: str, is_group: bool) -> bytes | None:
    """The small JPEG of a chat's picture, or None when it has none. Raises Later when a lookup cannot be made right now."""
    known, pic = cached(inst_id, chat_id)
    if known:
        return pic
    if not _allow_lookup(inst_id):
        raise Later("too many picture lookups right now")
    async with _semaphore():
        known, pic = cached(inst_id, chat_id)  # another request may have just filled it
        if known:
            return pic
        try:
            url = await wa.profile_picture(sid, chat_id, group=is_group)
        except wa.WAError as e:
            if e.status in (408, 429, 503):
                try:
                    rds.set(f"av:wait:{inst_id}", "1", ex=WAIT_S)
                except Exception:  # noqa: BLE001
                    pass
                raise Later("WhatsApp is busy") from e
            if e.status in (400, 404, 409):  # not a valid chat / not started: nothing to show, ask again later rather than caching a false 'none'
                raise Later("not available now") from e
            raise
        await asyncio.sleep(random.uniform(0.6, 1.6))  # pace the next lookup (the semaphore is still held)
        if not url:  # a real answer: this chat has no picture (or hides it)
            _remember(inst_id, chat_id, None)
            return None
        raw = await _download(url)
        if raw is None:  # the download failed: not a 'no picture' answer, so it is not remembered
            raise Later("the picture could not be downloaded")
        jpeg = shrink(raw)
        _remember(inst_id, chat_id, jpeg)
        return jpeg
