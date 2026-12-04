"""Story video: the plan rules, the prices and the closing card (no network; the clips, the renderer and ffmpeg are fakes)."""
from types import SimpleNamespace

import pytest

from app import status_creativity as cre, status_engine as eng, video_studio as vs

IDEA = {"headline": "Your AI chatbot", "sub": "", "caption": "c"}


def plan(**over):
    p = {"idea": IDEA, "style_anchor": " A Lahore office, warm light ", "scenes": [{"title": "a", "prompt": "worried owner", "seconds": 4}, {"title": "b", "prompt": "chatbot answers", "seconds": 4}],
         "logo": True, "outro": {"headline": "Acme", "cta": "Book a call", "contact": "acme.pk"}}
    p.update(over)
    return p


def test_a_plan_is_cut_to_the_limits_and_priced_by_the_rate_card():
    p = vs.clean_plan(plan(scenes=[{"title": "x" * 99, "prompt": "p", "seconds": 99}, {"prompt": "q", "seconds": 1}, {"prompt": ""}, "junk", {"prompt": "r"}, {"prompt": "s"}, {"prompt": "t"}]))
    assert [s["seconds"] for s in p["scenes"]] == [8, 3, 5, 5] and len(p["scenes"][0]["title"]) == 60 and p["scenes"][1]["title"] == "Scene 2"        # empty scene dropped, 4 at most, 3-8 s each
    assert vs.total_seconds(p) == 21 and vs.credits_for(p) == sum(cre.video_credits_for(s["seconds"]) for s in p["scenes"])
    assert p["outro"]["cta"] == "Book a call" and vs.clean_plan(plan(outro=None))["outro"] is None


def test_what_cannot_be_made_is_refused_with_a_sentence_the_owner_can_read():
    for bad, words in ((plan(scenes=[]), "no scenes"), (plan(idea={"headline": ""}), "no idea"), (plan(scenes=[{"prompt": "a", "seconds": 8}] * 4 + [{"prompt": "b", "seconds": 8}]), "at most")):
        with pytest.raises(eng.StatusError) as e:
            vs.clean_plan(bad)
        assert e.value.status == 422 and words in str(e.value), str(e.value)
    with pytest.raises(eng.StatusError):
        vs.clean_plan("not a dict")


def test_every_scene_starts_with_the_shared_look_so_the_clips_belong_together():
    p = vs.clean_plan(plan())
    assert all(vs._scene_prompt(p, s).startswith("A Lahore office, warm light. ") and cre.VIDEO_STYLE in vs._scene_prompt(p, s) for s in p["scenes"])
    assert vs._key("t1", "a", 5) == vs._key("t1", "a", 5) and vs._key("t1", "a", 5) != vs._key("t1", "a", 6) and vs._key("t1", "a", 5) != vs._key("t2", "a", 5)


def test_the_closing_card_does_not_print_the_contact_twice(monkeypatch):
    seen = {}
    monkeypatch.setattr(vs.render, "renderer_available", lambda: True)
    monkeypatch.setattr(vs.render, "render_card", lambda o: b"png")
    monkeypatch.setattr(vs.eng, "card_options", lambda f, p, t: seen.update(f=f) or {})
    tenant = SimpleNamespace(name="Acme")
    vs._outro_png(None, tenant, SimpleNamespace(footer="acme.pk"), vs.clean_plan(plan()))              # type: ignore[arg-type]
    assert seen["f"]["link"] == ""                                                                    # the footer already says it
    vs._outro_png(None, tenant, SimpleNamespace(footer=""), vs.clean_plan(plan()))                    # type: ignore[arg-type]
    assert seen["f"]["link"] == "acme.pk" and seen["f"]["cta"] == "Book a call" and seen["f"]["headline"] == "Acme"
    assert vs._outro_png(None, tenant, SimpleNamespace(footer=""), vs.clean_plan(plan(outro=None))) is None      # type: ignore[arg-type]


# ---------------------------------------------------------------- voice-over and branding
def voiced_plan(voice="en_f", **over):
    p = plan(voice=voice, brand="name", scenes=[{"title": "a", "prompt": "worried owner", "seconds": 4, "say": "Too much manual work."}, {"title": "b", "prompt": "chatbot answers", "seconds": 4, "say": "Let automation handle it."}],
             outro={"headline": "Acme", "cta": "Book a call", "contact": "acme.pk", "say": "Message us today"})
    p.update(over)
    return p


def test_the_voice_and_the_branding_answers_are_read_the_way_the_owner_meant_them():
    assert [vs.voice_of(a) for a in ("No voice (silent)", "no", "", None, "English voice (woman)", "English voice (man)", "Urdu voice (man)", "اردو آواز", "silent please", "I want a female voice")] == \
        ["none", "none", "none", "none", "en_f", "en_m", "ur_m", "ur_m", "none", "en_f"]
    assert [vs.brand_of(a, h) for a, h in (("Yes, add my logo", True), ("Logo uploaded: use it", True), ("No logo", True), ("Company name only", True), ("Continue without a logo", False),
                                         ("Yes, add my logo", False), ("No branding", True), ("", True), (None, False))] == ["logo", "logo", "name", "name", "name", "name", "none", "name", "name"]


def test_a_voiced_plan_keeps_its_lines_a_silent_one_drops_them_and_a_line_must_fit_its_scene():
    p = vs.clean_plan(voiced_plan())
    assert p["voice"] == "en_f" and p["brand"] == "name" and p["logo"] is False and vs.spoken_lines(p) == ["Too much manual work.", "Let automation handle it.", "Message us today"]
    s = vs.clean_plan(voiced_plan("none"))
    assert s["voice"] == "none" and vs.spoken_lines(s) == [] and all(x["say"] == "" for x in s["scenes"]) and s["outro"]["say"] == "" and vs.voice_credits_for(s) == 0
    assert vs.clean_plan(plan())["voice"] == "none" and vs.clean_plan(plan())["brand"] == "logo"                  # an old-style plan (logo: true, no voice) still works
    long = voiced_plan()
    long["scenes"][0]["say"] = "word " * 12
    with pytest.raises(eng.StatusError, match="Scene 1.*fits about 9"):                                               # 4 s x 2.2 words/s
        vs.clean_plan(long)
    with pytest.raises(eng.StatusError, match="Scene 1.*fits about 7"):                                               # the Urdu voice is slower: 4 s x 1.8
        vs.clean_plan({**long, "voice": "ur_m", "scenes": [{**long["scenes"][0], "say": "کلمہ " * 8}, long["scenes"][1]]})
    with pytest.raises(eng.StatusError, match="no lines"):
        vs.clean_plan(voiced_plan(scenes=[{"prompt": "a", "seconds": 4, "say": ""}, {"prompt": "b", "seconds": 4, "say": " "}], outro={"headline": "A", "say": ""}))


def test_the_voice_is_priced_by_its_characters_and_the_same_line_is_made_once_an_hour(monkeypatch):
    p = vs.clean_plan(voiced_plan())
    chars = sum(len(t) for t in vs.spoken_lines(p))
    assert vs.voice_credits_for(p) == sum(-(-len(t) * 165 // 1000) for t in vs.spoken_lines(p)) > 0 and chars > 0
    kept: dict = {}
    monkeypatch.setattr(vs, "rds", SimpleNamespace(get=lambda k: kept.get(k), set=lambda k, v, ex=None: kept.__setitem__(k, v), exists=lambda k: k in kept))
    made: list = []

    async def fake_voice(text, voice):
        made.append((text, voice))
        return b"MP3-" + text.encode(), 9
    monkeypatch.setattr(vs.glbgpt, "make_voice", fake_voice)
    import asyncio
    a = asyncio.run(vs._voice("t1", "Hello there", "en_f"))
    b = asyncio.run(vs._voice("t1", "Hello there", "en_f"))
    c = asyncio.run(vs._voice("t1", "Hello there", "en_m"))
    assert a == (b"MP3-Hello there", 9) and b == (b"MP3-Hello there", 0) and c[1] == 9 and len(made) == 2             # the second ask is free, another voice is another line
    assert vs._vkey("t1", "x", "en_f") != vs._vkey("t2", "x", "en_f")


def test_the_closing_card_shows_the_logo_or_the_company_name_or_nothing(monkeypatch):
    seen: list = []
    monkeypatch.setattr(vs.render, "renderer_available", lambda: True)
    monkeypatch.setattr(vs.render, "render_card", lambda o: seen.append(o) or b"PNG")
    monkeypatch.setattr(vs.eng, "card_options", lambda f, p, t: {"logo": "data:image/png;base64,AAAA", "headline": f["headline"]})
    tenant, p = SimpleNamespace(name="Acme"), SimpleNamespace(footer="")
    pl = vs.clean_plan(voiced_plan("none"))
    vs._outro_png(None, tenant, p, pl, "Acme Catering", "logo")
    vs._outro_png(None, tenant, p, pl, "Acme Catering", "name")
    vs._outro_png(None, tenant, p, pl, "Acme Catering", "none")
    assert (seen[0]["logo"], seen[0].get("brand")) == ("data:image/png;base64,AAAA", None)                         # the owner's logo
    assert (seen[1]["logo"], seen[1]["brand"]) == ("", "Acme Catering")                                              # no logo: the company name takes its place
    assert (seen[2]["logo"], seen[2].get("brand")) == ("", None)                                                    # no branding at all
