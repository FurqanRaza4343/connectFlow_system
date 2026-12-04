"""Pictures from the web for the Status agent: licensed photos found by keywords, or one picture (or page) the owner pasted a link to.

Why not "any picture of the web": most pictures on the web belong to someone, and a business that posts them can be asked to pay or to take them down. So the search only looks in places
whose pictures may be used (and changed) by a business:
  * Wikimedia Commons (commons.wikimedia.org, no key): public domain, CC0 and CC BY files only (each file's own licence is read; BY-SA / ND / NC are skipped), good for people, offices, places, objects;
  * Openverse (api.openverse.org, no key, open source): CC0, public domain and CC BY pictures only (attribution is added to the caption for CC BY), mature content off;
  * Pexels (api.pexels.com), only when PEXELS_API_KEY is set (an optional extra: its new keys are paused at the moment): free photos; its guideline asks for the photographer's name, so a credit is added.
A link the owner pasted (a picture file, or a web page whose preview picture is used) is the owner's own choice: we only fetch it safely; the owner is the one who knows if they may use it.

Every download is guarded: public hosts only (netguard, redirects re-checked), a size cap, it must really decode as a JPEG/PNG/WebP, it is re-encoded without metadata and it must be big enough
for a full-screen Status. Candidates are kept for 2 hours in Redis exactly like AI pictures (status_studio), so the agent's "pick pictures" step and "save as draft" step work the same."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import time
from html import unescape
from itertools import zip_longest
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from sqlalchemy.orm import Session

from . import ai, media, status_engine as eng, status_studio as studio
from .config import settings
from .deps import rds
from .models import Tenant
from .netguard import UnsafeUrl, assert_crawlable

log = logging.getLogger("connectflow.status.webpics")

UA = "ConnectFlowBot/1.0"
MAX_DOWNLOAD = 10 * 1024 * 1024
MIN_SIDE = 480                      # a Status is 1080 x 1920: smaller than this looks soft even when stretched to fit
MAX_PER_SEARCH = 6
MAX_TRIES = 15                       # pictures tried per search (some refuse automated downloads)
SEARCHES_PER_HOUR = 30
CACHE_TTL = 3600
OPENVERSE = "https://api.openverse.org/v1/images/"
PEXELS = "https://api.pexels.com/v1/search"
COMMONS = "https://commons.wikimedia.org/w/api.php"


class WebPicError(Exception):
    """A readable reason a web picture could not be found or used."""


# ---------------------------------------------------------------- licences
def license_label(code: str, version: str = "") -> str:
    c = (code or "").lower()
    if c == "cc0":
        return "CC0 (free for everyone)"
    if c == "pdm":
        return "Public domain"
    if c == "by":
        return f"CC BY {version}".strip()
    return c.upper() or "unknown licence"


def credit_line(creator: str, code: str, version: str = "", source: str = "") -> str:
    """The attribution a CC BY picture needs (put under the post); nothing for CC0 / public domain / Pexels."""
    if (code or "").lower() != "by":
        return ""
    who = ai._clean_line(creator, 80) or "unknown author"
    via = f" via {ai._clean_line(source, 30)}" if source else ""
    return f"Photo: {who} ({license_label(code, version)}){via}"


# ---------------------------------------------------------------- the search
async def _openverse(query: str, n: int) -> list[dict[str, Any]]:
    params = {"q": query, "page_size": str(min(20, max(12, n * 3))), "license": "cc0,pdm,by", "mature": "false", "size": "medium,large"}      # many answers: some hosts (a part of Flickr) refuse automated downloads and are skipped
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": UA, "Accept": "application/json"}) as c:
        r = await c.get(OPENVERSE, params=params)
    if r.status_code == 429:
        raise WebPicError("The free photo search is busy right now. Try again in a minute.")
    if r.status_code != 200:
        raise WebPicError(f"The photo search answered HTTP {r.status_code}.")
    out: list[dict[str, Any]] = []
    for x in r.json().get("results") or []:
        url = str(x.get("url") or "")
        ext = str(x.get("filetype") or url.rsplit(".", 1)[-1]).lower()
        if not url.lower().startswith("https://") or ext in ("svg", "gif"):
            continue
        w, h = int(x.get("width") or 0), int(x.get("height") or 0)
        if w and h and min(w, h) < 600:
            continue
        code, ver = str(x.get("license") or ""), str(x.get("license_version") or "")
        out.append({"title": ai._clean_line(x.get("title"), 80) or "Photo", "url": url, "page": str(x.get("foreign_landing_url") or ""), "width": w, "height": h, "source": "Openverse",
                    "origin": str(x.get("source") or ""), "license": code, "licenseLabel": license_label(code, ver), "credit": credit_line(str(x.get("creator") or ""), code, ver, str(x.get("source") or ""))})
    return out


async def _pexels(query: str, n: int) -> list[dict[str, Any]]:
    if not settings.pexels_api_key:
        return []
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": UA, "Authorization": settings.pexels_api_key}) as c:
        r = await c.get(PEXELS, params={"query": query, "per_page": str(min(20, max(8, n * 2))), "orientation": "portrait"})
    if r.status_code != 200:
        log.warning("Pexels answered HTTP %s", r.status_code)
        return []
    out: list[dict[str, Any]] = []
    for x in r.json().get("photos") or []:
        src = x.get("src") or {}
        url = str(src.get("large2x") or src.get("large") or "")
        if url.startswith("https://"):
            out.append({"title": ai._clean_line(x.get("alt"), 80) or "Photo", "url": url, "page": str(x.get("url") or ""), "width": int(x.get("width") or 0), "height": int(x.get("height") or 0),
                        "source": "Pexels", "origin": "pexels", "license": "pexels", "licenseLabel": "Pexels licence (free to use)",
                        "credit": f"Photo: {ai._clean_line(x.get('photographer'), 60) or 'unknown'} on Pexels"})
    return out


def _licence_of(short_name: str) -> tuple[str, str]:
    """A Wikimedia licence name ('CC BY 4.0', 'Public domain', 'CC0', 'CC BY-SA 3.0' ...) -> (code, version) for the licences a business may use and change, else ('', '')."""
    t = " ".join((short_name or "").lower().split())
    if t.startswith("cc0") or t.startswith("cc-zero"):
        return "cc0", ""
    if t in ("public domain", "pd") or t.startswith("pd-") or t.startswith("pd ") or t.startswith("public domain"):
        return "pdm", ""
    m = re.fullmatch(r"cc[ -]by[ -](\d\.\d)(?: [a-z ]+)?", t)               # 'cc by 4.0' (never 'cc by-sa', 'cc by-nd', 'cc by-nc': those do not match)
    return ("by", m.group(1)) if m else ("", "")


def _plain(html: str, n: int = 80) -> str:
    return ai._clean_line(unescape(re.sub(r"<[^>]+>", " ", html or "")), n)


async def _commons(query: str, n: int) -> list[dict[str, Any]]:
    params = {"action": "query", "format": "json", "generator": "search", "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": "6", "gsrlimit": str(min(20, max(12, n * 3))), "prop": "imageinfo",
              "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1200", "iiextmetadatafilter": "LicenseShortName|Artist"}      # a 1200 px copy (thumburl): the originals can be huge and Wikimedia limits bots on them
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": UA, "Accept": "application/json"}) as c:
        r = await c.get(COMMONS, params=params)
    if r.status_code == 429:
        raise WebPicError("Wikimedia is limiting searches right now. Try again in a minute.")
    if r.status_code != 200:
        raise WebPicError(f"Wikimedia answered HTTP {r.status_code}.")
    pages = ((r.json().get("query") or {}).get("pages") or {}).values()
    out: list[dict[str, Any]] = []
    for pg in sorted(pages, key=lambda x: x.get("index", 0)):
        ii = (pg.get("imageinfo") or [{}])[0]
        md = ii.get("extmetadata") or {}
        code, ver = _licence_of(str((md.get("LicenseShortName") or {}).get("value") or ""))
        url = str(ii.get("thumburl") or ii.get("url") or "")
        w, h = int(ii.get("thumbwidth") or ii.get("width") or 0), int(ii.get("thumbheight") or ii.get("height") or 0)
        if not code or ii.get("mime") not in ("image/jpeg", "image/png", "image/webp") or not url.startswith("https://") or (w and h and min(w, h) < 600):
            continue
        name = str(pg.get("title") or "")
        title = ai._clean_line(re.sub(r"\.\w{3,4}$", "", re.sub(r"^File:", "", name)).replace("_", " "), 80) or "Photo"
        out.append({"title": title, "url": url, "page": "https://commons.wikimedia.org/wiki/" + quote(name.replace(" ", "_")), "width": w, "height": h, "source": "Wikimedia Commons", "origin": "wikimedia",
                    "license": code, "licenseLabel": license_label(code, ver), "credit": credit_line(_plain(str((md.get("Artist") or {}).get("value") or "")), code, ver, "Wikimedia Commons")})
    return out


async def search(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Licensed pictures for these keywords (kept for an hour, so asking again costs nothing). Raises WebPicError when no source can be reached."""
    q = ai._clean_line(query, 120)
    if len(q) < 2:
        raise WebPicError("Give two or three English keywords to search for, for example 'team laptop office'.")
    key = "status:webpics:q:" + hashlib.sha1(q.lower().encode("utf-8")).hexdigest()[:24]
    kept = rds.get(key)
    if kept:
        return list(json.loads(kept))[:limit]
    results = await asyncio.gather(_pexels(q, limit), _commons(q, limit), _openverse(q, limit), return_exceptions=True)
    lists: list[list[dict[str, Any]]] = []
    errors: list[str] = []
    for r in results:
        if isinstance(r, WebPicError):
            errors.append(str(r))
        elif isinstance(r, BaseException):
            log.warning("a web picture search failed: %s", type(r).__name__)
            errors.append("The photo search could not be reached.")
        else:
            lists.append(r)
    hits = [h for group in zip_longest(*lists) for h in group if h is not None]       # one from each source in turn: a host that refuses bots does not take the whole list down with it
    if not hits and errors:
        raise WebPicError(errors[0])
    rds.set(key, json.dumps(hits), ex=CACHE_TTL)
    return hits[:limit]


# ---------------------------------------------------------------- the safe download
async def _get(url: str, *, accept: str) -> tuple[bytes, str, str]:
    """GET with the redirects followed by hand (max 4), every hop checked to be a public host, the body capped. -> (body, content type, final url)."""
    cur = url
    async with httpx.AsyncClient(timeout=httpx.Timeout(15, connect=8), follow_redirects=False, headers={"User-Agent": UA, "Accept": accept}) as c:
        for _ in range(5):
            try:
                await assert_crawlable(cur)
            except UnsafeUrl as e:
                raise WebPicError("That link is not a public web address, so it cannot be used.") from e
            async with c.stream("GET", cur) as r:
                if 300 <= r.status_code < 400 and r.headers.get("location"):
                    cur = urljoin(cur, r.headers["location"])
                    continue
                if r.status_code == 429:
                    raise WebPicError("That site is limiting downloads right now. Try again in a minute.")
                if r.status_code >= 400:
                    raise WebPicError(f"The site answered HTTP {r.status_code}" + (" (it does not allow automated downloads)." if r.status_code in (401, 403, 406) else "."))
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                buf = bytearray()
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_DOWNLOAD:
                        raise WebPicError("That file is larger than 10 MB.")
                return bytes(buf), ctype, cur
    raise WebPicError("That link redirects too many times.")


def og_image(html: str, base: str) -> str:
    """The preview picture a web page declares (og:image / twitter:image), as an absolute http(s) URL, or ''."""
    wanted = ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src")
    found: dict[str, str] = {}
    for tag in re.findall(r"<meta\s[^>]*>", html[:600_000], re.I):
        attrs = {k.lower(): unescape(v1 or v2) for k, v1, v2 in re.findall(r"([\w:-]+)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", tag)}
        name = (attrs.get("property") or attrs.get("name") or "").lower()
        if name in wanted and attrs.get("content") and name not in found:
            found[name] = attrs["content"].strip()
    for name in wanted:
        if name in found:
            url = urljoin(base, found[name])
            if url.lower().startswith(("http://", "https://")):
                return url
    return ""


async def fetch_image(url: str) -> tuple[bytes, int, int]:
    """A picture file or a page (its preview picture) -> (JPEG bytes without metadata, width, height). Raises WebPicError with a sentence the owner can read."""
    body, ctype, final = await _get(url.strip(), accept="image/*,text/html;q=0.8")
    if ctype in ("text/html", "application/xhtml+xml"):
        pic = og_image(body.decode("utf-8", "replace"), final)
        if not pic:
            raise WebPicError("That page has no preview picture. Open the picture itself, copy its address ('Copy image address') and paste that.")
        body, ctype, final = await _get(pic, accept="image/*")
    try:
        media.validate_upload(body, "")
        jpeg, _thumb, w, h = await asyncio.to_thread(media.process_image, body)
    except media.MediaError as e:
        raise WebPicError(f"That is not a usable picture: {e}") from e
    if min(w, h) < MIN_SIDE:
        raise WebPicError(f"That picture is only {w} x {h} px: too small for a full-screen Status (at least {MIN_SIDE} px on the short side).")
    return jpeg, w, h


# ---------------------------------------------------------------- candidates (the same store as AI pictures)
def _limit(tenant_id: str) -> None:
    k = f"status:webpics:rate:{tenant_id}:{int(time.time() // 3600)}"
    n = rds.incr(k)
    rds.expire(k, 7200)
    if n > SEARCHES_PER_HOUR:
        raise eng.StatusError(429, "Too many picture searches this hour. Try again a little later.")


async def find(db: Session, tenant: Tenant, idea_raw: Any, *, query: str = "", url: str = "", count: int = 4, branded: bool = True, template: str = "") -> dict[str, Any]:
    """Pictures for the owner to choose from: from the link they pasted (url), else a licensed search (query). Free: no credits. Each comes back as the finished post (picture + words + logo)."""
    pl = ai.normalize_plan({"idea": idea_raw}, "picture")
    if not pl["idea"]["headline"]:
        raise eng.StatusError(422, "A picture search needs the words of the post (idea.headline) so the owner sees the finished post.")
    _limit(tenant.id)
    count = max(1, min(count, MAX_PER_SEARCH))
    _op, p, _c = studio._context(db, tenant)
    tpl = template or eng.pick_template(pl["idea"], p)
    note = ""
    got: list[tuple[dict[str, Any], bytes]] = []
    try:
        if url.strip():
            jpeg, w, h = await fetch_image(url)
            got.append(({"title": "The picture from your link", "page": url.strip()[:300], "source": "Your link", "license": "", "licenseLabel": "your own responsibility", "credit": "", "width": w, "height": h}, jpeg))
        else:
            async def one(hit: dict[str, Any]) -> tuple[dict[str, Any], bytes] | None:
                try:
                    jpeg, w, h = await fetch_image(hit["url"])
                    return {**hit, "width": w, "height": h}, jpeg
                except WebPicError as e:
                    log.info("a found picture was skipped: %s", e)           # a site that refuses automated downloads is respected: we go on to the next picture
                    return None

            async def collect(q: str, want: int) -> list[tuple[dict[str, Any], bytes]]:
                hits = await search(q, limit=20)
                found: list[tuple[dict[str, Any], bytes]] = []
                for i in range(0, min(len(hits), MAX_TRIES), 3):                # three at a time, until there are enough
                    for r in await asyncio.gather(*[one(h) for h in hits[i:i + 3]]):
                        if r is not None and len(found) < want:
                            found.append(r)
                    if len(found) >= want:
                        break
                return found

            got = await collect(query, count)
            words = query.split()
            if len(got) < min(count, 2) and len(words) >= 2:                   # too few: one broader try with the last (most specific) word dropped
                have = {i["url"] for i, _d in got}
                got += [x for x in await collect(" ".join(words[:-1]), count) if x[0]["url"] not in have][: count - len(got)]
            if len(got) < min(count, 2):
                note = f"Only {len(got)} usable picture(s) were found for '{ai._clean_line(query, 60)}'. Try other keywords."
    except WebPicError as e:
        raise eng.StatusError(422, str(e)) from e
    if not got:
        raise eng.StatusError(404, f"No usable licensed picture was found for '{ai._clean_line(query, 60)}'. Try 2-3 different, simpler English keywords." if not url.strip() else "That picture could not be used.")
    thumbs = await asyncio.gather(*[asyncio.to_thread(studio._card_thumb, tenant, p, pl["idea"], data, branded, tpl) for _info, data in got])
    out: list[dict[str, Any]] = []
    for (info, data), thumb in zip(got, thumbs):
        cid = secrets.token_urlsafe(12)
        rds.set(f"status:cand:{tenant.id}:{cid}", base64.b64encode(data).decode(), ex=studio.CAND_TTL)
        rds.set(f"status:cand:{tenant.id}:{cid}:p", f"web: {info['title']}"[:300], ex=studio.CAND_TTL)
        rds.set(f"status:cand:{tenant.id}:{cid}:credit", str(info.get("credit") or "")[:200], ex=studio.CAND_TTL)
        rds.set(f"status:cand:{tenant.id}:{cid}:thumb", thumb, ex=studio.CAND_TTL)                 # the finished-post preview, for agents that cannot receive it inside the answer (MCP)
        out.append({"id": cid, "title": info["title"], "prompt": "", "thumb": thumb, "credit": info.get("credit") or "", "license": info.get("licenseLabel") or "", "source": info.get("source") or "",
                    "page": info.get("page") or "", "credits": 0})
    return {"candidates": out, "note": note, "template": tpl, "idea": pl["idea"], "ttlMinutes": studio.CAND_TTL // 60}
