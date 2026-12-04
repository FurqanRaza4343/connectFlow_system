"""Sending from the Chats page: what kind of file is this, is it allowed, and what do we keep of it.

The file's real type is decided from its first bytes ("magic numbers") and an extension allow-list, never from the browser's claimed type:
a renamed program must not go out through our number. Only ordinary pictures, short videos, audio, PDFs, Office documents and plain text are accepted."""
import base64
import io
import re
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException
from PIL import Image

from .deps import rds

IMAGE_MAX_SIDE = 800
OUT_TTL_S = 3 * 86400
OUT_MAX_VOICE = 1_500_000

DOC_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".txt": "text/plain",
    ".csv": "text/csv",
}
OOXML = {".docx", ".xlsx", ".pptx"}
OLE = {".doc", ".xls", ".ppt"}
VIDEO_BRANDS = {b"isom", b"iso2", b"mp41", b"mp42", b"avc1", b"M4V ", b"qt  ", b"3gp4", b"3gp5", b"dash"}
AUDIO_BRANDS = {b"M4A ", b"M4B ", b"mp42", b"isom"}


def safe_filename(name: str, default: str = "file") -> str:
    """The name shown to the recipient: no path, no control characters, at most 100 characters."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", base).strip(" .")
    if len(base) > 100:
        stem, dot, ext = base.rpartition(".")
        base = (stem[: 100 - len(ext) - 1] + "." + ext) if dot and len(ext) <= 8 else base[:100]
    return base or default


def _ext(name: str) -> str:
    return ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""


def sniff_audio(data: bytes) -> str:
    """'ogg-opus' | 'ogg' | 'webm' | 'mp4' | 'mp3' | 'wav' | '' (not audio we know)."""
    h = data[:64]
    if h[:4] == b"OggS":
        return "ogg-opus" if b"OpusHead" in data[:256] else "ogg"
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if h[4:8] == b"ftyp":
        return "mp4"
    if h[:3] == b"ID3" or h[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    if h[:4] == b"RIFF" and h[8:12] == b"WAVE":
        return "wav"
    return ""


def classify(filename: str, data: bytes) -> tuple[str, str, str]:
    """-> (kind, mimetype, clean filename) with kind in image | video | audio | document. Raises 415 for anything not on the allow-list."""
    if not data:
        raise HTTPException(422, "The file is empty")
    name = safe_filename(filename)
    ext = _ext(name)
    h = data[:16]
    if h[:8] == b"\x89PNG\r\n\x1a\n":
        return "image", "image/png", name
    if h[:3] == b"\xff\xd8\xff":
        return "image", "image/jpeg", name
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return "image", "image/webp", name
    if h[4:8] == b"ftyp":
        brand = data[8:12]
        if brand in AUDIO_BRANDS and ext in (".m4a", ".m4b"):
            return "audio", "audio/mp4", name
        if brand in VIDEO_BRANDS and ext in (".mp4", ".m4v", ".mov", ".3gp"):
            return "video", "video/mp4", name
        raise HTTPException(415, "This video format is not supported. Use an MP4 (H.264) video.")
    a = sniff_audio(data)
    if a in ("ogg", "ogg-opus"):
        return "audio", "audio/ogg", name
    if a == "mp3":
        return "audio", "audio/mpeg", name
    if a == "wav":
        return "audio", "audio/wav", name
    if h[:5] == b"%PDF-" and ext == ".pdf":
        return "document", "application/pdf", name
    if h[:4] == b"PK\x03\x04" and ext in OOXML:
        return "document", DOC_TYPES[ext], name
    if h[:4] == b"\xd0\xcf\x11\xe0" and ext in OLE:
        return "document", DOC_TYPES[ext], name
    if ext in (".txt", ".csv") and b"\x00" not in data[:65536]:
        try:
            data[:65536].decode("utf-8")
            return "document", DOC_TYPES[ext], name
        except UnicodeDecodeError:
            pass
    raise HTTPException(415, "This kind of file cannot be sent. Allowed: pictures (JPG, PNG, WebP), MP4 videos, audio, PDF, Word, Excel, PowerPoint, TXT and CSV.")


# ---------------------------------------------------------------- a small local copy of what WE sent (the gateway keeps no bytes of a send)
def _okey(row_id: str) -> str:
    return f"chatout:{row_id}"


def shrink_image(data: bytes) -> bytes | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > 40_000_000:
                return None
            im = im.convert("RGB")
            im.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=78, optimize=True)
            return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def keep_sent(row_id: str, kind: str, mimetype: str, data: bytes) -> None:
    """Remember a picture (shrunk) or a short voice note we just sent, for 3 days, so the thread can show it. Never raises."""
    try:
        if kind == "image":
            small = shrink_image(data)
            if small:
                rds.set(_okey(row_id), "image/jpeg|" + base64.b64encode(small).decode(), ex=OUT_TTL_S)
        elif kind == "voice" and len(data) <= OUT_MAX_VOICE:
            rds.set(_okey(row_id), mimetype.split(";")[0] + "|" + base64.b64encode(data).decode(), ex=OUT_TTL_S)
    except Exception:  # noqa: BLE001
        pass


def get_sent(row_id: str) -> tuple[bytes, str] | None:
    try:
        v = rds.get(_okey(row_id))
    except Exception:  # noqa: BLE001
        return None
    if not v or "|" not in v:
        return None
    mime, b64 = v.split("|", 1)
    return base64.b64decode(b64), mime


# ---------------------------------------------------------------- serving a file back to the browser
INLINE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif", "audio/ogg", "audio/mpeg", "audio/mp4", "audio/wav", "audio/webm", "audio/aac", "audio/x-m4a", "video/mp4", "video/webm", "video/quicktime", "application/pdf"}


def serve_headers(mime: str, filename: str) -> tuple[str, dict[str, Any]]:
    """(content-type, headers): only known-harmless types open in the page, everything else downloads. Never HTML/SVG/script."""
    m = (mime or "").split(";")[0].strip().lower()
    inline = m in INLINE_TYPES
    ctype = m if inline else "application/octet-stream"
    fn = safe_filename(filename, "file").replace('"', "")
    ascii_fn = fn.encode("ascii", "ignore").decode().strip() or "file"  # headers are latin-1: a non-English name travels percent-encoded (RFC 5987)
    disp = ("inline" if inline else "attachment") + f'; filename="{ascii_fn}"; filename*=UTF-8\'\'{quote(fn)}'
    return ctype, {"Content-Disposition": disp, "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'", "Cache-Control": "private, max-age=3600"}
