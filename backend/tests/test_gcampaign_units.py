"""Group campaigns: the schedule maths, the post rotation and the validation of what the owner typed (no database, no network)."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import gcampaign as gc

UTC = timezone.utc
ALL = list(range(7))


def at(y, m, d, h=0, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=UTC)


# ---------------------------------------------------------------- time of day, days
def test_parse_time_accepts_hh_mm_and_refuses_the_rest():
    assert gc.parse_time("10:00") == (10, 0)
    assert gc.parse_time("9:05") == (9, 5)
    assert gc.parse_time(" 23:59 ") == (23, 59)
    for bad in ("", "24:00", "10", "10:60", "ten", "10:0", "-1:00"):
        with pytest.raises(HTTPException) as e:
            gc.parse_time(bad)
        assert e.value.status_code == 422


def test_clean_days_sorts_dedupes_and_needs_one_day():
    assert gc.clean_days([4, 0, 0, 2]) == [0, 2, 4]
    assert gc.clean_days(None) == ALL
    assert gc.clean_days([9, -1, 3]) == [3]            # impossible weekdays are dropped
    with pytest.raises(HTTPException):
        gc.clean_days([])
    with pytest.raises(HTTPException):
        gc.clean_days([7])


# ---------------------------------------------------------------- next_occurrence
def test_next_occurrence_is_today_when_the_time_has_not_passed_else_tomorrow():
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", ALL, "UTC", None, None) == at(2026, 12, 3, 10, 0)
    assert gc.next_occurrence(at(2026, 12, 3, 10, 0), "10:00", ALL, "UTC", None, None) == at(2026, 12, 4, 10, 0)      # strictly after
    assert gc.next_occurrence(at(2026, 12, 3, 23, 59), "10:00", ALL, "UTC", None, None) == at(2026, 12, 4, 10, 0)


def test_next_occurrence_uses_the_workspace_time_zone():
    # 10:00 in Karachi (UTC+5) is 05:00 UTC
    assert gc.next_occurrence(at(2026, 12, 3, 0, 0), "10:00", ALL, "Asia/Karachi", None, None) == at(2026, 12, 3, 5, 0)
    # at 06:00 UTC it is already 11:00 in Karachi, so the next 10:00 is tomorrow
    assert gc.next_occurrence(at(2026, 12, 3, 6, 0), "10:00", ALL, "Asia/Karachi", None, None) == at(2026, 12, 4, 5, 0)


def test_next_occurrence_follows_the_weekdays():
    # 2026-12-03 is a Thursday (weekday 3)
    assert date(2026, 12, 3).weekday() == 3
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", [0, 2, 4], "UTC", None, None) == at(2026, 12, 4, 10, 0)    # Friday
    assert gc.next_occurrence(at(2026, 12, 4, 11, 0), "10:00", [0, 2, 4], "UTC", None, None) == at(2026, 12, 7, 10, 0)    # Monday
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", [3], "UTC", None, None) == at(2026, 12, 3, 10, 0)


def test_next_occurrence_respects_start_and_end_dates():
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", ALL, "UTC", date(2026, 12, 10), None) == at(2026, 12, 10, 10, 0)
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", ALL, "UTC", None, date(2026, 12, 3)) == at(2026, 12, 3, 10, 0)
    assert gc.next_occurrence(at(2026, 12, 3, 11, 0), "10:00", ALL, "UTC", None, date(2026, 12, 3)) is None             # the end date has passed
    assert gc.next_occurrence(at(2026, 12, 3, 8, 0), "10:00", [0], "UTC", None, date(2026, 12, 5)) is None             # no Monday before the end


def test_next_occurrence_end_date_is_in_the_workspace_time_zone():
    # the last day (4 Dec) at 10:00 Karachi = 05:00 UTC still runs; the day after does not
    assert gc.next_occurrence(at(2026, 12, 4, 0, 0), "10:00", ALL, "Asia/Karachi", None, date(2026, 12, 4)) == at(2026, 12, 4, 5, 0)
    assert gc.next_occurrence(at(2026, 12, 4, 6, 0), "10:00", ALL, "Asia/Karachi", None, date(2026, 12, 4)) is None


def test_next_occurrence_never_loops_forever_and_survives_a_bad_zone():
    assert gc.next_occurrence(at(2026, 12, 3), "10:00", [0], "UTC", None, date(2999, 1, 1)) is not None
    assert gc.zone_of("Not/AZone").key == "UTC"
    assert gc.next_occurrence(at(2026, 12, 3, 8), "10:00", ALL, "Not/AZone", None, None) == at(2026, 12, 3, 10, 0)


def test_next_occurrence_across_a_daylight_saving_change_keeps_the_wall_clock_time():
    # New York leaves summer time on 2026-11-01: 10:00 stays 10:00 on the clock (14:00 UTC before, 15:00 UTC after)
    a = gc.next_occurrence(at(2026, 10, 31, 16, 0), "10:00", ALL, "America/New_York", None, None)
    b = gc.next_occurrence(a, "10:00", ALL, "America/New_York", None, None)
    assert a == at(2026, 11, 1, 15, 0)
    assert b == at(2026, 11, 2, 15, 0)


def test_check_zone_accepts_real_zones_and_refuses_the_rest():
    for ok in ("Asia/Karachi", "UTC", " Europe/London ", "America/New_York"):
        assert gc.check_zone(ok) == ok.strip()
    for bad in ("", "  ", "Karachi", "Not/AZone", "../etc/passwd", "Asia/Karachi\n/x", "x" * 80):
        with pytest.raises(HTTPException) as e:
            gc.check_zone(bad)
        assert e.value.status_code == 422


def test_the_same_clock_time_means_different_moments_in_different_zones():
    # the owner in Pakistan who forgets to change UTC: "13:00" is 18:00 on their clock
    morning = at(2026, 12, 3, 7, 0)                                                   # 12:00 in Karachi
    utc = gc.next_occurrence(morning, "13:00", ALL, "UTC", None, None)
    pk = gc.next_occurrence(morning, "13:00", ALL, "Asia/Karachi", None, None)
    assert pk == at(2026, 12, 3, 8, 0) and utc == at(2026, 12, 3, 13, 0) and utc - pk == timedelta(hours=5)
    late = at(2026, 12, 3, 8, 48)                                                     # 13:48 in Karachi: today's 13:00 there has passed, the UTC one has not
    assert gc.next_occurrence(late, "13:00", ALL, "Asia/Karachi", None, None) == at(2026, 12, 4, 8, 0)
    assert gc.next_occurrence(late, "13:00", ALL, "UTC", None, None) == at(2026, 12, 3, 13, 0)


# ---------------------------------------------------------------- rotation
def test_slot_index_repeats_or_runs_out():
    assert [gc.slot_index(3, i, True) for i in range(7)] == [0, 1, 2, 0, 1, 2, 0]
    assert [gc.slot_index(3, i, False) for i in range(5)] == [0, 1, 2, None, None]
    assert gc.slot_index(0, 0, True) is None
    assert gc.slot_index(1, 41, True) == 0                      # one picture every day


def test_upcoming_lists_the_posts_in_order_with_their_times():
    ups = gc.upcoming(3, 1, True, "10:00", ALL, "UTC", None, None, None, at(2026, 12, 3, 8), 5)
    assert [u["post"] for u in ups] == [1, 2, 0, 1, 2]
    assert [u["at"] for u in ups][0] == at(2026, 12, 3, 10).isoformat()
    assert [u["at"] for u in ups][1] == at(2026, 12, 4, 10).isoformat()


def test_upcoming_stops_when_the_posts_are_used_up_or_the_dates_end():
    ups = gc.upcoming(2, 0, False, "10:00", ALL, "UTC", None, None, None, at(2026, 12, 3, 8), 10)
    assert [u["post"] for u in ups] == [0, 1]                    # a campaign that does not repeat ends after the last post
    ups = gc.upcoming(5, 0, True, "10:00", ALL, "UTC", None, date(2026, 12, 5), None, at(2026, 12, 3, 8), 10)
    assert len(ups) == 3                                         # 3, 4 and 5 December
    assert gc.upcoming(5, 0, True, "10:00", ALL, "UTC", None, date(2026, 12, 1), None, at(2026, 12, 3, 8), 10) == []


def test_upcoming_starts_from_the_stored_next_run_when_given():
    first = at(2026, 12, 7, 10)
    ups = gc.upcoming(2, 0, True, "10:00", [0], "UTC", None, None, first, at(2026, 12, 3, 8), 3)
    assert [u["at"] for u in ups] == [first.isoformat(), (first + timedelta(days=7)).isoformat(), (first + timedelta(days=14)).isoformat()]


# ---------------------------------------------------------------- limits
def test_max_targets_fits_one_run_in_one_day():
    n = gc.max_targets()
    assert 1 <= n <= gc.MAX_TARGETS_HARD


# ---------------------------------------------------------------- targets: people typed by number
class _Q:
    def __init__(self, rows=None):
        self._rows = rows or []

    def filter(self, *_a, **_k):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """Just enough of a Session for clean_targets: no chat is known."""

    def query(self, *_a, **_k):
        return _Q()


def _targets(*items):
    return [SimpleNamespace(chatId=c, phone=p, name=n) for c, p, n in items]


TENANT = SimpleNamespace(id="t1")
INST = SimpleNamespace(id="i1", phone="+92 300 0000000")


def test_a_typed_phone_number_becomes_a_person_target_with_the_name():
    out = gc.clean_targets(_Db(), TENANT, INST, _targets(("", "0301 2345678", "Ali Raza")), "PK")  # type: ignore[arg-type]
    assert out == [{"chatId": "923012345678@c.us", "name": "Ali Raza", "kind": "individual"}]


def test_a_person_without_a_name_gets_the_number_as_name_and_duplicates_are_dropped():
    out = gc.clean_targets(_Db(), TENANT, INST, _targets(("", "+92 301 2345678", ""), ("", "03012345678", "Again")), "PK")  # type: ignore[arg-type]
    assert out == [{"chatId": "923012345678@c.us", "name": "+923012345678", "kind": "individual"}]


def test_an_existing_person_chat_id_is_accepted_as_it_is():
    out = gc.clean_targets(_Db(), TENANT, INST, _targets(("923011112222@c.us", "", "Sara")), "PK")  # type: ignore[arg-type]
    assert out[0]["chatId"] == "923011112222@c.us" and out[0]["kind"] == "individual"


def test_bad_numbers_the_own_number_empty_lists_and_unknown_groups_are_refused():
    for bad in ("abc", "123", "+92 300", "9" * 20):
        with pytest.raises(HTTPException) as e:
            gc.clean_targets(_Db(), TENANT, INST, _targets(("", bad, "x")), "PK")  # type: ignore[arg-type]
        assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        gc.clean_targets(_Db(), TENANT, INST, _targets(("", "+92 300 0000000", "me")), "PK")  # type: ignore[arg-type]
    assert "sending from" in e.value.detail
    with pytest.raises(HTTPException):
        gc.clean_targets(_Db(), TENANT, INST, [], "PK")  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        gc.clean_targets(_Db(), TENANT, INST, _targets(("120363000000000000@g.us", "", "G")), "PK")  # type: ignore[arg-type]
    assert "not in this number" in e.value.detail


def test_too_many_targets_are_refused_with_the_daily_cap_explained():
    many = _targets(*[("", f"+9230112{i:05d}", f"p{i}") for i in range(gc.max_targets() + 1)])
    with pytest.raises(HTTPException) as e:
        gc.clean_targets(_Db(), TENANT, INST, many, "PK")  # type: ignore[arg-type]
    assert e.value.status_code == 422 and "At most" in e.value.detail


# ---------------------------------------------------------------- posts
def test_posts_need_text_or_a_picture_and_respect_the_caption_limit():
    P = lambda text="", asset=None: SimpleNamespace(text=text, assetId=asset)  # noqa: E731
    out = gc.clean_posts(_Db(), "t1", [P("  Hello  ")])  # type: ignore[arg-type]
    assert out == [{"text": "Hello", "assetId": None}]
    with pytest.raises(HTTPException):
        gc.clean_posts(_Db(), "t1", [])  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        gc.clean_posts(_Db(), "t1", [P("ok"), P("   ")])  # type: ignore[arg-type]
    assert "Post 2 is empty" in e.value.detail
    with pytest.raises(HTTPException):
        gc.clean_posts(_Db(), "t1", [P("x" * 4097)])  # type: ignore[arg-type]
    with pytest.raises(HTTPException):
        gc.clean_posts(_Db(), "t1", [P("x")] * (gc.MAX_POSTS + 1))  # type: ignore[arg-type]


def test_a_status_text_has_its_own_shorter_limit_only_when_the_status_option_is_on():
    from app import groupsend as gs

    P = lambda text="", asset=None: SimpleNamespace(text=text, assetId=asset)  # noqa: E731
    long = "x" * (gs.STATUS_TEXT_MAX + 1)
    assert gc.clean_posts(_Db(), "t1", [P(long)])[0]["text"] == long           # fine for the groups alone  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as e:
        gc.clean_posts(_Db(), "t1", [P("ok"), P(long)], True)  # type: ignore[arg-type]
    assert e.value.status_code == 422 and "Post 2" in e.value.detail and "Status" in e.value.detail
    assert gc.clean_posts(_Db(), "t1", [P("x" * gs.STATUS_TEXT_MAX)], True)  # type: ignore[arg-type]


def test_the_status_of_a_run_is_waiting_in_the_job_note_until_the_worker_posts_it():
    from app import groupsend as gs

    assert gs.STATUS_QUEUED and gs.STATUS_QUEUED != gc.STATUS_POSTING
    assert gs.status_check_text("x" * gs.STATUS_TEXT_MAX) is None
    with pytest.raises(HTTPException):
        gs.status_check_text("x" * (gs.STATUS_TEXT_MAX + 1))


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_a):
        return self

    def all(self):
        return self._rows


class _CampaignDb:
    def __init__(self, target_lists):
        self._rows = [(t,) for t in target_lists]

    def query(self, *_a):
        return _Rows(self._rows)


def test_the_chat_ai_stays_out_of_every_chat_a_campaign_posts_to():
    db = _CampaignDb([[{"chatId": "1203@g.us", "kind": "group", "name": "G"}, {"chatId": "923001234567@c.us", "kind": "individual", "name": "Ali"}]])
    assert gc.chat_in_campaign(db, "i1", "1203@g.us")                  # type: ignore[arg-type]
    assert gc.chat_in_campaign(db, "i1", "923001234567@c.us")          # type: ignore[arg-type]
    assert gc.chat_in_campaign(db, "i1", "923001234567@s.whatsapp.net")   # the same person under another suffix  # type: ignore[arg-type]
    assert not gc.chat_in_campaign(db, "i1", "9999@g.us")              # type: ignore[arg-type]
    assert not gc.chat_in_campaign(db, "i1", "923009999999@c.us")      # type: ignore[arg-type]
    assert not gc.chat_in_campaign(_CampaignDb([]), "i1", "1203@g.us")  # type: ignore[arg-type]
