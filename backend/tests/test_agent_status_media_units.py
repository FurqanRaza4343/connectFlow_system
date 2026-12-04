"""Agents (MCP) and the Status media powers: web photos, AI pictures, story video and sending a draft. No database, no network, no real AI: the routes are called directly with a fake session.
What is proven: nothing that costs credits or reaches people happens on the agent's word alone (the owner's approval is bound to the exact arguments and works once), the server prices and limits
everything itself, groups need their own permission, and a queued job survives what a worker can meet (busy workspace, a failed make, a pause)."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from app import agent_access, agent_jobs, status_agent, status_engine as eng
from app.config import settings
from app.models import AgentApproval, AgentJob
from app.oauth import keys
from app.routers import agent as ar


@pytest.fixture(autouse=True)
def _cfg(monkeypatch):
    monkeypatch.setattr(settings, "oauth_signing_key_b64", keys.generate_b64())
    monkeypatch.setattr(settings, "public_app_url", "https://cf.example.test")
    monkeypatch.setattr(settings, "agent_assertion_secret", "x" * 40)


def run(c):
    return asyncio.run(c)


class FakeDB:
    def __init__(self, scopes=("status:make", "status:post", "status:draft", "chats:send")):
        self.info = {"agent": NS(grant_id="g1", scopes=set(scopes))}
        self.rows: dict = {}
        self.added: list = []

    def add(self, x):
        if getattr(x, "id", None) is None:
            x.id = f"id{len(self.added) + 1}"
        self.added.append(x)
        self.rows[x.id] = x

    def get(self, model, key):
        return self.rows.get(key)

    def commit(self):
        pass

    def refresh(self, x):
        pass

    def rollback(self):
        pass

    def approvals(self):
        return [x for x in self.added if isinstance(x, AgentApproval)]


CTX = NS(tenant=NS(id="t1", logo_data=None, name="Acme"), user=NS(id="u1"), role="operator")
VIDEO = {"idea": {"headline": "Your AI chatbot"}, "style_anchor": "A Lahore office, warm light",
         "scenes": [{"title": "Problem", "prompt": "a worried owner at a desk", "seconds": 5, "say": "Too many customer questions?"},
                    {"title": "Answer", "prompt": "a phone showing chat bubbles", "seconds": 5, "say": "Let a chatbot reply for you."}],
         "outro": {"headline": "Acme", "cta": "Message us", "contact": "acme.pk", "say": "Message us today"}}


@pytest.fixture
def world(monkeypatch):
    queued: list = []
    monkeypatch.setattr(ar.studio, "_context", lambda db, t: (NS(), NS(accent="#f59e0b"), "Acme"))
    monkeypatch.setattr(ar.cre, "budget", lambda db, t, p: {"available": True, "videosAllowed": True, "creditsLeft": 5000, "imageCredits": 90, "imagesLeftToday": 5, "imagesLeftMonth": 50})
    monkeypatch.setattr(ar.studio, "limits", lambda db, t, p, k: {"creditsLeft": 5000, "problem": "", "maxImages": 3, "imageCredits": 90})
    monkeypatch.setattr(ar.video_compose, "available", lambda: True)
    monkeypatch.setattr(ar.video_compose, "logo_png", lambda data: None)
    monkeypatch.setattr(ar.se, "pick_template", lambda idea, p, seed=None: "gradient")
    monkeypatch.setattr(ar.agent_jobs, "enqueue", lambda db, tid, gid, kind, payload: queued.append((kind, payload)) or NS(id="job1"))
    return NS(queued=queued)


def video_body(**over):
    return ar.MakeVideoIn(**{"plan": VIDEO, "voice": "en_f", "brand": "name", **over})


def approve_last(db):
    r = db.approvals()[-1]
    r.status, r.expires_at = "approved", datetime.now(timezone.utc) + timedelta(minutes=5)
    return r


# ---------------------------------------------------------------- story video
def test_a_video_asks_the_owner_first_with_the_plan_the_lines_and_the_price_then_runs_once_after_approval(world):
    db = FakeDB()
    first = run(ar.status_make_video(video_body(), CTX, db))
    assert first["status"] == "needs_human_approval" and first["approval_url"].startswith("https://cf.example.test/#approve?c=") and world.queued == []        # nothing is made before the owner agrees
    ap = db.approvals()[0]
    d = ap.details
    assert ap.action == "status_video" and d["credits"] > 0 and d["creditsLeft"] == 5000 and ("Voice", "English voice (woman)") in [tuple(x) for x in d["facts"]]
    assert "Too many customer questions?" in " ".join(d["sections"][0]["items"]) and "Message us today" not in str(d["sections"][0]["items"][:2])           # the spoken lines are shown to the person who approves
    assert agent_access_role("status_video") == "operator"
    approve_last(db)
    out = run(ar.status_make_video(video_body(approval_id=ap.id), CTX, db))
    assert out["status"] == "queued" and out["job_id"] == "job1" and world.queued[0][0] == "video" and world.queued[0][1]["voice"] == "en_f" and world.queued[0][1]["brand"] == "name"
    again = run(ar.status_make_video(video_body(approval_id=ap.id), CTX, db))                                  # the approval is used up
    assert again["status"] == "needs_human_approval" and len(world.queued) == 1


def agent_access_role(action):
    return ar.APPROVAL_ROLE[action]


def test_an_approval_is_bound_to_the_exact_plan_so_a_changed_prompt_or_voice_needs_a_new_one(world):
    db = FakeDB()
    run(ar.status_make_video(video_body(), CTX, db))
    ap = approve_last(db)
    other = {**VIDEO, "scenes": [{**VIDEO["scenes"][0], "prompt": "something else entirely"}, VIDEO["scenes"][1]]}
    assert run(ar.status_make_video(video_body(plan=other, approval_id=ap.id), CTX, db))["status"] == "needs_human_approval"
    assert run(ar.status_make_video(video_body(voice="ur_m", approval_id=ap.id), CTX, db))["status"] == "needs_human_approval"
    assert world.queued == []


def test_the_server_prices_and_limits_the_video_itself(world, monkeypatch):
    db = FakeDB()
    with pytest.raises(eng.StatusError, match="at most 24 seconds|add up to"):
        run(ar.status_make_video(video_body(plan={**VIDEO, "scenes": [{**VIDEO["scenes"][0], "seconds": 8}] * 4 + []}), CTX, db))             # 4 x 8 = 32 s
    monkeypatch.setattr(ar.cre, "budget", lambda db, t, p: {"available": True, "videosAllowed": True, "creditsLeft": 100, "imageCredits": 90})
    with pytest.raises(eng.StatusError, match="only 100 are left"):
        run(ar.status_make_video(video_body(), CTX, db))
    monkeypatch.setattr(ar.cre, "budget", lambda db, t, p: {"available": True, "videosAllowed": False, "creditsLeft": 5000})
    with pytest.raises(eng.StatusError, match="not included"):
        run(ar.status_make_video(video_body(), CTX, db))
    monkeypatch.setattr(ar.cre, "budget", lambda db, t, p: {"available": True, "videosAllowed": True, "creditsLeft": 5000})
    long = {**VIDEO, "scenes": [{**VIDEO["scenes"][0], "say": "word " * 14}, VIDEO["scenes"][1]]}
    with pytest.raises(eng.StatusError, match="Scene 1.*fits about"):
        run(ar.status_make_video(video_body(plan=long), CTX, db))                                               # a line must fit its scene, like in the app
    assert db.approvals() == []


def test_a_logo_that_is_not_there_becomes_the_company_name_and_silence_drops_the_lines(world):
    db = FakeDB()
    run(ar.status_make_video(video_body(brand="logo", voice="none"), CTX, db))
    d = db.approvals()[0].details
    assert ("Branding", "your company name") in [tuple(x) for x in d["facts"]] and ("Voice", "no voice (silent)") in [tuple(x) for x in d["facts"]] and "says:" not in str(d["sections"])


# ---------------------------------------------------------------- AI pictures
def test_pictures_are_priced_asked_once_and_queued_after_approval(world):
    db = FakeDB()
    body = ar.MakePicturesIn(idea={"headline": "Chat with customers"}, images=[{"title": "A", "prompt": "phone with chat bubbles"}, {"title": "B", "prompt": "a team at laptops"}], branded=True)
    first = run(ar.status_make_pictures(body, CTX, db))
    ap = db.approvals()[0]
    assert first["status"] == "needs_human_approval" and ap.action == "status_pictures" and ap.details["credits"] == 180 and "phone with chat bubbles" in str(ap.details["sections"])
    approve_last(db)
    out = run(ar.status_make_pictures(ar.MakePicturesIn(**{**body.model_dump(), "approval_id": ap.id}), CTX, db))
    assert out["status"] == "queued" and world.queued[0][0] == "pictures" and len(world.queued[0][1]["images"]) == 2 and world.queued[0][1]["template"] == "gradient"


def test_more_pictures_than_the_limits_allow_are_refused_not_silently_cut(world, monkeypatch):
    monkeypatch.setattr(ar.studio, "limits", lambda db, t, p, k: {"creditsLeft": 100, "problem": "", "maxImages": 1, "imageCredits": 90})
    body = ar.MakePicturesIn(idea={"headline": "H"}, images=[{"prompt": "one picture"}, {"prompt": "two pictures"}])
    with pytest.raises(eng.StatusError, match="At most 1"):
        run(ar.status_make_pictures(body, CTX, FakeDB()))
    monkeypatch.setattr(ar.studio, "limits", lambda db, t, p, k: {"creditsLeft": 0, "problem": "The daily limit of AI pictures is reached", "maxImages": 0, "imageCredits": 90})
    with pytest.raises(eng.StatusError, match="daily limit"):
        run(ar.status_make_pictures(body, CTX, FakeDB()))
    with pytest.raises(HTTPException):
        run(ar.status_make_pictures(ar.MakePicturesIn(idea={"headline": ""}, images=[{"prompt": "a picture"}]), CTX, FakeDB()))        # no headline: no finished post to judge


# ---------------------------------------------------------------- sending a draft
def post(kind="image", state="draft"):
    return NS(id="p1", kind=kind, state=state, headline="Smarter business", caption="Practical AI")


@pytest.fixture
def sending(monkeypatch):
    sent: list = []
    monkeypatch.setattr(ar.se, "get_post", lambda db, tid, pid: post())
    monkeypatch.setattr(ar.pub, "audience_view", lambda db, t, iid, ids: {"instanceId": iid, "number": "Main", "warnings": ["Dry-run is ON"], "targets": [{"chatId": c, "name": f"Group {c}", "kind": "group", "skip": c == "b@g.us"} for c in ids]})

    async def fake_publish(db, t, uid, **kw):
        sent.append(kw)
        return {"ok": True, "destination": kw["destination"], "when": "now", "status": None, "groups": {"ok": True}}
    monkeypatch.setattr(ar.pub, "publish", fake_publish)
    return sent


def publish_body(**over):
    return ar.PublishIn(**{"post_id": "p1", "destination": "both", "instance_id": "i1", "chat_ids": ["a@g.us", "b@g.us"], **over})


def test_groups_need_their_own_permission_and_a_video_never_goes_to_them(sending, monkeypatch):
    with pytest.raises(HTTPException) as e:
        run(ar.status_publish(publish_body(), CTX, FakeDB(scopes=("status:post",))))
    assert e.value.status_code == 403 and "chats:send" in e.value.detail
    run(ar.status_publish(publish_body(destination="status", chat_ids=[]), CTX, FakeDB(scopes=("status:post",))))                      # the Status alone needs no chat permission
    monkeypatch.setattr(ar.se, "get_post", lambda db, tid, pid: post(kind="video"))
    with pytest.raises(eng.StatusError, match="only go to the Status"):
        run(ar.status_publish(publish_body(), CTX, FakeDB()))
    monkeypatch.setattr(ar.se, "get_post", lambda db, tid, pid: post(state="posted"))
    with pytest.raises(eng.StatusError, match="cannot be sent again"):
        run(ar.status_publish(publish_body(), CTX, FakeDB()))
    monkeypatch.setattr(ar.se, "get_post", lambda db, tid, pid: post())
    with pytest.raises(eng.StatusError, match="at least one group"):
        run(ar.status_publish(publish_body(chat_ids=[]), CTX, FakeDB()))


def test_sending_asks_the_owner_with_the_chats_named_and_happens_once_with_exactly_what_was_approved(sending):
    db = FakeDB()
    first = run(ar.status_publish(publish_body(), CTX, db))
    ap = db.approvals()[0]
    assert first["status"] == "needs_human_approval" and sending == [] and ap.action == "status_publish"
    d = ap.details
    assert d["postId"] == "p1" and "Group a@g.us (group)" in d["sections"][0]["items"] and "skipped: only admins can post" in d["sections"][0]["items"][1] and d["warnings"] == ["Dry-run is ON"]
    approve_last(db)
    out = run(ar.status_publish(publish_body(approval_id=ap.id), CTX, db))
    assert out["ok"] is True and sending == [{"post_id": "p1", "destination": "both", "when": None, "instance_id": "i1", "chat_ids": ["a@g.us", "b@g.us"]}]
    assert run(ar.status_publish(publish_body(approval_id=ap.id), CTX, db))["status"] == "needs_human_approval" and len(sending) == 1             # used up
    # another chat list, another time or another post is another approval
    ap2 = db.approvals()[-1]
    approve_last(db)
    assert run(ar.status_publish(publish_body(chat_ids=["a@g.us"], approval_id=ap2.id), CTX, db))["status"] == "needs_human_approval"
    soon = datetime.now(timezone.utc) + timedelta(days=2)
    assert run(ar.status_publish(publish_body(when=soon, approval_id=ap2.id), CTX, db))["status"] == "needs_human_approval" and len(sending) == 1


def test_a_time_within_a_minute_means_now_and_a_later_time_is_kept(sending):
    db = FakeDB()
    run(ar.status_publish(publish_body(when=datetime.now(timezone.utc) + timedelta(seconds=20)), CTX, db))
    a = db.approvals()[0]
    approve_last(db)
    run(ar.status_publish(publish_body(when=datetime.now(timezone.utc) + timedelta(seconds=20), approval_id=a.id), CTX, db))
    assert sending[0]["when"] is None
    later = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    run(ar.status_publish(publish_body(when=later), CTX, db))
    b = db.approvals()[-1]
    approve_last(db)
    run(ar.status_publish(publish_body(when=later, approval_id=b.id), CTX, db))
    assert sending[1]["when"] == later


# ---------------------------------------------------------------- jobs
class JobDB(FakeDB):
    def __init__(self, job, tenant=NS(id="t1")):
        super().__init__()
        self.rows = {job.id: job, "t1": tenant}
        self.job = job
        self.added = []

    def get(self, model, key):
        return self.rows.get(key)


def job(kind="video", **payload):
    return AgentJob(id="j1", tenant_id="t1", kind=kind, payload=payload or VIDEO | {"voice": "none", "brand": "name"}, status="running", attempts=1)


@pytest.fixture
def jobs(monkeypatch):
    state = NS(db=None, thumbs={}, lock_busy=False, made=[])

    class Ctx:
        def __enter__(self):
            return state.db

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(agent_jobs, "SessionLocal", lambda: Ctx())
    monkeypatch.setattr(agent_jobs, "rds", NS(set=lambda k, v, ex=None: state.thumbs.__setitem__(k, v), exists=lambda k: False))

    class Lock:
        async def __aenter__(self):
            if state.lock_busy:
                raise eng.StatusError(409, "Another generation is running for this workspace. Wait for it to finish.")

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(agent_jobs.status_agent, "spend_lock", lambda tid: Lock())
    monkeypatch.setattr(agent_jobs.status_agent, "_post_card", lambda s: {"id": s.id, "headline": "H"})
    return state


def test_a_finished_video_job_keeps_the_draft_the_plan_and_the_next_step(jobs, monkeypatch):
    j = job()
    jobs.db = JobDB(j)

    async def make(db, t, plan):
        jobs.made.append(plan)
        return NS(id="post9")
    monkeypatch.setattr(agent_jobs.vs, "make_story_video", make)
    run(agent_jobs.run_job("j1"))
    assert j.status == "done" and j.result["post"]["id"] == "post9" and j.result["scenes"] == 2 and j.result["voice"] == "none" and "cf_status_publish" in j.result["next"] and j.finished_at
    assert agent_jobs.job_out(j)["status"] == "done"


def test_a_busy_workspace_keeps_the_job_in_the_line_and_a_failed_make_is_reported_not_retried_blindly(jobs, monkeypatch):
    j = job()
    jobs.db = JobDB(j)
    jobs.lock_busy = True
    run(agent_jobs.run_job("j1"))
    assert j.status == "queued" and j.claimed_at is None and j.attempts == 0                                      # waits; the attempt is not used up
    jobs.lock_busy = False
    j.status, j.attempts = "running", 1

    async def boom(db, t, plan):
        raise eng.StatusError(402, "This video needs about 2000 credits and only 100 are left")
    monkeypatch.setattr(agent_jobs.vs, "make_story_video", boom)
    run(agent_jobs.run_job("j1"))
    assert j.status == "failed" and "only 100 are left" in j.error
    j.status = "running"

    async def crash(db, t, plan):
        raise RuntimeError("secret internal detail")
    monkeypatch.setattr(agent_jobs.vs, "make_story_video", crash)
    run(agent_jobs.run_job("j1"))
    assert j.status == "failed" and "secret" not in j.error and "unexpected" in j.error                           # an unexpected error never leaks its text to the agent
    j.status = "done"
    j.result = {"keep": 1}
    run(agent_jobs.run_job("j1"))                                                                                 # only a claimed (running) job is ever made
    assert j.result == {"keep": 1}


def test_picture_jobs_keep_the_finished_post_previews_for_the_agent(jobs, monkeypatch):
    j = job("pictures", idea={"headline": "H"}, images=[{"title": "A", "prompt": "a phone with chat bubbles"}], branded=True, template="gradient", round=0)
    jobs.db = JobDB(j)

    async def make(db, t, pl, count, **kw):
        return {"candidates": [{"id": "c1", "title": "A", "thumb": "data:image/jpeg;base64,AAAA", "credits": 90}], "note": "", "ttlMinutes": 120}
    monkeypatch.setattr(agent_jobs.studio, "make_pictures", make)
    run(agent_jobs.run_job("j1"))
    assert j.status == "done" and j.result["candidates"] == [{"id": "c1", "title": "A"}] and jobs.thumbs["status:cand:t1:c1:thumb"] == "data:image/jpeg;base64,AAAA"
    assert "thumb" not in str(j.result)                                                                           # the 50 KB preview is not stored in the database row


def test_at_most_three_open_jobs_per_workspace_and_the_kill_switch(monkeypatch):
    class Q:
        def __init__(self, n):
            self.n = n

        def filter(self, *a):
            return self

        def count(self):
            return self.n
    open_db = NS(query=lambda m: Q(3), add=lambda x: None, commit=lambda: None, refresh=lambda x: None)
    with pytest.raises(eng.StatusError, match="3 jobs"):
        agent_jobs.enqueue(open_db, "t1", "g1", "video", {})
    ok_db = NS(query=lambda m: Q(2), add=lambda x: None, commit=lambda: None, refresh=lambda x: None)
    assert agent_jobs.enqueue(ok_db, "t1", "g1", "video", {"a": 1}).kind == "video"
    monkeypatch.setattr(agent_jobs, "rds", NS(exists=lambda k: k == agent_jobs.PAUSE_KEY))
    assert agent_jobs.paused() is True
    monkeypatch.setattr(agent_jobs, "rds", NS(exists=lambda k: False))
    assert agent_jobs.paused() is False


# ---------------------------------------------------------------- the door
def test_the_new_routes_are_allow_listed_with_the_right_scope_and_caps():
    need, caps = agent_access.AGENT_ROUTES, agent_access.DAILY_CAPS
    assert need[("POST", "/api/agent/status/pictures")] == "status:make" and need[("POST", "/api/agent/status/video")] == "status:make"
    assert need[("POST", "/api/agent/status/publish")] == "status:post" and need[("POST", "/api/agent/status/web-pictures")] == "status:draft" and need[("POST", "/api/agent/status/candidates/save")] == "status:draft"
    assert need[("GET", "/api/agent/status/jobs/{job_id}")] == "status:read" and need[("GET", "/api/agent/status/candidates/{cid}/image")] == "status:read"
    assert all(k in caps for k in (("POST", "/api/agent/status/pictures"), ("POST", "/api/agent/status/video"), ("POST", "/api/agent/status/publish"), ("POST", "/api/agent/status/web-pictures")))
    assert status_agent.spend_lock                                                                                  # the job worker uses the same one-generation-at-a-time lock as the app agent
