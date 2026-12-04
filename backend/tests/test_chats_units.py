"""Unit tests (no database, no gateway) for the Chats & groups helpers and the group-send rules."""
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from app import chatlog, groupsend as gs
from app.config import settings


# ---------------------------------------------------------------- chat kind and event parsing
@pytest.mark.parametrize("chat_id,declared,is_group,expected", [
    ("923001234567@c.us", "", None, "individual"),
    ("120363041234567890@g.us", "", None, "group"),
    ("923001234567@c.us", "group", None, "group"),
    ("1234@lid", "", False, "individual"),
    ("status@broadcast", "", None, "skip"),
    ("120363@newsletter", "", None, "skip"),
    ("923001234567@c.us", "status", None, "skip"),
    ("120363041234567890@g.us", "channel", None, "skip"),
])
def test_kind_of(chat_id, declared, is_group, expected):
    assert chatlog.kind_of(chat_id, declared, is_group) == expected


def test_to_datetime_accepts_seconds_and_milliseconds_and_rejects_nonsense():
    a = chatlog.to_datetime(1_700_000_000)
    b = chatlog.to_datetime(1_700_000_000_000)
    assert a == b and a.year == 2023
    now = datetime.now(timezone.utc)
    for bad in (None, "x", 5, -1, 9_999_999_999_999_999):
        assert abs((chatlog.to_datetime(bad) - now).total_seconds()) < 5


def test_media_and_preview_text():
    assert chatlog.media_of("image") == "image"
    assert chatlog.media_of("ptt") == "voice"
    assert chatlog.media_of("text") is None
    assert chatlog.media_of("text", True) == "media"
    assert chatlog.preview_text("  hello \n world ", None) == "hello world"
    assert chatlog.preview_text("", "image") == "[photo]"
    assert chatlog.preview_text("", None) == ""
    assert len(chatlog.preview_text("x" * 900, None)) == 300


def test_parse_event_group_message_keeps_the_author():
    rec = chatlog.parse_event("message.received", {"id": "A1", "chatId": "120363@g.us", "from": "120363@g.us", "author": "923001234567@c.us", "isGroup": True,
                                                   "fromMe": False, "body": "salam", "type": "text", "timestamp": 1_700_000_000, "chatName": "Ali"})
    assert rec and rec["kind"] == "group" and rec["direction"] == "in" and rec["author"] == "923001234567@c.us" and rec["author_name"] == "Ali"
    assert rec["chat_name"] == ""  # the push name is the member's, never the group's subject


def test_parse_event_phone_typed_message_is_outgoing_and_filed_under_the_recipient():
    rec = chatlog.parse_event("message.sent", {"id": "B2", "from": "923009999999@c.us", "to": "923001234567@c.us", "body": "ok", "type": "text", "timestamp": 1_700_000_001})
    assert rec and rec["direction"] == "out" and rec["chat_id"] == "923001234567@c.us" and rec["kind"] == "individual" and rec["author"] == ""


def test_parse_event_individual_incoming_names_the_chat():
    rec = chatlog.parse_event("message.received", {"id": "C3", "from": "923001234567@c.us", "chatId": "923001234567@c.us", "body": "hi", "type": "text", "chatName": "Sara"})
    assert rec and rec["chat_name"] == "Sara" and rec["direction"] == "in"


@pytest.mark.parametrize("data", [
    {"chatId": "status@broadcast", "body": "story", "type": "text"},
    {"chatId": "120363@newsletter", "body": "news", "type": "text"},
    {"chatId": "923001234567@c.us", "isStatusBroadcast": True, "body": "x"},
    {"chatId": "923001234567@c.us", "body": "", "type": "text"},   # nothing to show
    {"body": "no chat id at all"},
])
def test_parse_event_ignores_non_conversations(data):
    assert chatlog.parse_event("message.received", data) is None


def test_parse_event_media_without_body_is_kept_as_a_placeholder():
    rec = chatlog.parse_event("message.received", {"chatId": "923001234567@c.us", "type": "image", "body": ""})
    assert rec and rec["media_kind"] == "image" and rec["body"] == ""


def test_parse_event_never_trusts_non_text_fields():
    rec = chatlog.parse_event("message.received", {"chatId": "923001234567@c.us", "body": {"x": 1}, "text": ["a"], "type": "text"})
    assert rec is None  # a dict/list body is dropped, and there is no media: nothing to store


# ---------------------------------------------------------------- group-send rules
def test_clean_gaps_applies_the_floor_and_order():
    lo, hi = gs.clean_gaps(None, None)
    assert (lo, hi) == (45, 120)
    assert gs.clean_gaps(5, 10)[0] >= settings.group_send_gap_min_floor
    lo, hi = gs.clean_gaps(60, 30)
    assert hi >= lo == 60
    with pytest.raises(HTTPException):
        gs.clean_gaps(60, 5000)


def test_next_gap_stays_inside_the_window():
    for _ in range(50):
        assert 45 <= gs.next_gap(45, 120) <= 120
    assert gs.next_gap(10, 10, rnd=lambda a, b: a) == 10.0


def test_next_utc_midnight_is_tomorrow_shortly_after_midnight():
    n = gs.next_utc_midnight(datetime(2026, 11, 22, 23, 50, tzinfo=timezone.utc))
    assert (n.year, n.month, n.day, n.hour, n.minute) == (2026, 11, 23, 0, 5)


def test_estimate_minutes():
    assert gs.estimate_minutes(1, 45, 120) == 0
    assert gs.estimate_minutes(5, 60, 120) == 6   # 4 gaps of 90 s
    assert gs.estimate_minutes(0, 45, 120) == 0


def test_check_text_rules():
    assert gs.check_text("  hello  ", False) == "hello"
    with pytest.raises(HTTPException):
        gs.check_text("   ", False)
    assert gs.check_text("", True) == ""   # a picture alone is fine
    with pytest.raises(HTTPException):
        gs.check_text("x" * 1025, True)    # caption limit
    assert len(gs.check_text("x" * 4096, False)) == 4096
    with pytest.raises(HTTPException):
        gs.check_text("x" * 4097, False)
