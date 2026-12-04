"""Status studio (plan first, make after the owner approved): no network, no database. GlobalGPT, Redis, the storage and the budget are fakes."""
import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from app import ai, glbgpt, status_creativity as cre, status_engine as eng, status_studio as st
from app.config import settings

TENANT = SimpleNamespace(id="t1", name="Acme", plan_id="growth", trial_ends_at=None, status="active")
P = SimpleNamespace(offers="", language="English", button_text="", button_link="", templates="")


def run(c):
    return asyncio.run(c)


def jpeg() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (540, 960), (20, 90, 160)).save(b, "JPEG")
    return b.getvalue()


class FakeRedis:
    def __init__(self):
        self.d = {}

    def set(self, k, v, ex=None):
        self.d[k] = v

    def get(self, k):
        return self.d.get(k)

    def delete(self, *ks):
        for k in ks:
            self.d.pop(k, None)


def budget(**over):
    b = {"available": True, "creditsBudget": 2000, "creditsPlan": 2000, "creditsUsed": 0, "creditsLeft": 2000, "imagesLeftMonth": 50, "imagesLeftToday": 10,
         "videosAllowed": True, "imageCredits": 90, "videoCredits": 700}
    b.update(over)
    return b


@pytest.fixture
def world(monkeypatch):
    w = SimpleNamespace(spent=[], redis=FakeRedis(), calls=[], budget=budget(), notified=[], saved=[], stored=[])
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100_000_000)       # another test lowers PIL's global limit (media.process_image)
    monkeypatch.setattr(st, "rds", w.redis)
    monkeypatch.setattr(st.access, "trial_expired", lambda t: False)
    monkeypatch.setattr(st, "_context", lambda db, t: (SimpleNamespace(), P, "Acme"))
    monkeypatch.setattr(cre, "budget", lambda db, t, p: w.budget)
    monkeypatch.setattr(eng, "bump_usage", lambda db, tid, tz, **inc: w.spent.append(inc))
    monkeypatch.setattr(eng, "tz_of", lambda db, tid: None)
    monkeypatch.setattr(eng, "_notify", lambda *a, **k: w.notified.append(a))

    async def make_image(prompt, *, model="", salt=""):
        w.calls.append((prompt, salt))
        return jpeg(), 90
    monkeypatch.setattr(st.glbgpt, "make_image", make_image)
    return w


# ---------------------------------------------------------------- the plan shape
def test_a_plan_is_cut_to_the_limits_whoever_sent_it():
    p = ai.normalize_plan({"idea": {"headline": "  Open late  ", "badge": "x" * 40}, "images": [{"prompt": "a"}, {"prompt": "b", "title": "B"}, {"prompt": ""}, {"prompt": "c"}, {"prompt": "d"}], "recommended": 9}, "picture")
    assert p["idea"]["headline"] == "Open late" and len(p["idea"]["badge"]) == 14
    assert [x["prompt"] for x in p["images"]] == ["a", "b", "c"] and p["recommended"] == 3 and p["video"] is None
    assert p["images"][0]["title"] == "Picture 1" and p["images"][1]["title"] == "B"
    assert ai.normalize_plan({"images": [{"prompt": "a"}], "recommended": 0}, "picture")["recommended"] == 1


def test_a_video_plan_has_a_story_a_prompt_and_a_length_between_3_and_15():
    v = ai.normalize_plan({"video": {"story": "x" * 2000, "prompt": "y", "seconds": 99}}, "video")["video"]
    assert len(v["story"]) == 900 and v["prompt"] == "y" and v["seconds"] == 15
    assert ai.normalize_plan({"video": {"seconds": 1}}, "video")["video"]["seconds"] == 3
    assert ai.normalize_plan({}, "video")["video"]["seconds"] == 5
    assert ai.normalize_plan("garbage", "picture")["images"] == []


def test_the_plan_and_its_change_come_from_the_ai_in_the_same_shape(monkeypatch):
    monkeypatch.setattr(settings, "ai_fake", True)
    monkeypatch.setattr(ai, "gate", lambda tid: asyncio.sleep(0))
    op = SimpleNamespace(tenant_id="t1", knowledge="k")
    pl = run(ai.status_plan(op, "Acme", offers="", kind="picture"))
    assert pl["idea"]["headline"] and 2 <= len(pl["images"]) <= 3 and 1 <= pl["recommended"] <= len(pl["images"])
    again = run(ai.status_plan(op, "Acme", offers="", kind="picture", current=pl, feedback="more festive"))
    assert "more festive" in again["why"]
    vid = run(ai.status_plan(op, "Acme", offers="", kind="video"))
    assert vid["video"]["story"] and vid["video"]["prompt"] and 3 <= vid["video"]["seconds"] <= 15


# ---------------------------------------------------------------- what is allowed right now
def test_the_number_of_pictures_follows_the_credits_and_both_limits(world):
    assert st.limits(None, TENANT, P, "picture")["maxImages"] == 3
    world.budget = budget(creditsLeft=200)                                                  # 200 // 90
    assert st.limits(None, TENANT, P, "picture")["maxImages"] == 2
    world.budget = budget(imagesLeftToday=1)
    assert st.limits(None, TENANT, P, "picture")["maxImages"] == 1
    for kw, words in (({"imagesLeftToday": 0}, "daily limit"), ({"imagesLeftMonth": 0}, "monthly limit"), ({"creditsLeft": 80}, "credits are used up"), ({"available": False}, "not set up")):
        world.budget = budget(**kw)
        r = st.limits(None, TENANT, P, "picture")
        assert r["maxImages"] == 0 and words in r["problem"]


def test_a_video_needs_the_plan_and_enough_credits_and_costs_by_its_length(world):
    assert [cre.video_credits_for(x) for x in (3, 5, 6, 8, 10, 12, 15)] == [500, 700, 900, 1200, 1400, 1700, 2100]      # GlobalGPT's own estimates (a 15 s clip was really charged 2100)
    assert cre.video_credits_for(1) == 500 and cre.video_credits_for(99) == 2100 and cre.video_credits_for(7) == 1050          # between the points: a straight line
    assert st.limits(None, TENANT, P, "video")["videoCosts"][15] == 2100 and len(st.limits(None, TENANT, P, "video")["videoCosts"]) == 13
    assert st.limits(None, TENANT, P, "video")["problem"] == ""
    world.budget = budget(videosAllowed=False)
    assert "not included" in st.limits(None, TENANT, P, "video")["problem"]
    world.budget = budget(creditsLeft=300)
    assert "not enough" in st.limits(None, TENANT, P, "video")["problem"]


# ---------------------------------------------------------------- making the pictures
PLAN = {"idea": {"headline": "Open late", "sub": "", "badge": "", "cta": "", "caption": "c", "theme": "service"},
        "images": [{"title": "A", "prompt": "close-up"}, {"title": "B", "prompt": "wide scene"}, {"title": "C", "prompt": "still life"}], "recommended": 2}


def test_only_the_approved_number_of_pictures_is_made_and_paid(world):
    out = run(st.make_pictures(None, TENANT, PLAN, 2, round_=3))
    assert len(out["candidates"]) == 2 and [c["title"] for c in out["candidates"]] == ["A", "B"] and out["note"] == ""
    assert len(world.calls) == 2 and all(s == "studio3" for _p, s in world.calls) and "close-up" in world.calls[0][0] and "No text" in world.calls[0][0]
    assert world.spent == [{"images": 1, "credits": 90}] * 2
    assert all(c["thumb"].startswith("data:image/jpeg;base64,") for c in out["candidates"]) and "ttlMinutes" in out
    assert all(world.redis.get(f"status:cand:t1:{c['id']}") for c in out["candidates"])            # kept for the choice, nowhere else


def test_more_pictures_than_the_credits_allow_is_refused_before_anything_is_spent(world):
    world.budget = budget(creditsLeft=100)
    with pytest.raises(eng.StatusError) as e:
        run(st.make_pictures(None, TENANT, PLAN, 3))
    assert e.value.status == 402 and "1 picture" in str(e.value) and world.calls == [] and world.spent == []


def test_a_picture_that_fails_costs_nothing_and_the_others_still_arrive(world, monkeypatch):
    async def flaky(prompt, *, model="", salt=""):
        if "wide" in prompt:
            raise glbgpt.GlbError("busy", "busy")
        return jpeg(), 90
    monkeypatch.setattr(st.glbgpt, "make_image", flaky)
    out = run(st.make_pictures(None, TENANT, PLAN, 3))
    assert [c["title"] for c in out["candidates"]] == ["A", "C"] and "1 of 3" in out["note"] and len(world.spent) == 2


def test_when_every_picture_fails_the_owner_is_told_why_and_nothing_is_spent(world, monkeypatch):
    async def down(prompt, *, model="", salt=""):
        raise glbgpt.GlbError("credits", "credits")
    monkeypatch.setattr(st.glbgpt, "make_image", down)
    with pytest.raises(eng.StatusError) as e:
        run(st.make_pictures(None, TENANT, PLAN, 2))
    assert e.value.status == 502 and "out of GlobalGPT credits" in str(e.value) and "No credits were used" in str(e.value) and world.spent == [] and world.notified


def test_a_policy_refusal_gets_a_neutral_picture(world, monkeypatch):
    seen = []

    async def policy_then_ok(prompt, *, model="", salt=""):
        seen.append(prompt)
        if "close-up" in prompt:
            raise glbgpt.GlbError("no", "policy")
        return jpeg(), 90
    monkeypatch.setattr(st.glbgpt, "make_image", policy_then_ok)
    out = run(st.make_pictures(None, TENANT, PLAN, 1))
    assert len(out["candidates"]) == 1 and "abstract" in seen[1]


# ---------------------------------------------------------------- keeping the chosen ones
def test_the_chosen_pictures_become_drafts_and_a_gone_picture_is_said_plainly(world, monkeypatch):
    made = []

    class Store:
        async def put(self, tid, data, ext, kind):
            return f"{tid}/{len(made)}.{ext}"

    async def create_post(db, tenant, f, *, style, bg_key):
        made.append((f, style, bg_key))
        return SimpleNamespace(id=f"p{len(made)}", scheduled_at=None)
    monkeypatch.setattr(st, "get_storage", lambda: Store())
    monkeypatch.setattr(eng.StatusError, "__init__", eng.StatusError.__init__)
    monkeypatch.setattr(eng, "create_post", create_post)
    monkeypatch.setattr(eng, "pick_template", lambda idea, p: "gradient")
    out = run(st.make_pictures(None, TENANT, PLAN, 2))
    ids = [c["id"] for c in out["candidates"]]
    posts = run(st.use_pictures(None, TENANT, PLAN, [ids[1]], brief="festival"))
    assert len(posts) == 1 and made[0][1] == "ai" and made[0][2].startswith("t1/") and made[0][0]["headline"] == "Open late" and made[0][0]["image_prompt"] == "wide scene" and made[0][0]["prompt"] == "festival"
    assert world.redis.get(f"status:cand:t1:{ids[1]}") is None and world.redis.get(f"status:cand:t1:{ids[0]}")      # the used one is gone, the other waits for its 2 hours
    with pytest.raises(eng.StatusError) as e:
        run(st.use_pictures(None, TENANT, PLAN, [ids[1]]))
    assert e.value.status == 410 and "2 hours" in str(e.value)


def test_a_video_is_made_from_the_story_and_the_chosen_length(world, monkeypatch):
    seen = {}

    async def video_post(db, tenant, p, f, *, prompt, seconds, **k):
        seen.update(prompt=prompt, seconds=seconds, f=f)
        return SimpleNamespace(id="v1", scheduled_at=None)
    monkeypatch.setattr(cre, "video_post", video_post)
    monkeypatch.setattr(eng, "pick_template", lambda idea, p: "gradient")
    plan = {**PLAN, "video": {"story": "s", "prompt": "a slow dolly shot", "seconds": 5}}
    s = run(st.make_video(None, TENANT, plan, 8, brief=""))
    assert s.id == "v1" and seen["prompt"] == "a slow dolly shot" and seen["seconds"] == 8 and seen["f"]["headline"] == "Open late"
    seen.clear()
    run(st.make_video(None, TENANT, plan, 99))
    assert seen["seconds"] == 15
    with pytest.raises(eng.StatusError):
        run(st.make_video(None, TENANT, {**PLAN}, 5))                      # no video prompt in the plan
    world.budget = budget(videosAllowed=False)
    with pytest.raises(eng.StatusError) as e:
        run(st.make_video(None, TENANT, plan, 5))
    assert e.value.status == 402


# ---------------------------------------------------------------- the gallery shows the finished post, not a bare background
def _profile():
    return SimpleNamespace(offers="", language="English", button_text="", button_link="", templates="", footer="acme.pk", accent="#cc2233", dark="#101830", ink="#ffffff")


def test_the_gallery_thumbnail_is_the_finished_card_and_a_picture_only_choice_stays_plain(world):
    tenant = SimpleNamespace(id="t1", name="Acme", logo_data=None, brand_color="", sidebar_color="")
    idea = {"headline": "Your chatbot never sleeps", "sub": "AI for business", "badge": "", "cta": "Message us", "caption": "c"}
    raw = jpeg()
    if not st.render.renderer_available():
        pytest.skip("resvg is not installed here")
    branded = st._card_thumb(tenant, _profile(), idea, raw, True, "gradient")
    plain = st._card_thumb(tenant, _profile(), idea, raw, False, "gradient")
    bare = st._thumb(raw)
    assert branded.startswith("data:image/jpeg;base64,") and plain.startswith("data:image/jpeg;base64,")
    assert branded != plain and branded != bare                                  # words + brand colours are drawn on the branded one only


def test_without_the_renderer_or_when_it_fails_the_bare_picture_is_shown_and_never_lost(world, monkeypatch):
    tenant = SimpleNamespace(id="t1", name="Acme", logo_data=None, brand_color="", sidebar_color="")
    raw = jpeg()
    monkeypatch.setattr(st.render, "renderer_available", lambda: False)
    assert st._card_thumb(tenant, _profile(), {"headline": "H"}, raw, True, "gradient") == st._thumb(raw)
    monkeypatch.setattr(st.render, "renderer_available", lambda: True)
    monkeypatch.setattr(st.render, "render_card", lambda o: (_ for _ in ()).throw(RuntimeError("boom")))
    assert st._card_thumb(tenant, _profile(), {"headline": "H"}, raw, True, "gradient") == st._thumb(raw)


def test_the_candidates_of_a_branded_run_carry_the_card_preview(world, monkeypatch):
    seen = []
    monkeypatch.setattr(st, "_card_thumb", lambda tenant, p, idea, raw, branded, template: seen.append((branded, template)) or "data:thumb")
    monkeypatch.setattr(st.eng, "pick_template", lambda idea, p: "split")
    out = run(st.make_pictures(None, TENANT, PLAN, 2, branded=False, template="bold"))
    assert [c["thumb"] for c in out["candidates"]] == ["data:thumb"] * 2 and seen == [(False, "bold")] * 2
    run(st.make_pictures(None, TENANT, PLAN, 1))
    assert seen[-1] == (True, "split")                                           # branded by default; a template is picked when none was approved
