"""Unit tests (no database; Redis is faked) for Status campaigns with the owner's own pictures: how they are spread, which slots are kept, what is refused."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app import status_campaigns as camp, status_engine as eng, status_render as r


def slots(n):
    return [{"n": i + 1, "day": i // 2 + 1, "date": "2026-12-01", "time": "10:00", "at": f"2026-12-01T10:{i:02d}:00+00:00"} for i in range(n)]


def test_spread_is_even_distinct_and_inside_the_range():
    assert camp.spread(28, 5) == [2, 8, 14, 19, 25]
    assert camp.spread(5, 5) == [0, 1, 2, 3, 4]
    assert camp.spread(10, 1) == [5]
    assert camp.spread(3, 9) == [0, 1, 2]                               # never more positions than slots
    assert camp.spread(0, 3) == [] and camp.spread(4, 0) == []
    for n in range(1, 60):
        for k in range(1, n + 1):
            got = camp.spread(n, k)
            assert len(got) == k == len(set(got)) and got == sorted(got) and 0 <= got[0] and got[-1] <= n - 1, (n, k)


def test_pictures_are_given_to_spread_slots_the_rest_stay_cards():
    marked = camp.mark_photos(slots(14), 3)
    pics = [s for s in marked if "pi" in s]
    assert [s["pi"] for s in pics] == [0, 1, 2] and [s["n"] for s in pics] == [3, 8, 12]
    assert sum(1 for s in marked if "pi" not in s) == 11
    assert all("pi" not in s for s in camp.mark_photos(slots(4), 0))
    assert "pi" not in slots(3)[0]                                       # the input is not changed


def test_only_my_pictures_keeps_one_slot_per_picture_spread_over_the_period():
    kept = camp.thin_slots(slots(28), 4)
    assert [s["n"] for s in kept] == [1, 2, 3, 4] and [s["at"][-14:-6] for s in kept] == ["10:03:00", "10:10:00", "10:17:00", "10:24:00"]
    assert len(camp.thin_slots(slots(5), 9)) == 5


def test_a_picture_key_must_be_one_this_workspace_just_uploaded(monkeypatch):
    class FakeRds:
        def __init__(self, keys): self.keys = keys
        def exists(self, k): return 1 if k in self.keys else 0

    monkeypatch.setattr(eng, "rds", FakeRds({"status:upload:t1:t1/aaa.jpg", "status:upload:t1:t1/bbb.jpg"}))
    got = camp.clean_photos("t1", [{"key": "t1/aaa.jpg", "note": "  our   shop  "}, {"key": "t1/bbb.jpg"}, {"key": "t1/aaa.jpg"}, {"key": ""}])
    assert got == [{"key": "t1/aaa.jpg", "note": "our shop"}, {"key": "t1/bbb.jpg", "note": ""}]      # tidy notes, duplicates and blanks dropped
    for bad in ([{"key": "t2/zzz.jpg"}], [{"key": "t1/aaa.jpg"}, {"key": "someone-elses.jpg"}]):
        with pytest.raises(eng.StatusError) as e:
            camp.clean_photos("t1", bad)
        assert e.value.status == 422
    assert camp.clean_photos("t1", None) == [] and camp.clean_photos("t1", []) == []
    with pytest.raises(eng.StatusError):
        camp.clean_photos("t1", [{"key": f"k{i}"} for i in range(camp.MAX_PHOTOS + 1)])


def test_the_ai_is_told_which_slots_carry_a_picture_and_what_it_shows():
    photos = [{"key": "k1", "note": "new shop front"}, {"key": "k2", "note": ""}]
    marked = camp.mark_photos(slots(6), 2)
    seen = camp._with_notes(marked, photos)
    pics = [s["picture"] for s in seen if "picture" in s]
    assert pics == ["new shop front", "(no description)"] and sum(1 for s in seen if "picture" not in s) == 4
    assert camp._picture_of({"pi": 5}, photos) is None and camp._picture_of({}, photos) is None and camp._picture_of({"pi": 0}, None) is None


def test_every_12_hours_really_means_two_posts_a_day():
    fit = __import__("app.status_campaigns", fromlist=["day_times"])
    assert camp.day_times(interval_hours=12, window_from="10:00", window_to="22:00") == ["10:00", "22:00"]
    assert camp.day_times(interval_hours=12, window_from="10:00", window_to="21:00") == ["10:00"]      # the default window is too short for 12 hours: the form widens it
    assert len(camp.day_times(interval_hours=6, window_from="05:00", window_to="23:00")) == 4
    assert fit is camp


def test_the_slot_count_matches_days_times_posts_a_day():
    tz = ZoneInfo("Asia/Karachi")
    now = datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)
    s24 = camp.compute_slots(days=14, interval_hours=24, per_day=1, window_from="10:00", window_to="21:00", start=date(2026, 12, 1), tz=tz, now=now)
    s12 = camp.compute_slots(days=14, interval_hours=12, per_day=1, window_from="10:00", window_to="22:00", start=date(2026, 12, 1), tz=tz, now=now)
    assert len(s24) == 14 and len(s12) == 28


# ---------------------------------------------------------------- the picture is shown whole
def test_an_own_picture_is_fitted_not_cropped_on_a_blurred_copy():
    svg = r.card_svg({"headline": "x", "bg": "data:image/png;base64,AAAA", "plain": True})
    assert 'preserveAspectRatio="xMidYMid meet"' in svg and "feGaussianBlur" in svg and "<text" not in svg
    with_text = r.card_svg({"headline": "Hello", "bg": "data:image/png;base64,AAAA", "plain": False})
    assert "<text" in with_text and "feGaussianBlur" not in with_text


def test_the_renderer_accepts_a_plain_picture(monkeypatch):
    if not r.renderer_available():
        return
    import base64
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (400, 200), (200, 30, 30)).save(buf, "PNG")
    png = r.render_card({"bg": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(), "plain": True})
    assert r.is_png(png) and int.from_bytes(png[16:20], "big") == 1080 and int.from_bytes(png[20:24], "big") == 1920


# ---------------------------------------------------------------- picture framing: whole / fill, zoom, move
URL = "data:image/png;base64,AAAA"


def test_the_default_framing_is_what_it_was_before():
    plain = r.card_svg({"bg": URL, "plain": True})
    assert "<g transform" not in plain and 'xMidYMid meet' in plain and "feGaussianBlur" in plain             # whole picture on a blurred copy
    text_on_it = r.card_svg({"headline": "Hi", "bg": URL, "plain": False})
    assert "<g transform" not in text_on_it and 'xMidYMid slice' in text_on_it and "feGaussianBlur" not in text_on_it   # fills the screen, one picture only


def test_zoom_and_move_become_one_transform_about_the_middle_of_the_story():
    svg = r.card_svg({"bg": URL, "plain": True, "zoom": 150, "px": 10, "py": -20})
    assert 'translate(648.0 576.0) scale(1.5000) translate(-540 -960)' in svg        # 540 + 10 % of 1080, 960 - 20 % of 1920
    only_zoom = r.card_svg({"bg": URL, "plain": True, "zoom": 200})
    assert 'translate(540.0 960.0) scale(2.0000)' in only_zoom


def test_a_backdrop_is_drawn_only_when_the_picture_may_not_cover_the_story():
    assert "feGaussianBlur" not in r.card_svg({"bg": URL, "plain": True, "fit": "cover", "zoom": 120})      # filled and bigger: covers everything
    assert "feGaussianBlur" in r.card_svg({"bg": URL, "plain": True, "fit": "cover", "zoom": 60})          # zoomed out: the edges show the blurred copy
    assert "feGaussianBlur" in r.card_svg({"bg": URL, "plain": True, "fit": "cover", "px": 5})             # moved: same
    assert "feGaussianBlur" in r.card_svg({"headline": "Hi", "bg": URL, "fit": "contain"})                 # text on a whole picture
    assert r.card_svg({"headline": "Hi", "bg": URL, "plain": False, "zoom": 80}).count("<text") >= 1       # the headline is still drawn on top


def test_nonsense_framing_values_are_clamped_not_trusted():
    assert r.frame_of({"zoom": "abc", "px": 9999, "py": float("nan"), "fit": "weird"}, True) == ("contain", 1.0, 100.0, 0.0)
    assert r.frame_of({"zoom": 9999}, False)[:2] == ("cover", 4.0) and r.frame_of({"zoom": 1}, False)[1] == 0.3
    c = eng.clean_fields({"headline": "x", "zoom": 5000, "px": -500, "py": "7", "fit": "cover"})
    assert (c["zoom"], c["px"], c["py"], c["fit"]) == (400, -100, 7, "cover")
    assert eng.clean_fields({"headline": "x", "fit": "zzz"})["fit"] == "" and eng.clean_fields({"headline": "x"})["zoom"] == 100


def test_the_renderer_really_moves_and_zooms_the_picture():
    if not r.renderer_available():
        return
    import base64
    import io

    from PIL import Image
    im = Image.new("RGB", (400, 200), (200, 30, 30))                     # left half red, right half blue
    im.paste((30, 30, 200), (200, 0, 400, 200))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

    def px(opts, xy):
        old = Image.MAX_IMAGE_PIXELS            # another test lowers PIL's global limit (media.process_image); a 2-megapixel story must still open here
        Image.MAX_IMAGE_PIXELS = 100_000_000
        try:
            return Image.open(io.BytesIO(r.render_card({"bg": url, "plain": True, **opts}))).convert("RGB").getpixel(xy)
        finally:
            Image.MAX_IMAGE_PIXELS = old

    red, blue = px({"zoom": 300}, (200, 960)), px({"zoom": 300}, (900, 960))
    assert red[0] > 150 and blue[2] > 150                                # centred: red on the left, blue on the right
    moved = px({"zoom": 300, "px": -50}, (200, 960))                     # the picture moved one half-story to the left: blue is now under that point
    assert moved[2] > 150 and moved[0] < 90


# ---------------------------------------------------------------- blur: a small / wide picture is not enlarged to fill a tall screen
def test_auto_fit_shows_wide_and_small_pictures_whole_and_fills_with_tall_ones():
    assert r.auto_fit(324, 216) == "contain"          # the owner's picture: filling would enlarge it 8.9 times
    assert r.auto_fit(4000, 3000) == "contain" and r.auto_fit(1080, 1080) == "contain"
    assert r.auto_fit(1080, 1920) == "cover" and r.auto_fit(3000, 4000) == "cover"     # tall phone photos fill the screen
    assert r.auto_fit(0, 0) == "cover" and r.auto_fit(None, "x") == "cover"            # unknown size: as it always was


def test_text_on_a_wide_picture_defaults_to_the_whole_picture_and_an_explicit_choice_wins():
    wide = {"bg": URL, "headline": "Hi", "bg_w": 324, "bg_h": 216}
    assert r.frame_of(wide, False)[0] == "contain" and "feGaussianBlur" in r.card_svg(wide)
    assert r.frame_of({**wide, "fit": "cover"}, False)[0] == "cover"                    # the owner asked to fill the screen
    assert r.frame_of({**wide, "bg_w": 1080, "bg_h": 1920}, False)[0] == "cover"
    assert r.frame_of({"bg": URL, "headline": "Hi"}, False)[0] == "cover"               # size unknown: unchanged behaviour


# ---------------------------------------------------------------- the number's own WhatsApp contacts as the Status audience
def test_contacts_are_ranked_recent_chats_first_and_cleaned():
    rows = [{"number": "923001111111", "name": "Zed"}, {"number": "923002222222", "name": "Ali"}, {"number": "923003333333", "name": "Bob", "isBlocked": True},
            {"number": "923001111111", "name": "Zed again"}, {"number": "12345", "name": "Short"}, {"number": "923009999999", "name": "Me"}, {"id": "923004444444@c.us", "name": ""},
            {"number": "923005555555", "name": "Cara"}, "junk", {"number": "92300 666 7777"}]
    got = eng.rank_contacts(rows, {"zed": 200.0, "cara": 100.0}, own="923009999999")
    assert got[:2] == ["923001111111", "923005555555"]                       # chatted most recently: Zed, then Cara
    assert got[2] == "923002222222"                                           # then by name
    assert "923003333333" not in got and "923009999999" not in got and "12345" not in got and got.count("923001111111") == 1
    assert "923004444444" in got and "9230066667777" in got or "923006667777" in got   # nameless contacts and spaced numbers are kept, last


def test_the_audience_fills_up_to_256_with_contacts_after_leads_and_the_manual_list(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(eng, "cached_contacts", lambda inst_id: [f"92300{i:07d}" for i in range(400)])

    class Q:
        def __init__(self, rows): self.rows = rows
        def filter(self, *a, **k): return self
        def order_by(self, *a, **k): return self
        def limit(self, *a, **k): return self
        def all(self): return self.rows

    class FakeDb:
        def query(self, *cols): return Q([("923000000001",)] if "whatsapp" in str(cols[0]).lower() else [])

    p = SimpleNamespace(recipients="923007777777,923008888888", use_contacts=True, instance_id=None)
    inst = SimpleNamespace(id="i1", sync_chats=False)
    got = eng.audience(FakeDb(), "t1", p, inst)
    assert len(got) == eng.MAX_AUDIENCE and got[0] == "923000000001@c.us"          # the lead first, then the manual numbers, then the contacts
    assert "923007777777@c.us" in got[:3]
    p.use_contacts = False
    assert len(eng.audience(FakeDb(), "t1", p, inst)) == 3                         # switch off: leads + manual list only


# ---------------------------------------------------------------- nothing is compulsory: a Status needs only a picture OR some text
def _f(**kw):
    return eng.clean_fields(kw)


def test_only_a_completely_empty_status_is_refused():
    with pytest.raises(eng.StatusError) as e:
        eng.settle(_f(), False)
    assert e.value.status == 422 and "picture or some text" in str(e.value)
    with pytest.raises(eng.StatusError):
        eng.settle(_f(btn_link="wa", template="bold", overlay=10), False)         # settings alone are not content
    for one in ({"headline": "Hi"}, {"sub": "x"}, {"badge": "30% OFF"}, {"cta": "Call"}, {"caption": "Open on Friday"}, {"link": "site.com"}):
        assert eng.settle(_f(**one), False)                                       # any single field is enough
    assert eng.settle(_f(), True)["kind"] == "image"                              # a picture alone is enough


def test_a_caption_with_no_picture_and_no_card_words_becomes_a_text_status():
    assert eng.settle(_f(caption="Open on Friday"), False)["kind"] == "text"
    assert eng.settle(_f(link="site.com"), False)["kind"] == "text"
    assert eng.settle(_f(caption="Open on Friday", headline="Sale"), False)["kind"] == "image"    # words for a card: a designed card
    assert eng.settle(_f(caption="Open on Friday"), True)["kind"] == "image"                       # a picture: the caption goes under it
    assert eng.settle(_f(kind="text", caption="x"), False)["kind"] == "text"                       # the Chats page asks for a text Status itself


def test_a_picture_without_words_is_shown_as_it_is_and_text_still_gets_its_overlay():
    from types import SimpleNamespace
    p = SimpleNamespace(button_text="", footer="brand footer", accent="", dark="", ink="")
    t = SimpleNamespace(logo_data="", brand_color="", sidebar_color="")
    bare = eng.card_options(_f(), p, t, URL, (324, 216))
    assert bare["plain"] is True and "<text" not in r.card_svg(bare) and "brand footer" not in r.card_svg(bare)     # the brand footer is not drawn over a bare picture
    assert eng.card_options(_f(headline="Hi"), p, t, URL, (324, 216))["plain"] is False
    assert eng.card_options(_f(link="site.com"), p, t, URL, (324, 216))["plain"] is False             # a contact line is words too
    assert eng.card_options(_f(plain=True, headline="Hi"), p, t, URL, (324, 216))["plain"] is True    # the owner's own "picture only" choice still wins


def test_cards_with_only_some_of_the_words_draw_without_a_headline():
    for words in ({"badge": "30% OFF"}, {"cta": "Message us"}, {"sub": "Only a second line"}, {"footer": "site.com"}):
        png = r.render_card({"template": "badge", **words})
        assert r.is_png(png) and len(png) > 1000, words
