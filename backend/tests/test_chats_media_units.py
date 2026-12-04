"""Unit tests (no database, no gateway) for sender names, media/quote parsing, the file allow-list and profile-picture rules of the Chats page."""
from io import BytesIO

import pytest
from fastapi import HTTPException
from PIL import Image

from app import avatars, chatlog, chatsend

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40
JPG = b"\xff\xd8\xff\xe0" + b"0" * 40
MP4 = b"\x00\x00\x00\x18ftypisom" + b"0" * 40
M4A = b"\x00\x00\x00\x18ftypM4A " + b"0" * 40
OGG_OPUS = b"OggS" + b"\x00" * 24 + b"OpusHead" + b"0" * 20
WEBM = b"\x1a\x45\xdf\xa3" + b"0" * 40


# ---------------------------------------------------------------- names, phones, media and quotes in the gateway payload
def test_parse_event_reads_the_nested_contact_name_and_the_member_phone():
    rec = chatlog.parse_event("message.received", {"id": "D4", "chatId": "120363@g.us", "from": "120363@g.us", "author": "98765432109@lid", "senderPhone": "923001234567", "isGroup": True,
                                                   "body": "hello", "type": "text", "contact": {"pushName": "Ali Raza", "name": ""}})
    assert rec and rec["author_name"] == "Ali Raza" and rec["author"] == "98765432109@lid" and rec["author_phone"] == "923001234567"
    # a plain @c.us author needs no gateway lookup: the phone is in the id
    r2 = chatlog.parse_event("message.received", {"id": "D5", "chatId": "120363@g.us", "from": "120363@g.us", "author": "923007654321@c.us", "isGroup": True, "body": "x", "type": "text"})
    assert r2 and r2["author_phone"] == "923007654321" and r2["author_name"] == ""
    # the address-book name wins over the name the person chose
    r3 = chatlog.parse_event("message.received", {"id": "D6", "from": "923001234567@c.us", "body": "x", "type": "text", "contact": {"name": "Sara (office)", "pushName": "sara"}})
    assert r3 and r3["chat_name"] == "Sara (office)"


def test_parse_event_media_and_quote_fields_never_carry_the_file_itself():
    rec = chatlog.parse_event("message.received", {"id": "E5", "from": "923001234567@c.us", "chatId": "923001234567@c.us", "body": "", "type": "document",
                                                   "media": {"mimetype": "application/pdf; x=1", "filename": "price list.pdf", "sizeBytes": 1234, "data": "QUJD" * 1000},
                                                   "quotedMessage": {"id": "true_923001234567@c.us_3EB0AA", "body": "  the old\nquote "}})
    assert rec and rec["media_kind"] == "document" and rec["media_mime"] == "application/pdf" and rec["media_name"] == "price list.pdf" and rec["media_size"] == 1234
    assert rec["quoted_id"] == "3EB0AA" and rec["quoted_body"] == "the old quote"
    assert "QUJD" not in repr(rec)  # the base64 bytes the gateway sends along are dropped on the floor
    v = chatlog.parse_event("message.received", {"id": "E6", "from": "923001234567@c.us", "body": "", "type": "ptt", "hasMedia": True})
    assert v and v["media_kind"] == "voice" and v["media_name"] == ""


@pytest.mark.parametrize("raw,expected", [
    ("3EB0ABCDEF", "3EB0ABCDEF"), ("true_923001234567@c.us_3EB0ABCDEF", "3EB0ABCDEF"), ("false_120363@g.us_3EB0ABCDEF_923001111111@c.us", "3EB0ABCDEF"), ("", ""), ("  A1  ", "A1"),
])
def test_norm_wa_id(raw, expected):
    assert chatlog.norm_wa_id(raw) == expected


def test_phone_of_only_trusts_real_phone_ids():
    assert chatlog.phone_of("923001234567@c.us") == "923001234567"
    assert chatlog.phone_of("98765432109@lid") == ""  # a privacy id is not a phone number
    assert chatlog.phone_of("98765432109@lid", "+92 300 1234567") == "923001234567"
    assert chatlog.phone_of("") == ""


# ---------------------------------------------------------------- what may be sent from the chat window
@pytest.mark.parametrize("name,data,kind,mime", [
    ("photo.png", PNG, "image", "image/png"), ("photo.jpeg", JPG, "image", "image/jpeg"), ("clip.mp4", MP4, "video", "video/mp4"), ("song.m4a", M4A, "audio", "audio/mp4"),
    ("note.ogg", OGG_OPUS, "audio", "audio/ogg"), ("list.pdf", b"%PDF-1.7\n" + b"0" * 30, "document", "application/pdf"),
    ("sheet.xlsx", b"PK\x03\x04" + b"0" * 30, "document", chatsend.DOC_TYPES[".xlsx"]), ("old.doc", b"\xd0\xcf\x11\xe0" + b"0" * 30, "document", "application/msword"),
    ("data.csv", "a,b\n1,2\n".encode(), "document", "text/csv"),
])
def test_classify_accepts_ordinary_files_by_content(name, data, kind, mime):
    assert chatsend.classify(name, data)[:2] == (kind, mime)


@pytest.mark.parametrize("name,data", [
    ("virus.exe", b"MZ\x90\x00" + b"0" * 40),                # a program
    ("photo.png", b"MZ\x90\x00" + b"0" * 40),                # a program renamed to .png: content decides, not the name
    ("page.html", b"<html><script>alert(1)</script>"),       # html
    ("pic.svg", b"<svg onload=alert(1)>"),                   # svg
    ("a.pdf", b"not really a pdf"),                          # wrong content for the extension
    ("macro.docx", b"MZ\x90\x00" + b"0" * 40),               # an exe called .docx
    ("movie.mp4", b"\x00\x00\x00\x18ftypXXXX" + b"0" * 40),  # unknown video brand
    ("bin.csv", b"a,b\x00\x01\x02"),                         # binary pretending to be text
])
def test_classify_refuses_everything_else(name, data):
    with pytest.raises(HTTPException) as e:
        chatsend.classify(name, data)
    assert e.value.status_code in (415, 422)


def test_classify_rejects_empty_and_cleans_the_name():
    with pytest.raises(HTTPException):
        chatsend.classify("x.png", b"")
    assert chatsend.safe_filename("..\\..\\evil/<name>.pdf") == "name.pdf"
    assert chatsend.safe_filename("") == "file"
    long = chatsend.safe_filename("a" * 300 + ".pdf")
    assert len(long) <= 100 and long.endswith(".pdf")


def test_voice_formats_are_recognised_for_conversion():
    assert chatsend.sniff_audio(OGG_OPUS) == "ogg-opus"
    assert chatsend.sniff_audio(b"OggS" + b"0" * 60) == "ogg"
    assert chatsend.sniff_audio(WEBM) == "webm"           # Chrome
    assert chatsend.sniff_audio(M4A) == "mp4"             # Safari
    assert chatsend.sniff_audio(b"ID3\x04" + b"0" * 30) == "mp3"
    assert chatsend.sniff_audio(b"hello world, not audio at all") == ""


def test_files_are_served_inline_only_when_harmless():
    ctype, h = chatsend.serve_headers("image/png", "a.png")
    assert ctype == "image/png" and h["Content-Disposition"].startswith("inline") and h["X-Content-Type-Options"] == "nosniff"
    for risky in ("text/html", "image/svg+xml", "application/javascript", "application/x-msdownload", ""):
        c, hh = chatsend.serve_headers(risky, "x")
        assert c == "application/octet-stream" and hh["Content-Disposition"].startswith("attachment")
    c, hh = chatsend.serve_headers("audio/ogg; codecs=opus", "voice.ogg")
    assert c == "audio/ogg"
    _, hh = chatsend.serve_headers("application/pdf", "نرخ نامہ.pdf")  # a non-English name must not break the (latin-1) header
    hh["Content-Disposition"].encode("latin-1")


# ---------------------------------------------------------------- profile pictures
def test_avatar_host_allow_list_and_shrinking():
    assert avatars.host_ok("https://pps.whatsapp.net/v/t61/x.jpg?stp=dst-jpg")
    for bad in ("http://pps.whatsapp.net/x.jpg", "https://evil.com/x.jpg", "https://pps.whatsapp.net.evil.com/x.jpg", "https://user@pps.whatsapp.net/x",
                "https://pps.whatsapp.net:8443/x", "file:///etc/passwd", "not a url"):
        assert not avatars.host_ok(bad), bad
    buf = BytesIO()
    Image.new("RGB", (640, 640), (10, 120, 60)).save(buf, "PNG")
    small = avatars.shrink(buf.getvalue())
    assert small and small[:3] == b"\xff\xd8\xff" and len(small) < 4000
    assert avatars.shrink(b"definitely not an image") is None
    assert avatars.CHAT_ID_RE.match("923001234567@c.us") and avatars.CHAT_ID_RE.match("120363041234567890@g.us")
    assert not avatars.CHAT_ID_RE.match("../etc@c.us") and not avatars.CHAT_ID_RE.match("x@evil.com")
