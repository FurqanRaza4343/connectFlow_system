"""Status "AI Creativity" (GlobalGPT pictures and videos), no network and no database: GlobalGPT is a fake httpx transport, the workspace's numbers are plain objects.

What is checked: the task flow (create, poll, download, fit to the story), what happens on each kind of failure, the shape fallback, the rule "never more than the plan and the credits allow",
the campaign's mix of videos / pictures / free cards, and that every limit turns into a free designed card with a reason instead of an error."""
import asyncio
import io
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from PIL import Image

from app import glbgpt, status_creativity as cre, status_engine as eng, wa_client
from app.config import settings


def png(w=2000, h=3000, color=(30, 120, 200)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "PNG")
    return b.getvalue()


def mp4(n=40_000) -> bytes:
    return b"\x00\x00\x00\x18ftypisom" + b"x" * n


@pytest.fixture(autouse=True)
def _glb(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100_000_000)       # another test lowers PIL's global limit (media.process_image) and a 6-megapixel picture must still open
    monkeypatch.setattr(settings, "glbgpt_api_key", "sk-glb-test")
    monkeypatch.setattr(settings, "glbgpt_base_url", "https://api.glbgpt.test/v1")
    sleeps: list[float] = []

    async def fast(s):
        sleeps.append(s)
    monkeypatch.setattr(glbgpt.asyncio, "sleep", fast)
    yield sleeps
    glbgpt._transport = None


class Fake:
    """A scripted GlobalGPT: what POST /tasks answers, the statuses GET /tasks/{id} goes through, and the file served at the result url."""

    def __init__(self, *, post=None, statuses=None, result=None, file=None, post_status=200):
        self.post, self.statuses, self.result = post or {"id": "t1", "status": "queued", "credits_reserved": 141}, list(statuses or ["processing", "succeeded"]), result
        self.file, self.post_status, self.calls, self.posted = file, post_status, [], []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, str(req.url)))
        if req.method == "POST" and req.url.path.endswith("/tasks"):
            body = json.loads(req.content)
            self.posted.append((body, dict(req.headers)))
            if callable(self.post_status):
                st = self.post_status(body)
            else:
                st = self.post_status
            if st != 200:
                return httpx.Response(st, json={"error": {"message": "nope"}})
            return httpx.Response(200, json=self.post)
        if req.method == "GET" and "/tasks/" in req.url.path:
            st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            body = {"id": "t1", "status": st, "credits_reserved": 141}
            if st == "succeeded":
                body["output"] = {"url": self.result or "https://files.glb.test/out.png"}
            if st == "failed":
                body["error"] = {"code": "content_policy_violation"}
            return httpx.Response(200, json=body)
        if req.url.host == "files.glb.test":
            return httpx.Response(200, content=self.file if self.file is not None else png())
        return httpx.Response(404)

    def install(self):
        glbgpt._transport = httpx.MockTransport(self.handler)
        return self


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- the client
def test_a_picture_is_made_polled_downloaded_and_fitted_to_the_story():
    f = Fake().install()
    data, credits = run(glbgpt.make_image("a calm shop at sunrise"))
    body, headers = f.posted[0]
    assert body["model"] == settings.glbgpt_image_model and body["aspect_ratio"] == "9:16" and body["prompt"] == "a calm shop at sunrise"
    assert headers["authorization"] == "Bearer sk-glb-test" and len(headers["idempotency-key"]) == 32
    im = Image.open(io.BytesIO(data))
    assert im.format == "JPEG" and im.size[0] <= 1080 and im.size[1] <= 1920 and round(im.size[0] / im.size[1], 2) == round(2000 / 3000, 2)      # shrunk, same shape
    assert credits == 141
    assert [c[0] for c in f.calls].count("GET") >= 3                                  # two polls and the download


def test_the_same_task_is_never_charged_twice_the_key_depends_on_what_is_asked():
    f = Fake().install()
    run(glbgpt.make_image("same prompt"))
    run(glbgpt.make_image("same prompt"))
    run(glbgpt.make_image("another prompt"))
    keys = [h["idempotency-key"] for _b, h in f.posted]
    assert keys[0] == keys[1] != keys[2]


def test_a_shape_the_model_refuses_is_retried_with_the_next_closest_shape():
    f = Fake(post_status=lambda body: 400 if body["aspect_ratio"] == "9:16" else 200).install()
    data, _ = run(glbgpt.make_image("x"))
    assert [b["aspect_ratio"] for b, _h in f.posted] == ["9:16", "2:3"] and data[:3] == b"\xff\xd8\xff"


@pytest.mark.parametrize("status,kind", [(401, "key"), (403, "key"), (402, "credits"), (429, "busy"), (500, "down")])
def test_every_failure_has_a_kind_the_caller_can_act_on(status, kind):
    Fake(post_status=status).install()
    with pytest.raises(glbgpt.GlbError) as e:
        run(glbgpt.make_image("x"))
    assert e.value.kind == kind


def test_a_task_that_fails_for_its_safety_rules_says_so_and_a_slow_one_is_given_up(monkeypatch):
    Fake(statuses=["processing", "failed"]).install()
    with pytest.raises(glbgpt.GlbError) as e:
        run(glbgpt.make_image("x"))
    assert e.value.kind == "policy"
    monkeypatch.setattr(settings, "glbgpt_image_wait_s", 0)
    Fake(statuses=["processing"]).install()
    with pytest.raises(glbgpt.GlbError) as e:
        run(glbgpt.make_image("x"))
    assert e.value.kind == "slow"


def test_without_a_key_nothing_is_called(monkeypatch):
    monkeypatch.setattr(settings, "glbgpt_api_key", "  ")
    f = Fake().install()
    assert not glbgpt.configured() and not cre.available()
    with pytest.raises(glbgpt.GlbError) as e:
        run(glbgpt.make_image("x"))
    assert e.value.kind == "key" and f.calls == []


def test_a_video_must_be_a_real_mp4_and_asks_for_vertical_720p_by_default():
    f = Fake(result="https://files.glb.test/v.mp4", file=mp4()).install()
    data, credits = run(glbgpt.make_video("a slow pan over a shop", seconds=5))
    body, _ = f.posted[0]
    assert data[4:8] == b"ftyp" and body["model"] == settings.glbgpt_video_model and body["aspect_ratio"] == "9:16" and body["resolution"] == "720p" and body["duration"] == 5
    Fake(result="https://files.glb.test/v.mp4", file=b"not a video at all" * 3000).install()
    with pytest.raises(glbgpt.GlbError, match="mp4"):
        run(glbgpt.make_video("x"))


def test_only_https_result_links_are_downloaded():
    Fake(result="http://files.glb.test/out.png").install()
    with pytest.raises(glbgpt.GlbError, match="https"):
        run(glbgpt.make_image("x"))


# ---------------------------------------------------------------- the rules
def budget(**kw):
    b = {"available": True, "creditsBudget": 10000, "creditsPlan": 20000, "creditsUsed": 0, "creditsLeft": 10000, "imagesLeftMonth": 60, "imagesLeftToday": 3,
         "videosAllowed": True, "imageCredits": 150, "videoCredits": 1000}
    b.update(kw)
    return b


def plan(monkeypatch, n, style, **kw):
    monkeypatch.setattr(cre, "budget", lambda db, t, p: budget(**kw))
    return cre.plan_visuals(None, None, None, n, style)


def test_a_campaign_mixes_a_few_videos_and_as_many_pictures_as_the_credits_allow(monkeypatch):
    out = plan(monkeypatch, 14, "aivid", creditsLeft=5000)
    assert len(out["video"]) == 2 and len(out["image"]) == 12 and not set(out["video"]) & set(out["image"])      # 2 x 1000 + 12 x 150 = 3800 credits
    assert sorted(out["video"] + out["image"]) == list(range(1, 15)) and out["video"][0] > 1 and "short video" in out["why"] and "credits" in out["why"]
    assert out["video"][-1] < 14 or out["video"][0] > 1                               # not all at one end: the videos are spread


def test_pictures_only_never_make_a_video_and_a_small_budget_leaves_free_cards(monkeypatch):
    out = plan(monkeypatch, 14, "ai", creditsLeft=1000)
    assert out["video"] == [] and len(out["image"]) == 6 and "8 free designed card" in out["why"]               # 1000 // 150 = 6 pictures, the other 8 posts stay free cards
    assert plan(monkeypatch, 14, "ai", creditsLeft=100)["image"] == []
    assert plan(monkeypatch, 14, "ai", imagesLeftMonth=3)["image"] and len(plan(monkeypatch, 14, "ai", imagesLeftMonth=3)["image"]) == 3     # the monthly picture limit also counts


def test_videos_need_the_plan_and_the_switch_and_credits_left_for_pictures(monkeypatch):
    out = plan(monkeypatch, 14, "aivid", videosAllowed=False)
    assert out["video"] == [] and len(out["image"]) == 14 and "Videos are not included" in out["why"]
    out = plan(monkeypatch, 14, "aivid", creditsLeft=1200)
    assert len(out["video"]) == 1 and len(out["image"]) == 1                                                     # 1000 for the video, the 200 left make one picture
    out = plan(monkeypatch, 14, "aivid", creditsLeft=1100)
    assert out["video"] == [] and len(out["image"]) == 7                                                         # one video would leave less than a picture: pictures only
    assert len(plan(monkeypatch, 40, "aivid", creditsLeft=50000, imagesLeftMonth=600)["video"]) == eng_max_videos()      # never more than MAX_VIDEOS


def eng_max_videos() -> int:
    return cre.MAX_VIDEOS


def test_style_card_or_a_missing_key_means_free_cards_only(monkeypatch):
    assert plan(monkeypatch, 14, "card")["image"] == []
    monkeypatch.setattr(cre, "available", lambda: False)
    out = cre.plan_visuals(None, None, None, 14, "ai")
    assert out["image"] == [] and "not set up" in out["why"]


class Store:
    def __init__(self):
        self.put_calls = []

    async def put(self, tenant_id, data, ext, kind):
        self.put_calls.append((tenant_id, len(data), ext, kind))
        return f"{tenant_id}/pic.{ext}"


def bg_world(monkeypatch, **kw):
    spent, notes, store = [], [], Store()
    monkeypatch.setattr(cre, "budget", lambda db, t, p: budget(**kw))
    monkeypatch.setattr(cre, "get_storage", lambda: store)
    monkeypatch.setattr(eng, "bump_usage", lambda db, tid, tz, **inc: spent.append(inc))
    monkeypatch.setattr(eng, "tz_of", lambda db, tid: ZoneInfo("UTC"))
    monkeypatch.setattr(eng, "_notify", lambda db, tid, level, title, body="": notes.append((level, title)))
    return spent, notes, store


TENANT = SimpleNamespace(id="t1", plan_id="growth")
P = SimpleNamespace(image_daily_cap=3, image_monthly_cap=60, creativity_credits=10000)


def test_a_picture_is_stored_and_its_credits_are_counted(monkeypatch):
    spent, notes, store = bg_world(monkeypatch)

    async def make(prompt):
        assert "calm shop" in prompt and "No text" in prompt and "9:16" in prompt
        return b"jpegbytes", 141
    monkeypatch.setattr(cre.glbgpt, "make_image", make)
    key, note = run(cre.background(None, TENANT, P, {"image_prompt": "A calm shop at sunrise", "headline": "Open late"}))
    assert key == "t1/pic.jpg" and note == "" and spent == [{"images": 1, "credits": 141}] and store.put_calls == [("t1", 9, "jpg", "image")]


@pytest.mark.parametrize("kw,words", [({"imagesLeftToday": 0}, "daily limit"), ({"imagesLeftMonth": 0}, "monthly limit"), ({"creditsLeft": 100}, "credits are used up")])
def test_every_limit_becomes_a_free_card_with_a_reason_and_nothing_is_spent(monkeypatch, kw, words):
    spent, notes, store = bg_world(monkeypatch, **kw)

    async def never(prompt):
        raise AssertionError("GlobalGPT must not be called")
    monkeypatch.setattr(cre.glbgpt, "make_image", never)
    key, note = run(cre.background(None, TENANT, P, {"headline": "x"}))
    assert key == "" and words in note and "designed card" in note and spent == [] and store.put_calls == []


def test_a_campaign_ignores_the_daily_limit_but_not_the_monthly_one(monkeypatch):
    spent, _n, _s = bg_world(monkeypatch, imagesLeftToday=0)

    async def make(prompt):
        return b"x", 141
    monkeypatch.setattr(cre.glbgpt, "make_image", make)
    key, _ = run(cre.background(None, TENANT, P, {"headline": "x"}, daily=False))
    assert key and spent


def test_a_refused_key_or_no_credits_tells_the_workspace_and_a_policy_refusal_gets_a_neutral_picture(monkeypatch):
    spent, notes, _s = bg_world(monkeypatch)

    async def refused(prompt):
        raise glbgpt.GlbError("key refused", "key", 401)
    monkeypatch.setattr(cre.glbgpt, "make_image", refused)
    key, note = run(cre.background(None, TENANT, P, {"headline": "x"}))
    assert key == "" and "designed card" in note and notes == [("failed", "AI Creativity could not make a picture")] and spent == []
    calls = []

    async def policy_then_ok(prompt):
        calls.append(prompt)
        if len(calls) == 1:
            raise glbgpt.GlbError("policy", "policy")
        return b"jpg", 141
    monkeypatch.setattr(cre.glbgpt, "make_image", policy_then_ok)
    key, note = run(cre.background(None, TENANT, P, {"headline": "x", "image_prompt": "something risky"}))
    assert key and note == "" and "risky" not in calls[1] and "abstract" in calls[1] and spent == [{"images": 1, "credits": 141}]


def test_the_picture_prompt_uses_the_ai_scene_or_the_words_of_the_post():
    assert cre.image_prompt({"image_prompt": "A tea shop at night"}).startswith("A tea shop at night.")
    p = cre.image_prompt({"headline": "Open until midnight", "sub": "Fresh tea"})
    assert "Open until midnight - Fresh tea" in p and p.endswith(cre.STYLE)
    assert "background scene" in cre.image_prompt({})


# ---------------------------------------------------------------- the WhatsApp side
def test_a_video_status_is_sent_like_an_image_status_with_a_video_body(monkeypatch):
    seen = {}

    async def fake_call(method, path, body=None, timeout=None):
        seen.update(method=method, path=path, body=body, timeout=timeout)
        return {"statusId": "S1"}
    monkeypatch.setattr(wa_client, "_call", fake_call)
    out = run(wa_client.send_status_video("sess1", mp4(1000), caption="Hello", recipients=["923001112233@c.us"]))
    assert out == {"statusId": "S1"} and seen["method"] == "POST" and seen["path"] == "/sessions/sess1/status/send-video"
    assert seen["body"]["video"]["mimetype"] == "video/mp4" and seen["body"]["caption"] == "Hello" and seen["body"]["recipients"] == ["923001112233@c.us"]
    with pytest.raises(wa_client.WAError):
        run(wa_client.send_status_video("sess1", b"x" * (wa_client.MAX_MEDIA_BYTES + 1)))


def test_plan_limits_name_the_credits_and_the_videos_of_every_plan():
    for plan_id, credits, videos in (("trial", 1500, False), ("starter", 6000, False), ("growth", 20000, True)):
        lim = eng.plan_limits(plan_id)
        assert lim["creditsPerMonth"] == credits and lim["videos"] is videos
    assert eng.plan_limits("unknown")["creditsPerMonth"] == 6000


def test_a_storage_that_refuses_the_file_costs_credits_but_never_breaks_the_post(monkeypatch):
    from app.storage import StorageError
    spent, _n, _s = bg_world(monkeypatch)

    class Refusing:
        async def put(self, *a, **k):
            raise StorageError(400, "The media storage provider returned an error (400)")
    monkeypatch.setattr(cre, "get_storage", lambda: Refusing())

    async def make(prompt):
        return b"x", 141
    monkeypatch.setattr(cre.glbgpt, "make_image", make)
    key, note = run(cre.background(None, TENANT, P, {"headline": "x"}))
    assert key == "" and "could not be saved" in note and "designed card" in note and spent == [{"images": 1, "credits": 141}]

    async def clip(prompt, seconds=5):
        return mp4(), 1000
    monkeypatch.setattr(cre.glbgpt, "make_video", clip)
    p = SimpleNamespace(**{**P.__dict__, "creativity_video": True})
    assert run(cre.create_video_post(None, TENANT, p, {"headline": "x"})) is None          # the caller then makes a picture
    assert spent[-1] == {"images": 1, "credits": 1000}


# ---------------------------------------------------------------- "Write with AI": one post, not a campaign
def write_world(monkeypatch, *, image_style="card", approval_video=True, video_ok=True):
    """write_post with the database, the AI and the picture makers replaced by plain fakes. -> (calls, db)"""
    from datetime import datetime  # noqa: F401
    calls: dict = {"create": [], "video": [], "ideas": []}
    profile = SimpleNamespace(image_style=image_style, templates="gradient,bold", button_text="Message us", button_link="wa", creativity_video=approval_video)
    monkeypatch.setattr(eng, "get_profile", lambda db, tid: profile)
    monkeypatch.setattr(eng.access, "trial_expired", lambda t: False)

    async def ideas(db, tenant, prompt="", count=1):
        calls["ideas"].append((prompt, count))
        return [{"headline": "Fresh tea", "sub": "Brewed daily", "badge": "", "cta": "", "caption": "Come in", "imagePrompt": "a tea shop at dawn"}]
    monkeypatch.setattr(eng, "make_ideas", ideas)

    async def create(db, tenant, data, **kw):
        calls["create"].append((data, kw))
        return SimpleNamespace(error="", scheduled_at=None, id="p1")
    monkeypatch.setattr(eng, "create_post", create)

    async def video(db, tenant, p, f, **kw):
        calls["video"].append(f)
        return SimpleNamespace(error="", scheduled_at=None, id="v1") if video_ok else None
    monkeypatch.setattr(cre, "create_video_post", video)
    db = SimpleNamespace(commit=lambda: None, refresh=lambda x: None)
    return calls, db


def test_write_with_ai_follows_the_creativity_setting_unless_the_owner_chose_for_this_post(monkeypatch):
    for image_style, visual, want in (("card", "auto", "card"), ("ai", "auto", "ai"), ("mixed", "auto", "ai"), ("ai", "card", "card"), ("card", "picture", "ai")):
        calls, db = write_world(monkeypatch, image_style=image_style)
        s = run(eng.write_post(db, TENANT, "", None, visual))
        (data, kw), = calls["create"]
        assert kw["style"] == want, (image_style, visual)
        assert data["headline"] == "Fresh tea" and data["image_prompt"] == "a tea shop at dawn" and data["btn_link"] == "wa" and data["cta"] == "Message us" and data["kind"] == "image"
        assert s.scheduled_at is None


def test_write_with_ai_uses_the_owners_prompt_and_keeps_the_day_that_was_clicked(monkeypatch):
    from datetime import datetime, timedelta, timezone
    calls, db = write_world(monkeypatch)
    day = datetime.now(timezone.utc) + timedelta(days=3)
    s = run(eng.write_post(db, TENANT, "  a 20% offer on Friday  ", day, "auto"))
    assert calls["ideas"] == [("a 20% offer on Friday", 1)] and calls["create"][0][0]["mode"] == "prompt" and calls["create"][0][0]["prompt"] == "a 20% offer on Friday"
    assert s.scheduled_at == day                        # a draft that shows on the calendar, never posted by itself
    assert calls["create"][0][1].get("action", "draft") == "draft"
    calls, db = write_world(monkeypatch)
    run(eng.write_post(db, TENANT, "", None, "auto"))
    assert calls["create"][0][0]["mode"] == "ai"


def test_write_with_ai_refuses_what_makes_no_sense_and_forgets_a_day_that_is_gone(monkeypatch):
    from datetime import datetime, timedelta, timezone
    calls, db = write_world(monkeypatch)
    with pytest.raises(eng.StatusError) as e:
        run(eng.write_post(db, TENANT, "", None, "hologram"))
    assert e.value.status == 422
    with pytest.raises(eng.StatusError) as e:
        run(eng.write_post(db, TENANT, "", datetime.now(timezone.utc) + timedelta(days=60), "auto"))
    assert e.value.status == 422 and calls["ideas"] == []                 # refused before the AI was asked (nothing spent)
    s = run(eng.write_post(db, TENANT, "", datetime.now(timezone.utc) - timedelta(days=2), "auto"))
    assert s.scheduled_at is None                                          # a past day: a draft without a time
    monkeypatch.setattr(eng.access, "trial_expired", lambda t: True)
    with pytest.raises(eng.StatusError) as e:
        run(eng.write_post(db, TENANT, "", None, "auto"))
    assert e.value.status == 402


def test_write_with_ai_makes_a_video_when_asked_and_a_picture_when_it_cannot(monkeypatch):
    calls, db = write_world(monkeypatch)
    s = run(eng.write_post(db, TENANT, "", None, "video"))
    assert s.id == "v1" and calls["create"] == [] and calls["video"][0]["image_prompt"] == "a tea shop at dawn"
    calls, db = write_world(monkeypatch, video_ok=False)
    s = run(eng.write_post(db, TENANT, "", None, "video"))
    assert calls["create"][0][1]["style"] == "ai" and "picture was made instead" in s.error


def test_the_misspelled_key_name_in_a_dev_env_file_still_works(monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("GLBGPT_API_KEY", raising=False)
    monkeypatch.setenv("GLBPT_API_KEY", "sk-glb-typo")
    assert Settings(_env_file=None).glbgpt_api_key == "sk-glb-typo"          # type: ignore[call-arg]
    monkeypatch.setenv("GLBGPT_API_KEY", "sk-glb-right")
    assert Settings(_env_file=None).glbgpt_api_key == "sk-glb-right"         # type: ignore[call-arg]


def test_the_defaults_match_what_globalgpt_charges():
    assert settings.glbgpt_image_model == "gpt-image-2.6" and settings.glbgpt_image_credits == 90 and settings.glbgpt_video_credits == 700


# ---------------------------------------------------------------- voice-over
def test_a_voice_line_is_one_text_to_speech_task_with_the_voice_in_metadata_and_urdu_uses_the_v3_model():
    f = Fake(result="https://files.glb.test/voice.mp3", file=b"ID3" + b"\x00" * 4000, post={"id": "t1", "status": "queued", "credits_reserved": 141}).install()
    data, credits = run(glbgpt.make_voice("Automate the busywork.", "en_f"))
    body, headers = f.posted[0]
    assert body["model"] == "eleven_v4_turbo" and body["prompt"] == "Automate the busywork." and body["metadata"] == {"voice_id": glbgpt.VOICES["en_f"][1]} and data.startswith(b"ID3") and credits == 141      # the credits are what GlobalGPT's task says (the fake says 141)
    assert len(headers["idempotency-key"]) == 32
    run(glbgpt.make_voice("کام کو آسان بنائیں", "ur_m"))
    body2, _h = f.posted[1]
    assert body2["model"] == "eleven-v3" and body2["metadata"]["language_code"] == "ur" and body2["metadata"]["voice_id"] == glbgpt.VOICES["ur_m"][1]
    run(glbgpt.make_voice("again", "no-such-voice"))                                      # an unknown key falls back to the default narrator, never to a crash
    assert f.posted[2][0]["model"] == "eleven_v4_turbo"


def test_an_empty_line_or_a_broken_audio_file_is_refused_and_the_price_follows_the_characters():
    Fake(result="https://files.glb.test/voice.mp3", file=b"tiny").install()
    with pytest.raises(glbgpt.GlbError, match="not usable"):
        run(glbgpt.make_voice("Hello", "en_m"))
    with pytest.raises(glbgpt.GlbError, match="no text"):
        run(glbgpt.make_voice("   ", "en_m"))
    assert glbgpt.voice_credits("en_f", "x" * 1000) == 165 and glbgpt.voice_credits("ur_m", "x" * 1000) == 330 and glbgpt.voice_credits("en_f", "x") == 1
