"""The ONLY place that talks to OpenWA. Customers never see OpenWA or its admin key.

One pooled httpx client per event loop (keep-alive connections are reused instead of opening a new client for every request)."""
import asyncio
import base64
from typing import Any
import httpx
from pathlib import Path

from .config import settings

DEFAULT_TIMEOUT = 60.0
MEDIA_TIMEOUT = 120.0
MAX_MEDIA_BYTES = 15 * 1024 * 1024   # raw bytes; equals the gateway's MEDIA_DOWNLOAD_MAX_BYTES (it also caps what we send); base64 inflates by a third and its body limit is 25 MB
MEDIA_ENDPOINT = {"image": "send-image", "video": "send-video", "document": "send-document"}


class WAError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _key() -> str:
    p = Path(settings.openwa_key_file)
    if not p.exists():
        raise WAError(503, "WhatsApp gateway key not available yet (gateway still starting)")
    return p.read_text().strip()


_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _get_client() -> httpx.AsyncClient:
    """The shared client of the running event loop (re-created if the loop changed or the client was closed)."""
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(DEFAULT_TIMEOUT, connect=10.0), limits=httpx.Limits(max_connections=50, max_keepalive_connections=20, keepalive_expiry=30.0))
        _client_loop = loop
    return _client


async def close() -> None:
    """Close the pooled client (tests / shutdown)."""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


async def _call(method: str, path: str, body: dict | None = None, timeout: float | None = None) -> Any:
    try:
        r = await _get_client().request(method, f"{settings.openwa_url}/api{path}", json=body, headers={"X-API-Key": _key()}, timeout=timeout or DEFAULT_TIMEOUT)
    except httpx.HTTPError as e:
        raise WAError(503, f"WhatsApp gateway unreachable: {e.__class__.__name__}")
    if r.status_code >= 400:
        raise WAError(r.status_code, r.text[:300])
    try:
        j = r.json() if r.text else {}
    except ValueError:
        return {}
    return j.get("data", j) if isinstance(j, dict) else j


async def create_session(name: str) -> dict:
    return await _call("POST", "/sessions", {"name": name})


async def start_session(sid: str) -> dict:
    try:
        return await _call("POST", f"/sessions/{sid}/start")
    except WAError as e:
        if e.status == 400 and "already started" in str(e).lower():
            return {"alreadyStarted": True}
        raise


async def get_session(sid: str) -> dict:
    return await _call("GET", f"/sessions/{sid}")


async def get_qr(sid: str) -> dict:
    return await _call("GET", f"/sessions/{sid}/qr")


async def delete_session(sid: str) -> None:
    await _call("DELETE", f"/sessions/{sid}")


async def add_webhook(sid: str, events: list[str] | None = None) -> dict:
    """Register our webhook. A NEW session gets every event we handle (incl. `message.sent`: what the owner types on the phone);
    for an existing session the caller registers only the missing event (a second webhook row, so nothing is delivered twice)."""
    return await _call(
        "POST",
        f"/sessions/{sid}/webhooks",
        {"url": settings.internal_webhook_url, "events": events or ["session.status", "message.received", "message.sent"], "secret": settings.openwa_webhook_secret},
    )


# ---- chats and groups (read-only calls; the gateway answers from its own store / WhatsApp)
async def list_chats(sid: str, limit: int = 300) -> list[dict]:
    res = await _call("GET", f"/sessions/{sid}/chats?limit={int(limit)}&offset=0")
    if isinstance(res, dict):
        res = res.get("chats") or res.get("items") or res.get("data") or []
    return [c for c in res if isinstance(c, dict)] if isinstance(res, list) else []


async def list_groups(sid: str) -> list[dict]:
    res = await _call("GET", f"/sessions/{sid}/groups")
    if isinstance(res, dict):
        res = res.get("groups") or res.get("items") or res.get("data") or []
    return [g for g in res if isinstance(g, dict)] if isinstance(res, list) else []


async def get_group(sid: str, group_id: str) -> dict:
    res = await _call("GET", f"/sessions/{sid}/groups/{group_id}")
    return res if isinstance(res, dict) else {}


async def list_messages(sid: str, chat_id: str, limit: int = 30) -> list[dict]:
    """The gateway's STORED history of one chat (newest first); it only knows what the session saw while it was running."""
    from urllib.parse import quote

    res = await _call("GET", f"/sessions/{sid}/messages?chatId={quote(chat_id, safe='')}&limit={int(limit)}&inlineMedia=false")
    if isinstance(res, dict):
        res = res.get("messages") or res.get("items") or res.get("data") or []
    return [m for m in res if isinstance(m, dict)] if isinstance(res, list) else []


async def list_contacts(sid: str, limit: int = 1000, offset: int = 0) -> list[dict]:
    """The number's address book: [{id, name, pushName, number, ...}]."""
    res = await _call("GET", f"/sessions/{sid}/contacts?limit={int(limit)}&offset={int(offset)}", timeout=90)
    if isinstance(res, dict):
        res = res.get("contacts") or res.get("items") or res.get("data") or []
    return [c for c in res if isinstance(c, dict)] if isinstance(res, list) else []


async def check_number(sid: str, digits: str) -> dict:
    return await _call("GET", f"/sessions/{sid}/contacts/check/{digits}")


async def request_pairing_code(sid: str, phone: str) -> dict:
    """The 8-character code the user types into WhatsApp (Linked devices > Link with phone number) instead of scanning a QR picture."""
    return await _call("POST", f"/sessions/{sid}/pairing-code", {"phoneNumber": phone})


async def send_text(sid: str, chat_id: str, text: str, link_preview: dict[str, str] | None = None, quoted_id: str = "") -> dict:
    """link_preview = {"url", "title", "description"?}: asks WhatsApp to render a preview card for that link in the text.
    quoted_id = the raw id of a message of that chat to reply to (WhatsApp's 'reply' bubble)."""
    body: dict[str, Any] = {"chatId": chat_id, "text": text}
    if link_preview and link_preview.get("url") and link_preview.get("title"):
        body["linkPreview"] = True
        body["customLinkPreview"] = {k: v[:256 if k == "title" else 1024] for k, v in link_preview.items() if v}
    if quoted_id:
        body["quotedMessageId"] = quoted_id
    return await _call("POST", f"/sessions/{sid}/messages/send-text", body)


async def send_media(sid: str, chat_id: str, kind: str, *, data: bytes, mimetype: str, filename: str = "", caption: str = "", quoted_id: str = "") -> dict:
    """One image / video / document message (with an optional caption of at most 1024 characters). The file travels as base64 read from our
    own storage, so the gateway never fetches a URL on our behalf (no SSRF surface, nothing publicly hosted)."""
    if kind not in MEDIA_ENDPOINT:
        raise WAError(422, f"unsupported media kind {kind}")
    if len(data) > MAX_MEDIA_BYTES:
        raise WAError(413, "The file is too large to send")
    body: dict[str, Any] = {"chatId": chat_id, "base64": base64.b64encode(data).decode(), "mimetype": mimetype}
    if caption:
        body["caption"] = caption[:1024]
    if kind == "document":
        body["filename"] = (filename or "document.pdf")[:255]
    if quoted_id:
        body["quotedMessageId"] = quoted_id
    return await _call("POST", f"/sessions/{sid}/messages/{MEDIA_ENDPOINT[kind]}", body, timeout=MEDIA_TIMEOUT)


async def conversion_available(sid: str) -> bool:
    """Is server-side audio conversion switched on (MEDIA_CONVERSION_ENABLED) and ffmpeg runnable?"""
    try:
        res = await _call("GET", f"/sessions/{sid}/media/convert", timeout=10)
    except WAError:
        return False
    return bool(isinstance(res, dict) and res.get("available"))


async def convert_voice(sid: str, data: bytes) -> tuple[bytes, str]:
    """Any browser/phone audio recording -> Ogg/Opus, the only format WhatsApp plays as a voice note (Baileys does not transcode)."""
    res = await _call("POST", f"/sessions/{sid}/media/convert/voice", {"base64": base64.b64encode(data).decode()}, timeout=MEDIA_TIMEOUT)
    b64 = res.get("base64") if isinstance(res, dict) else None
    if not isinstance(b64, str) or not b64:
        raise WAError(502, "The gateway returned no converted audio")
    return base64.b64decode(b64), str(res.get("mimetype") or "audio/ogg; codecs=opus")


async def send_audio(sid: str, chat_id: str, *, data: bytes, mimetype: str = "audio/ogg; codecs=opus", ptt: bool = True, quoted_id: str = "") -> dict:
    """A voice note (ptt=True: mic bubble with a waveform) or a plain audio file. `data` must already be Ogg/Opus for a voice note."""
    if len(data) > MAX_MEDIA_BYTES:
        raise WAError(413, "The recording is too large to send")
    body: dict[str, Any] = {"chatId": chat_id, "base64": base64.b64encode(data).decode(), "mimetype": mimetype, "ptt": ptt}
    if quoted_id:
        body["quotedMessageId"] = quoted_id
    return await _call("POST", f"/sessions/{sid}/messages/send-audio", body, timeout=MEDIA_TIMEOUT)


async def get_media(sid: str, chat_id: str, wa_id: str, max_bytes: int = MAX_MEDIA_BYTES) -> tuple[bytes, str, str]:
    """The stored file of one message -> (bytes, content-type, filename). 404 when the gateway kept nothing (download switched off, too big, expired)."""
    from urllib.parse import quote

    try:
        r = await _get_client().get(f"{settings.openwa_url}/api/sessions/{sid}/messages/{quote(chat_id, safe='')}/{quote(wa_id, safe='')}/media", headers={"X-API-Key": _key()}, timeout=MEDIA_TIMEOUT)
    except httpx.HTTPError as e:
        raise WAError(503, f"WhatsApp gateway unreachable: {e.__class__.__name__}")
    if r.status_code >= 400:
        raise WAError(r.status_code, r.text[:200])
    if len(r.content) > max_bytes:
        raise WAError(413, "The file is too large to show here")
    cd = r.headers.get("content-disposition", "")
    name = ""
    if "filename=" in cd:
        name = cd.split("filename=", 1)[1].split(";")[0].strip().strip('"')
    return r.content, (r.headers.get("content-type") or "application/octet-stream").split(";")[0].strip().lower(), name


async def profile_picture(sid: str, jid: str, *, group: bool = False) -> str | None:
    """The expiring pps.whatsapp.net URL of a person's / group's picture, or None when there is none or it is hidden. 503 = WhatsApp rate-limited or did not answer."""
    from urllib.parse import quote

    path = f"/sessions/{sid}/groups/{quote(jid, safe='')}/picture" if group else f"/sessions/{sid}/contacts/{quote(jid, safe='')}/profile-picture"
    res = await _call("GET", path, timeout=20)
    url = res.get("url") if isinstance(res, dict) else None
    return url if isinstance(url, str) and url.startswith("https://") else None


# ---- WhatsApp Status (24-hour stories). OpenWA: POST /sessions/:id/status/send-text | send-image, DELETE /sessions/:id/status/:statusId.
# The Baileys engine posts to EXACTLY the `recipients` list (jids, at most 256) and refuses a post without one.
async def send_status_text(sid: str, text: str, *, background_color: str = "", recipients: list[str] | None = None) -> dict:
    body: dict[str, Any] = {"text": text[:4096]}
    if background_color:
        body["backgroundColor"] = background_color
    if recipients:
        body["recipients"] = recipients[:256]
    return await _call("POST", f"/sessions/{sid}/status/send-text", body)


async def send_status_image(sid: str, data: bytes, *, caption: str = "", mimetype: str = "image/png", recipients: list[str] | None = None) -> dict:
    if len(data) > MAX_MEDIA_BYTES:
        raise WAError(413, "The picture is too large to post")
    body: dict[str, Any] = {"image": {"base64": base64.b64encode(data).decode(), "mimetype": mimetype}}
    if caption:
        body["caption"] = caption[:1024]
    if recipients:
        body["recipients"] = recipients[:256]
    return await _call("POST", f"/sessions/{sid}/status/send-image", body, timeout=MEDIA_TIMEOUT)


async def send_status_video(sid: str, data: bytes, *, caption: str = "", mimetype: str = "video/mp4", recipients: list[str] | None = None) -> dict:
    """A short video as a Status (OpenWA: POST /sessions/:id/status/send-video, the same body as send-image with ``video``). WhatsApp takes about 30 s and 16 MB."""
    if len(data) > MAX_MEDIA_BYTES:
        raise WAError(413, "The video is too large to post")
    body: dict[str, Any] = {"video": {"base64": base64.b64encode(data).decode(), "mimetype": mimetype}}
    if caption:
        body["caption"] = caption[:1024]
    if recipients:
        body["recipients"] = recipients[:256]
    return await _call("POST", f"/sessions/{sid}/status/send-video", body, timeout=MEDIA_TIMEOUT * 2)


async def delete_status(sid: str, status_id: str) -> None:
    await _call("DELETE", f"/sessions/{sid}/status/{status_id}")


async def list_sessions() -> list[dict]:
    """All sessions on the gateway node: [{id, name, status, ...}]."""
    res = await _call("GET", "/sessions")
    if isinstance(res, dict):
        res = res.get("items") or res.get("sessions") or res.get("data") or []
    return res if isinstance(res, list) else []


async def stop_session(sid: str) -> None:
    """Stop the engine but keep the linked credentials (the customer can press 'Restart' later)."""
    await _call("POST", f"/sessions/{sid}/stop")


async def health() -> dict:
    """Gateway readiness (+ memory figures when the gateway reports them). Raises WAError when unreachable."""
    try:
        r = await _get_client().get(f"{settings.openwa_url}/api/health/ready", timeout=5)
    except httpx.HTTPError as e:
        raise WAError(503, f"gateway unreachable: {e.__class__.__name__}")
    if r.status_code >= 400:
        raise WAError(r.status_code, "gateway not ready")
    try:
        return r.json() if r.text else {}
    except ValueError:
        return {}
