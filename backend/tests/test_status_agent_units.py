"""The Status agent (AG-UI): the wire format, the rules read from the conversation (approvals, answers), the checks before a card is shown, and a whole run with a scripted model.
No database, no network, no real AI: the model, the budget and the tools are fakes."""
import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from app import ai, status_agent as ag, status_creativity as cre, status_publish as pub, status_studio as studio, video_compose, webpics
from app import status_engine as eng
from app.models import StatusPost

REAL_EXEC = ag.exec_tool          # the `world` fixture replaces ag.exec_tool with a fake; a few tests need the real one


def run(c):
    return asyncio.run(c)


def tc(id_, name, **args):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def asst(id_, calls=None, text=""):
    return {"id": f"a-{id_}", "role": "assistant", "content": text, **({"toolCalls": calls} if calls else {})}


def tool(call_id, **content):
    return {"id": f"t-{call_id}", "role": "tool", "toolCallId": call_id, "content": json.dumps(content)}


def user(text):
    return {"id": f"u-{text[:6]}", "role": "user", "content": text}


# ---------------------------------------------------------------- the wire
def test_an_event_is_one_data_line_with_camel_case_json_and_a_blank_line():
    s = ag.sse({"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "Salam ✓"})
    assert s.startswith("data: ") and s.endswith("\n\n") and "\n" not in s[:-2]
    ev = json.loads(s[6:])
    assert ev["type"] == "TEXT_MESSAGE_CONTENT" and ev["messageId"] == "m1" and ev["delta"] == "Salam ✓" and isinstance(ev["timestamp"], int)


def test_the_history_keeps_what_the_agent_understands_and_drops_unanswered_tool_calls():
    msgs = [{"role": "system", "content": "x"}, user("hi"), {"role": "assistant", "content": "", "toolCalls": [tc("c1", "ask_user", question="q", kind="free"), tc("c2", "ask_user", question="q2", kind="free")]},
            tool("c1", answer="ok"), {"role": "tool", "content": "orphan", "toolCallId": "zzz"}, {"role": "activity", "content": {}}, {"role": "user", "content": [{"type": "text", "text": "list text"}]}, "garbage"]
    h = ag.clean_history(msgs)
    assert [m["role"] for m in h] == ["user", "assistant", "tool", "user"]
    assert [c["id"] for c in h[1]["toolCalls"]] == ["c1"] and h[3]["content"] == "list text"          # c2 had no answer, the orphan and the system message are gone
    oa = ag.to_openai(h)
    assert oa[1]["tool_calls"][0]["function"]["name"] == "ask_user" and oa[2] == {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"answer": "ok"})}


# ---------------------------------------------------------------- the approval rules
PAY = {"idea": {"headline": "H"}, "images": [{"title": "A", "prompt": "p"}]}


def approved(call_id="ap1", kind="pictures", payload=PAY, ok=True):
    return [asst(call_id, [tc(call_id, "approve", kind=kind, title="t", payload={})]), tool(call_id, approved=ok, payload=payload)]


def test_an_approval_is_valid_until_it_is_used_or_the_owner_says_something_new():
    h = [user("make pictures"), *approved()]
    assert ag.find_approval(h, "pictures") == PAY
    assert ag.find_approval(h, "video") is None                                         # another kind
    assert ag.find_approval([user("x"), *approved(ok=False)], "pictures") is None       # Change / cancel pressed
    assert ag.find_approval([*h, user("actually make it blue")], "pictures") is None    # the owner spoke after approving
    used = [*h, asst("g1", [tc("g1", "generate_pictures")]), tool("g1", ok=True)]
    assert ag.find_approval(used, "pictures") is None and ag.latest_payload(used, "pictures") == PAY      # one approval pays for one generation; the plan is still known
    again = [*used, *approved("ap2", payload={"idea": {"headline": "H2"}, "images": []})]
    assert ag.find_approval(again, "pictures")["idea"]["headline"] == "H2"              # a new approval works again


def test_the_edited_payload_of_the_owner_is_what_counts():
    h = [user("go"), asst("ap1", [tc("ap1", "approve", kind="pictures", title="t", payload={"images": [{"prompt": "model wrote this"}]})]),
         tool("ap1", approved=True, payload={"idea": {"headline": "H"}, "images": [{"title": "A", "prompt": "owner edited this"}]})]
    assert ag.find_approval(h, "pictures")["images"][0]["prompt"] == "owner edited this"


def test_answers_and_the_length_the_owner_chose():
    h = [user("video"), asst("q1", [tc("q1", "ask_user", question="how long", kind="video_length")]), tool("q1", answer="About 15 seconds"),
         asst("q2", [tc("q2", "ask_user", question="logo?", kind="logo")]), tool("q2", answer="No logo")]
    assert ag.answer_of(h, "video_length") == "About 15 seconds" and ag.answer_of(h, "logo") == "No logo" and ag.answer_of(h, "language") is None
    assert ag.asked_seconds("About 15 seconds") == 15 and ag.asked_seconds("10-20 s") == 20 and ag.asked_seconds("short") is None
    assert ag.count_calls(h, "ask_user") == 2


# ---------------------------------------------------------------- the checks before a card is shown
BUDGET = {"creditsLeft": 5000, "imageCredits": 90, "imagesLeftToday": 5, "videosAllowed": True, "maxImages": 3, "problem": ""}
VIDEO = {"idea": {"headline": "Shaadi catering"}, "style_anchor": "A Lahore wedding hall, warm light", "logo": True, "outro": {"headline": "Acme", "cta": "Message us"},
         "scenes": [{"title": "Problem", "prompt": "a worried host", "seconds": 5}, {"title": "Food", "prompt": "chefs plating", "seconds": 5}, {"title": "Joy", "prompt": "guests smiling", "seconds": 5}]}


@pytest.fixture
def ffmpeg(monkeypatch):
    monkeypatch.setattr(video_compose, "available", lambda: True)


def pic_hist(branding="Branded: headline + logo + brand colours on the picture", logo="Yes, add my logo"):
    h = [user("pictures banao")]
    if branding:
        h += [asst("b1", [tc("b1", "ask_user", question="how should it look", kind="branding")]), tool("b1", answer=branding)]
    if logo:
        h += [asst("b2", [tc("b2", "ask_user", question="logo?", kind="logo")]), tool("b2", answer=logo)]
    return h


def video_hist(length="About 15 seconds", logo="Yes, add my logo", voice="No voice (silent)"):
    h = [user("make a video"), asst("q1", [tc("q1", "ask_user", question="how long", kind="video_length")]), tool("q1", answer=length)]
    if voice:
        h += [asst("q3", [tc("q3", "ask_user", question="voice-over?", kind="voice")]), tool("q3", answer=voice)]
    if logo:
        h += [asst("q2", [tc("q2", "ask_user", question="logo?", kind="logo")]), tool("q2", answer=logo)]
    return h


def test_a_video_card_needs_the_length_question_first_and_the_logo_question_when_there_is_a_logo(ffmpeg):
    args = {"kind": "video", "title": "t", "payload": VIDEO}
    _a, why = ag.prepare_frontend_call("approve", args, [user("video")], has_logo=True, budget=BUDGET, state={})
    assert "how long" in why
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(logo=None), has_logo=True, budget=BUDGET, state={})
    assert "logo" in why
    out, why = ag.prepare_frontend_call("approve", args, video_hist(), has_logo=True, budget=BUDGET, state={})
    assert why == "" and out["totalSeconds"] == 15 and out["credits"] == 3 * cre.video_credits_for(5) and out["payload"]["logo"] is True           # the credits are the server's own number
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(logo=None), has_logo=False, budget=BUDGET, state={})
    assert "NO logo" in why and "Upload" in why                                                                  # no logo uploaded: the owner is still asked (the page offers an upload)
    out, why = ag.prepare_frontend_call("approve", args, video_hist(logo="Continue without a logo"), has_logo=False, budget=BUDGET, state={})
    assert why == "" and out["payload"]["logo"] is False                                                         # no logo in the workspace: never on the video
    out, why = ag.prepare_frontend_call("approve", args, video_hist(logo="No logo"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["logo"] is False                                                                      # the owner said no


def test_a_video_plan_must_fit_the_length_the_owner_asked_for_and_the_credits_and_the_plan(ffmpeg, monkeypatch):
    args = {"kind": "video", "title": "t", "payload": VIDEO}
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(length="About 8 seconds"), has_logo=True, budget=BUDGET, state={})
    assert "8 seconds" in why and "15" in why
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(), has_logo=True, budget={**BUDGET, "creditsLeft": 1000}, state={})
    assert "credits" in why and "1000" in why
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(), has_logo=True, budget={**BUDGET, "videosAllowed": False}, state={})
    assert "not allowed" in why
    one = {**args, "payload": {**VIDEO, "scenes": VIDEO["scenes"][:1]}}
    _a, why = ag.prepare_frontend_call("approve", one, video_hist(length="5 seconds"), has_logo=True, budget=BUDGET, state={})
    assert "2-4 scenes" in why
    monkeypatch.setattr(video_compose, "available", lambda: False)
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(), has_logo=True, budget=BUDGET, state={})
    assert "not installed" in why


def test_a_pictures_card_needs_the_branding_and_logo_answers_and_is_cut_to_the_limits_and_priced_by_the_server():
    args = {"kind": "pictures", "title": "t", "payload": {"idea": {"headline": "H"}, "images": [{"title": str(i), "prompt": f"p{i}"} for i in range(3)]}}
    _a, why = ag.prepare_frontend_call("approve", args, [user("x")], has_logo=True, budget=BUDGET, state={})
    assert "kind=branding" in why                                                                              # how the post looks is asked first
    _a, why = ag.prepare_frontend_call("approve", args, pic_hist(logo=None), has_logo=True, budget=BUDGET, state={})
    assert "kind=logo" in why
    _a, why = ag.prepare_frontend_call("approve", args, pic_hist(logo=None), has_logo=False, budget=BUDGET, state={})
    assert "NO logo" in why and "Upload" in why
    out, why = ag.prepare_frontend_call("approve", args, pic_hist(), has_logo=True, budget={**BUDGET, "maxImages": 2}, state={})
    assert why == "" and len(out["payload"]["images"]) == 2 and out["credits"] == 180 and out["payload"]["branded"] is True and out["hasLogo"] is True
    out, why = ag.prepare_frontend_call("approve", args, pic_hist(branding="Picture only"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["branded"] is False                                                                  # the owner chose the picture alone
    _a, why = ag.prepare_frontend_call("approve", args, pic_hist(), has_logo=False, budget={**BUDGET, "maxImages": 0, "problem": "daily limit"}, state={})
    assert "daily limit" in why and "free card" in why
    _a, why = ag.prepare_frontend_call("approve", {"kind": "pictures", "payload": {}}, pic_hist(), has_logo=False, budget=BUDGET, state={})
    assert "headline" in why


def test_questions_are_normalised_and_the_gallery_needs_pictures():
    out, why = ag.prepare_frontend_call("ask_user", {"question": " How long? ", "kind": "video_length", "options": ["10 s", "", "15 s"] + ["x"] * 9}, [], has_logo=False, budget=BUDGET, state={})
    assert why == "" and out["question"] == "How long?" and out["options"][:2] == ["10 s", "15 s"] and len(out["options"]) == 6 and out["input"] == "none"
    assert ag.prepare_frontend_call("ask_user", {"question": " "}, [], has_logo=False, budget=BUDGET, state={})[1]
    assert ag.prepare_frontend_call("pick_pictures", {}, [], has_logo=False, budget=BUDGET, state={})[1]
    assert ag.prepare_frontend_call("pick_pictures", {}, [], has_logo=False, budget=BUDGET, state={"candidates": [{"id": "c"}]})[1] == ""
    assert ag.prepare_frontend_call("approve", {"kind": "hack"}, [], has_logo=False, budget=BUDGET, state={})[1]


def test_without_business_data_the_agent_does_not_run():
    empty = SimpleNamespace(knowledge="", offer="")
    assert "Outreach > Setup" in ag.ready_problem(empty, None)                           # type: ignore[arg-type]
    assert ag.ready_problem(SimpleNamespace(knowledge="k" * 300, offer=""), None) == ""   # type: ignore[arg-type]
    assert ag.ready_problem(SimpleNamespace(knowledge="", offer="We cater weddings and corporate events across Lahore."), None) == ""  # type: ignore[arg-type]


# ---------------------------------------------------------------- a whole run with a scripted model
class FakeDb:
    def __init__(self, tenant):
        self.tenant = tenant

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, model, key):
        return self.tenant


class Script:
    """A scripted model that STREAMS: the text arrives word by word, then the finished turn (text + tool calls)."""

    def __init__(self, turns):
        self.turns, self.seen = list(turns), []

    def __call__(self, system, messages, tools, **k):
        self.seen.append(messages)
        turn = self.turns.pop(0)

        async def gen():
            for w in re.findall(r"\S+\s*", turn["content"]):
                yield {"kind": "text", "delta": w}
            yield {"kind": "done", "content": turn["content"], "tool_calls": turn["tool_calls"]}
        return gen()


@pytest.fixture
def world(monkeypatch):
    tenant = SimpleNamespace(id="t1", name="Acme Catering", status="active", logo_data=None, brand_color="")
    op = SimpleNamespace(company_name="Acme", website="acme.pk", offer="Wedding and corporate catering in Lahore.", knowledge="k" * 400, default_country="PK")
    p = SimpleNamespace(language="Roman Urdu", offers="", accent="", button_link="", button_text="")
    w = SimpleNamespace(tenant=tenant, op=op, p=p, executed=[])
    monkeypatch.setattr(ag, "SessionLocal", lambda: FakeDb(tenant))
    monkeypatch.setattr(ag.access, "trial_expired", lambda t: False)
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (w.op, w.p, "Acme"))
    monkeypatch.setattr(ag.cre, "budget", lambda db, t, p: {"available": True, "creditsLeft": 4000, "imageCredits": 90, "imagesLeftToday": 5, "imagesLeftMonth": 50, "videosAllowed": True, "videoCredits": 700})
    monkeypatch.setattr(ag.studio, "limits", lambda db, t, p, k: {"maxImages": 3, "problem": ""})
    monkeypatch.setattr(ag.eng, "tz_of", lambda db, tid: __import__("zoneinfo").ZoneInfo("Asia/Karachi"))
    monkeypatch.setattr(ag.eng, "recent_headlines", lambda db, tid: [])
    monkeypatch.setattr(ag.ai, "gate", lambda tid: asyncio.sleep(0))
    monkeypatch.setattr(ag.rds, "incr", lambda k: 1)
    monkeypatch.setattr(ag.rds, "expire", lambda *a: None)
    monkeypatch.setattr(ag.video_compose, "available", lambda: True)

    async def fake_exec(db, tenant, uid, name, args, hist, *, has_logo):
        w.executed.append((name, args, ag.find_approval(hist, "pictures")))
        return ag.ToolResult(content={"ok": True, "post": {"id": "p1", "headline": args.get("headline", "")}}, state={"posts": [{"id": "p1", "kind": "image", "state": "draft", "headline": args.get("headline", "")}]})
    monkeypatch.setattr(ag, "exec_tool", fake_exec)
    return w


def events(inp, tenant_id="t1"):
    async def go():
        return [json.loads(x[6:]) async for x in ag.run_stream(tenant_id, "u1", ag.RunInput(**inp))]
    return run(go())


def types(evs):
    return [e["type"] for e in evs]


def test_a_run_that_ends_at_a_question_for_the_owner(world, monkeypatch):
    monkeypatch.setattr(ag.ai, "chat_tools_stream", Script([{"content": "Zaroor! Pehle ek sawal.", "tool_calls": [{"id": "q1", "name": "ask_user", "arguments": json.dumps({"question": "Kitni lambi?", "kind": "video_length", "options": ["10 s", "15 s"]})}]}]))
    evs = events({"threadId": "th", "runId": "r1", "messages": [user("mujhe video banani hai")]})
    assert types(evs)[:3] == ["RUN_STARTED", "STATE_SNAPSHOT", "TEXT_MESSAGE_START"] and types(evs)[-5:] == ["TEXT_MESSAGE_END", "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "RUN_FINISHED"]
    words = [e["delta"] for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT"]
    assert len(words) == 4 and "".join(words) == "Zaroor! Pehle ek sawal."                # word by word, not one block
    start = next(e for e in evs if e["type"] == "TOOL_CALL_START")
    args = json.loads(next(e for e in evs if e["type"] == "TOOL_CALL_ARGS")["delta"])
    assert start["toolCallName"] == "ask_user" and args["options"] == ["10 s", "15 s"] and args["input"] == "none"      # the page asks; no TOOL_CALL_RESULT: the owner's answer comes in the next run
    snap = evs[1]["snapshot"]
    assert snap["hasLogo"] is False and snap["creditsLeft"] == 4000 and snap["videoEditing"] is True


def test_a_backend_tool_runs_inside_the_run_and_the_model_continues(world, monkeypatch):
    script = Script([{"content": "", "tool_calls": [{"id": "s1", "name": "save_card_draft", "arguments": json.dumps({"headline": "Shaadi season"})}]},
                     {"content": "Card draft ban gaya.", "tool_calls": []}])
    monkeypatch.setattr(ag.ai, "chat_tools_stream", script)
    evs = events({"threadId": "th", "runId": "r1", "messages": [user("ek free card banao")]})
    assert types(evs) == ["RUN_STARTED", "STATE_SNAPSHOT", "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "STEP_STARTED", "STEP_FINISHED", "TOOL_CALL_RESULT", "STATE_SNAPSHOT",
                          "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_FINISHED"]
    assert world.executed[0][0] == "save_card_draft"
    second_call = script.seen[1]                                        # the model saw its own tool call and the result
    assert second_call[-2]["tool_calls"][0]["function"]["name"] == "save_card_draft" and json.loads(second_call[-1]["content"])["ok"] is True
    assert evs[8]["snapshot"]["posts"][0]["id"] == "p1"


def test_an_unknown_tool_and_a_bad_card_are_sent_back_to_the_model_not_to_the_owner(world, monkeypatch):
    script = Script([{"content": "", "tool_calls": [{"id": "x1", "name": "post_now", "arguments": "{}"}]},
                     {"content": "", "tool_calls": [{"id": "a1", "name": "approve", "arguments": json.dumps({"kind": "video", "title": "t", "payload": VIDEO})}]},
                     {"content": "Pehle pooch leta hoon.", "tool_calls": []}])
    monkeypatch.setattr(ag.ai, "chat_tools_stream", script)
    evs = events({"threadId": "th", "runId": "r1", "messages": [user("video banao aur post kar do")]})
    results = [json.loads(e["content"]) for e in evs if e["type"] == "TOOL_CALL_RESULT"]
    assert results[0]["ok"] is False and "unknown tool" in results[0]["error"]
    assert results[1]["ok"] is False and "how long" in results[1]["error"]                      # no video card before the length was asked
    assert types(evs)[-1] == "RUN_FINISHED" and world.executed == []


def test_without_business_data_the_run_says_so_and_never_calls_the_model(world, monkeypatch):
    world.op.knowledge, world.op.offer = "", ""

    def boom(*a, **k):
        raise AssertionError("the model must not be called without business data")
    monkeypatch.setattr(ag.ai, "chat_tools_stream", boom)
    evs = events({"threadId": "th", "runId": "r1", "messages": [user("hi")]})
    assert types(evs) == ["RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT",
                          "TEXT_MESSAGE_END", "CUSTOM", "RUN_FINISHED"][:len(types(evs))] or "needs_setup" in json.dumps(evs)
    assert any(e["type"] == "CUSTOM" and e["name"] == "needs_setup" for e in evs) and "Outreach > Setup" in "".join(e.get("delta", "") for e in evs)


def test_provider_and_workspace_problems_end_the_run_with_one_readable_error(world, monkeypatch):
    async def limit(*a, **k):
        raise ai.AILimitError("Your daily AI allowance is used up", 429)
        yield {}                                                                          # (an async generator, like the real stream)
    monkeypatch.setattr(ag.ai, "chat_tools_stream", limit)
    evs = events({"threadId": "th", "runId": "r1", "messages": [user("hi")]})
    assert types(evs)[-1] == "RUN_ERROR" and "allowance" in evs[-1]["message"] and "RUN_FINISHED" not in types(evs)
    world.tenant.status = "suspended"
    assert events({"threadId": "th", "runId": "r2", "messages": [user("hi")]})[-1]["code"] == "workspace"


def test_the_agent_has_no_tool_that_posts_by_itself_and_the_page_tools_are_the_four_documented_ones():
    names = {t["function"]["name"] for t in ag.TOOLS}
    assert not names & {"post_now", "post", "publish", "delete_post", "send_message", "schedule_post", "send_to_groups"}
    assert "publish_post" in names and ag.APPROVAL_KINDS["publish"] == "publish_post"                # the ONLY way out is the tool the SERVER runs after the owner pressed Approve
    assert ag.FRONTEND_TOOLS == {"ask_user", "approve", "pick_pictures", "pick_audience"} and ag.FRONTEND_TOOLS <= names
    for t in ag.TOOLS:
        json.dumps(t)                                                                            # every definition is plain JSON schema
        assert t["function"]["parameters"]["type"] == "object"


def test_an_approval_is_judged_against_what_came_before_the_call_not_against_the_call_itself(world, monkeypatch):
    """Found by the real run on the server: the history handed to the tool used to contain the very generate call, which counted as 'the approval is already used'."""
    h = [user("pictures banao"), *approved("ap1", payload=PAY)]
    script = Script([{"content": "", "tool_calls": [{"id": "g1", "name": "generate_pictures", "arguments": "{}"}]}, {"content": "Ho gaya.", "tool_calls": []}])
    monkeypatch.setattr(ag, "pending_spend", lambda hist: None)                      # (this test is about the MODEL calling the tool itself)
    monkeypatch.setattr(ag.ai, "chat_tools_stream", script)
    evs = events({"threadId": "th", "runId": "r1", "messages": h})
    assert world.executed and world.executed[0][0] == "generate_pictures"
    assert world.executed[0][2] == PAY                                           # the tool saw a VALID approval when it ran
    assert types(evs)[-1] == "RUN_FINISHED"


def test_when_the_owner_presses_approve_the_server_runs_the_generation_itself(world, monkeypatch):
    """A model that forgets to call the tool (or shows the card again) must not leave an approved owner waiting."""
    h = [user("pictures banao"), *approved("ap1", payload=PAY)]
    script = Script([{"content": "Pictures tayyar hain.", "tool_calls": []}])
    monkeypatch.setattr(ag.ai, "chat_tools_stream", script)
    evs = events({"threadId": "th", "runId": "r1", "messages": h})
    names = [e["toolCallName"] for e in evs if e["type"] == "TOOL_CALL_START"]
    assert names == ["generate_pictures"] and world.executed[0][0] == "generate_pictures" and world.executed[0][2] == PAY
    i_call, i_result, i_text = types(evs).index("TOOL_CALL_START"), types(evs).index("TOOL_CALL_RESULT"), types(evs).index("TEXT_MESSAGE_START")
    assert i_call < i_result < i_text                                            # the tool ran BEFORE the model spoke; the model only reports it
    assert any(m["role"] == "tool" for m in script.seen[0])                      # and it saw the result


def test_pending_spend_only_fires_for_an_approved_card_that_is_the_last_message():
    sch = {"post_id": "p9", "when": "2026-12-06T10:00:00+00:00", "destination": "status"}
    assert ag.pending_spend([user("x"), *approved("a", payload=PAY)]) == ("generate_pictures", {})
    assert ag.pending_spend([user("x"), *approved("a", kind="video", payload=VIDEO)]) == ("generate_video", {})
    assert ag.pending_spend([user("x"), *approved("a", kind="publish", payload=sch)]) == ("publish_post", {})
    assert ag.pending_spend([user("x"), *approved("a", ok=False)]) is None                         # Change pressed
    assert ag.pending_spend([user("x"), *approved("a"), user("wait, make it blue")]) is None       # the owner spoke after it
    assert ag.pending_spend([user("x"), *approved("a"), asst("g", [tc("g", "generate_pictures")]), tool("g", ok=True)]) is None      # already made
    assert ag.pending_spend([user("x"), asst("q", [tc("q", "ask_user", question="q", kind="free")]), tool("q", answer="a")]) is None
    assert ag.pending_spend([]) is None


def test_the_logo_follows_the_owners_answer_both_ways(ffmpeg):
    args = {"kind": "video", "title": "t", "payload": {**VIDEO, "logo": False}}                     # the model forgot to tick it
    out, why = ag.prepare_frontend_call("approve", args, video_hist(logo="Yes, add my logo"), has_logo=True, budget=BUDGET, state={})
    assert why == "" and out["payload"]["logo"] is True
    out, why = ag.prepare_frontend_call("approve", {**args, "payload": {**VIDEO, "logo": True}}, video_hist(logo="No logo"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["logo"] is False
    out, why = ag.prepare_frontend_call("approve", args, video_hist(logo="Logo uploaded: use it"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["logo"] is True


def test_a_refused_plan_tells_the_model_the_exact_shape(ffmpeg):
    bad = {"kind": "video", "title": "t", "payload": {"idea": "A sentence instead of an object", "scenes": VIDEO["scenes"]}}
    _a, why = ag.prepare_frontend_call("approve", bad, video_hist(), has_logo=True, budget=BUDGET, state={})
    assert "OBJECT" in why and '"scenes"' in why and "headline" in why
    _a, why = ag.prepare_frontend_call("approve", {"kind": "pictures", "title": "t", "payload": {"idea": "text"}}, pic_hist(), has_logo=False, budget=BUDGET, state={})
    assert "OBJECT" in why and '"images"' in why
    schema = next(t for t in ag.TOOLS if t["function"]["name"] == "approve")["function"]["parameters"]["properties"]["payload"]["properties"]
    assert schema["idea"]["required"] == ["headline"] and schema["scenes"]["items"]["required"] == ["title", "prompt", "seconds"]


def test_the_branding_choice_and_the_template_reach_the_picture_makers(monkeypatch):
    """The gallery preview and the finished draft must use the same design, and a 'picture only' choice must stay a picture only."""
    seen = {}

    async def make(db, tenant, pl, n, *, round_, branded, template):
        seen["make"] = (branded, template)
        return {"candidates": [{"id": "c1", "title": "A", "thumb": "x"}], "note": ""}

    async def use(db, tenant, pl, ids, *, branded, template):
        seen["use"] = (branded, template)
        return []
    monkeypatch.setattr(ag.studio, "make_pictures", make)
    monkeypatch.setattr(ag.studio, "use_pictures", use)
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (None, SimpleNamespace(), "Acme"))
    monkeypatch.setattr(ag.rds, "set", lambda *a, **k: True)
    monkeypatch.setattr(ag.rds, "delete", lambda *a: None)
    db = SimpleNamespace(add=lambda x: None, commit=lambda: None)
    payload = {"idea": {"headline": "H"}, "images": [{"title": "A", "prompt": "p"}], "branded": False, "template": "bold"}
    h = [user("go"), *approved("ap1", payload=payload)]
    res = run(ag.exec_tool(db, SimpleNamespace(id="t1"), "u1", "generate_pictures", {}, h, has_logo=True))             # type: ignore[arg-type]
    assert res.error is False and seen["make"] == (False, "bold")
    run(ag.exec_tool(db, SimpleNamespace(id="t1"), "u1", "save_picture_drafts", {"candidate_ids": ["c1"]}, h, has_logo=True))    # type: ignore[arg-type]
    assert seen["use"] == (False, "bold")


# ---------------------------------------------------------------- where a post goes: Status / groups / both
def ask(call_id, kind, answer):
    return [asst(call_id, [tc(call_id, "ask_user", question="q", kind=kind)]), tool(call_id, answer=answer)]


def audience(call_id="pa1", ids=("111@g.us", "222@g.us"), instance="i1"):
    return [asst(call_id, [tc(call_id, "pick_audience")]), tool(call_id, instanceId=instance, chatIds=list(ids))]


def test_the_destination_answer_decides_status_groups_or_both():
    d = pub.destination_of
    assert d("Only my Status") == "status" and d("Status + groups") == "both" and d("Only groups") == "groups" and d("Groups only (not for videos)") == "groups"
    assert d("Status and groups too") == "both" and d("Keep it as a draft") == "" and d(None) == "" and d("") == ""


def test_the_groups_chosen_by_the_owner_are_read_from_the_conversation():
    h = [user("x"), *audience()]
    assert ag.chosen_audience(h) == {"instanceId": "i1", "chatIds": ["111@g.us", "222@g.us"]}
    assert ag.chosen_audience([*h, *audience("pa2", ids=())]) is None                   # the owner then chose nobody
    assert ag.chosen_audience([user("x")]) is None
    again = [*h, *audience("pa3", ids=("333@g.us",))]
    assert ag.chosen_audience(again)["chatIds"] == ["333@g.us"]                          # the latest choice counts


class Q:
    """Just enough of a SQLAlchemy session for the checks: query(...).filter(...).first() gives what the test put there."""
    def __init__(self, post=None, instance=object()):
        self.post, self.instance = post, instance

    def query(self, what):
        owner = self
        is_post = getattr(what, "class_", None) is None and getattr(what, "__name__", "") == "StatusPost"

        class R:
            def filter(self, *a):
                return self

            def first(self):
                return owner.post if is_post else owner.instance
        return R()


def post_row(kind="image", state="draft"):
    return StatusPost(id="p1", kind=kind, state=state, headline="H", sub="", caption="c", template="gradient", image_key="k", bg_key="")


def test_the_groups_card_is_shown_only_when_the_owner_chose_groups_and_a_number_is_connected():
    tenant = SimpleNamespace(id="t1")
    f = lambda hist, db=Q(): ag.prepare_frontend_call("pick_audience", {"message": "m"}, hist, has_logo=False, budget=BUDGET, state={}, db=db, tenant=tenant)   # noqa: E731
    assert "where it should go FIRST" in f([user("x")])[1]
    assert "where it should go FIRST" in f([user("x"), *ask("d", "destination", "Only my Status")])[1]
    out, why = f([user("x"), *ask("d", "destination", "Status + groups")])
    assert why == "" and out["destination"] == "both"
    assert "No WhatsApp number" in f([user("x"), *ask("d", "destination", "Only groups")], Q(instance=None))[1]


def test_a_publish_card_needs_the_destination_answer_the_groups_and_a_finished_draft(monkeypatch):
    tenant = SimpleNamespace(id="t1")
    args = {"kind": "publish", "title": "t", "payload": {"post_id": "p1", "when": "now"}}
    call = lambda hist, db: ag.prepare_frontend_call("approve", args, hist, has_logo=False, budget=BUDGET, state={}, db=db, tenant=tenant)   # noqa: E731
    assert "WHERE it should go" in call([user("x")], Q(post_row()))[1]
    assert "keep it as a draft" in call([user("x")], Q(post_row()))[1]
    out, why = call([user("x"), *ask("d", "destination", "Only my Status")], Q(post_row()))
    assert why == "" and out["destination"] == "status" and out["payload"] == {"post_id": "p1", "when": "now", "destination": "status"} and "audience" not in out
    assert "cannot be sent" in call([user("x"), *ask("d", "destination", "Only my Status")], Q(post_row(state="posted")))[1]
    assert "cannot be sent" in call([user("x"), *ask("d", "destination", "Only my Status")], Q(None))[1]
    assert "only go to the Status" in call([user("x"), *ask("d", "destination", "Only groups")], Q(post_row(kind="video")))[1]         # a video never goes to groups
    assert "pick_audience FIRST" in call([user("x"), *ask("d", "destination", "Status + groups")], Q(post_row()))[1]
    seen = {}

    def view(db, t, instance_id, chat_ids):
        seen["args"] = (instance_id, chat_ids)
        return {"instanceId": instance_id, "number": "Main", "targets": [{"chatId": c, "name": c, "kind": "group", "skip": False} for c in chat_ids], "warnings": [], "perDay": 30}
    monkeypatch.setattr(ag.pub, "audience_view", view)
    out, why = call([user("x"), *ask("d", "destination", "Status + groups"), *audience()], Q(post_row()))
    assert why == "" and seen["args"] == ("i1", ["111@g.us", "222@g.us"])
    assert out["payload"] == {"post_id": "p1", "when": "now", "destination": "both", "instanceId": "i1", "chatIds": ["111@g.us", "222@g.us"]}      # the chats come from the owner's own choice, never from the model


def test_publishing_is_refused_without_an_approval_and_runs_the_approved_payload_once(monkeypatch):
    tenant, op_p = SimpleNamespace(id="t1"), SimpleNamespace(language="English", offers="", accent="", button_link="", button_text="")
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (SimpleNamespace(), op_p, "Acme"))
    db = SimpleNamespace(add=lambda x: None, commit=lambda: None, rollback=lambda: None, query=lambda *a: SimpleNamespace(filter=lambda *b: SimpleNamespace(first=lambda: post_row())))
    r = run(REAL_EXEC(db, tenant, "u1", "publish_post", {}, [user("x")], has_logo=False))
    assert r.error and "not approved" in r.content["error"]
    payload = {"post_id": "p1", "when": "now", "destination": "both", "instanceId": "i1", "chatIds": ["111@g.us"]}
    h = [user("x"), *approved("ap1", kind="publish", payload=payload)]
    calls: list[dict] = []

    async def fake_publish(db_, t, uid, **kw):
        calls.append(kw)
        return {"ok": True, "destination": kw["destination"], "when": "now", "status": {"ok": True, "state": "posted", "note": ""}, "groups": {"ok": True, "count": 1}}
    monkeypatch.setattr(ag.pub, "publish", fake_publish)
    locks: dict = {}

    def fake_set(k, v, nx=False, ex=None):
        if nx and k in locks:
            return None
        locks[k] = v
        return True
    monkeypatch.setattr(ag.rds, "set", fake_set)
    r = run(REAL_EXEC(db, tenant, "u1", "publish_post", {}, h, has_logo=False))
    assert not r.error and r.content["ok"] and calls == [{"post_id": "p1", "destination": "both", "when": None, "instance_id": "i1", "chat_ids": ["111@g.us"]}]
    r2 = run(REAL_EXEC(db, tenant, "u1", "publish_post", {}, h, has_logo=False))            # a second click while the first is still locked
    assert r2.error and "already being sent" in r2.content["error"] and len(calls) == 1
    used = [*h, asst("g1", [tc("g1", "publish_post")]), tool("g1", ok=True)]
    assert ag.find_approval(used, "publish") is None                                      # one approval = one sending


def test_a_time_in_the_approved_card_is_parsed_and_a_broken_one_is_sent_back(monkeypatch):
    tenant, p = SimpleNamespace(id="t1"), SimpleNamespace(language="English", offers="", accent="", button_link="", button_text="")
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (SimpleNamespace(), p, "Acme"))
    monkeypatch.setattr(ag.rds, "set", lambda *a, **k: True)
    monkeypatch.setattr(ag.rds, "delete", lambda *a: None)
    db = SimpleNamespace(add=lambda x: None, commit=lambda: None, rollback=lambda: None, query=lambda *a: SimpleNamespace(filter=lambda *b: SimpleNamespace(first=lambda: post_row())))
    seen = []

    async def fake_publish(db_, t, uid, **kw):
        seen.append(kw["when"])
        return {"ok": True, "when": "x", "status": None, "groups": None}
    monkeypatch.setattr(ag.pub, "publish", fake_publish)
    good = [user("x"), *approved("ap1", kind="publish", payload={"post_id": "p1", "when": "2026-12-06T10:00:00+05:00", "destination": "status"})]
    assert not run(REAL_EXEC(db, tenant, "u1", "publish_post", {}, good, has_logo=False)).error and seen[0].isoformat() == "2026-12-06T10:00:00+05:00"
    bad = [user("x"), *approved("ap1", kind="publish", payload={"post_id": "p1", "when": "tomorrow evening", "destination": "status"})]
    r = run(REAL_EXEC(db, tenant, "u1", "publish_post", {}, bad, has_logo=False))
    assert r.error and "could not be read" in r.content["error"]


# ---------------------------------------------------------------- pictures from the web
IDEA = {"headline": "Automate your chats", "sub": "Replies in seconds", "caption": "WhatsApp automation"}


def test_a_web_search_needs_the_same_branding_and_logo_answers_as_pictures(monkeypatch):
    tenant, p = SimpleNamespace(id="t1"), SimpleNamespace(language="English", offers="", accent="", button_link="", button_text="")
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (SimpleNamespace(), p, "Acme"))

    async def boom(*a, **k):
        raise AssertionError("no search before the owner answered")
    monkeypatch.setattr(ag.webpics, "find", boom)
    r = run(REAL_EXEC(SimpleNamespace(), tenant, "u1", "find_web_pictures", {"query": "team laptop", "idea": IDEA}, [user("x")], has_logo=True))
    assert r.error and "kind=branding" in r.content["error"]
    r = run(REAL_EXEC(SimpleNamespace(), tenant, "u1", "find_web_pictures", {"query": "team laptop", "idea": IDEA}, pic_hist(logo=None), has_logo=True))
    assert r.error and "kind=logo" in r.content["error"]


def test_a_web_search_returns_candidates_and_the_plan_the_chosen_pictures_belong_to(monkeypatch):
    tenant, p = SimpleNamespace(id="t1"), SimpleNamespace(language="English", offers="", accent="", button_link="", button_text="")
    monkeypatch.setattr(ag.studio, "_context", lambda db, t: (SimpleNamespace(), p, "Acme"))
    got = {}

    async def fake_find(db, t, idea, **kw):
        got.update(kw, idea=idea)
        return {"candidates": [{"id": "c1", "title": "Team", "thumb": "data:x", "credit": "Photo: A (CC BY 2.0)", "license": "CC BY 2.0", "source": "Openverse", "page": "https://x"}], "note": "", "template": "badge",
                "idea": {"headline": "Automate your chats", "sub": "", "badge": "", "cta": "", "caption": "", "theme": ""}}
    monkeypatch.setattr(ag.webpics, "find", fake_find)
    db = SimpleNamespace(add=lambda x: None, commit=lambda: None, rollback=lambda: None)
    h = pic_hist(branding="Picture only")
    r = run(REAL_EXEC(db, tenant, "u1", "find_web_pictures", {"query": "team laptop", "idea": IDEA, "count": 3}, h, has_logo=True))
    assert not r.error and got["branded"] is False and got["query"] == "team laptop" and got["count"] == 3                  # the owner chose 'picture only': the model cannot override it
    assert r.state["candidates"][0]["id"] == "c1" and r.content["plan"] == {"idea": {"headline": "Automate your chats", "sub": "", "badge": "", "cta": "", "caption": "", "theme": ""}, "branded": False, "template": "badge"}
    r = run(REAL_EXEC(db, tenant, "u1", "find_web_pictures", {"idea": IDEA}, h, has_logo=True))
    assert r.error and "query" in r.content["error"] and "url" in r.content["error"]
    # the chosen picture is later made into a draft with THIS plan, as the AI pictures are
    hist = [*h, asst("w1", [tc("w1", "find_web_pictures", query="q", idea=IDEA)]), tool("w1", ok=True, plan=r.content.get("plan") or {"idea": IDEA, "branded": False, "template": "badge"})]
    assert ag.latest_picture_plan(hist)["template"] == "badge"
    newer = [*hist, *approved("ap9", payload=PAY)]
    assert ag.latest_picture_plan(newer) == PAY                                              # an AI plan approved later wins


# ---------------------------------------------------------------- the generation lock survives neither a crash nor a deploy for long
def test_the_generation_lock_expires_by_itself_is_renewed_while_working_and_released_after(monkeypatch):
    store: dict = {}
    ttls: list = []

    def fake_set(k, v, nx=False, ex=None):
        if nx and k in store:
            return None
        store[k], _ = v, ttls.append(ex)
        return True
    monkeypatch.setattr(ag.rds, "set", fake_set)
    monkeypatch.setattr(ag.rds, "expire", lambda k, t: ttls.append(("renew", t)))
    monkeypatch.setattr(ag.rds, "delete", lambda k: store.pop(k, None))
    monkeypatch.setattr(ag, "SPEND_LOCK_TTL", 0.3)

    async def go():
        async with ag.spend_lock("t1"):
            assert "status:agent:spend:t1" in store
            with pytest.raises(eng.StatusError, match="Another generation"):
                async with ag.spend_lock("t1"):
                    pass
            await asyncio.sleep(0.35)                                          # the work takes longer than a third of the lifetime: the lock is renewed
        assert store == {}
    run(go())
    assert ttls[0] == 0.3 and ("renew", 0.3) in ttls                           # a lifetime of seconds (never the old 25 minutes), renewed while the work ran


# ---------------------------------------------------------------- voice-over and branding of a story video
SAY = ["A busy owner, tired of manual work.", "One smart workflow takes over the busywork.", "Now the team can focus on growth."]


def voiced(say=SAY, outro_say="Message us today"):
    return {**VIDEO, "scenes": [{**sc, "say": t} for sc, t in zip(VIDEO["scenes"], say)], "outro": {**VIDEO["outro"], "say": outro_say}}


def test_a_video_card_needs_the_voice_question_and_the_owners_choice_decides_the_voice(ffmpeg):
    args = {"kind": "video", "title": "t", "payload": voiced()}
    _a, why = ag.prepare_frontend_call("approve", args, video_hist(voice=None), has_logo=True, budget=BUDGET, state={})
    assert "VOICE-OVER" in why and "kind=voice" in why                                              # asked before the plan, like the length and the logo
    out, why = ag.prepare_frontend_call("approve", args, video_hist(voice="English voice (woman)"), has_logo=True, budget=BUDGET, state={})
    assert why == "" and out["payload"]["voice"] == "en_f" and out["voice"] == "en_f" and out["voiceLabel"] == "English voice (woman)"
    assert [s["say"] for s in out["payload"]["scenes"]] == SAY and out["payload"]["outro"]["say"] == "Message us today"
    assert out["voiceCredits"] > 0 and out["credits"] == 3 * cre.video_credits_for(5) + out["voiceCredits"] and out["limits"]["voiceRate"] == 165
    out, why = ag.prepare_frontend_call("approve", args, video_hist(voice="No voice (silent)"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["voice"] == "none" and all(s["say"] == "" for s in out["payload"]["scenes"]) and out["voiceCredits"] == 0           # silent: the lines are dropped
    out, why = ag.prepare_frontend_call("approve", {**args, "payload": {**voiced(), "voice": "ur_m"}}, video_hist(voice="English voice (man)"), has_logo=True, budget=BUDGET, state={})
    assert out["payload"]["voice"] == "en_m"                                                          # the model cannot pick another voice than the owner did


def test_a_spoken_line_must_fit_its_scene_and_a_voice_needs_lines(ffmpeg):
    long = ["This is a much too long spoken line for a five second scene that cannot fit at all.", *SAY[1:]]
    _a, why = ag.prepare_frontend_call("approve", {"kind": "video", "title": "t", "payload": voiced(long)}, video_hist(voice="English voice (man)"), has_logo=True, budget=BUDGET, state={})
    assert "Scene 1" in why and "words" in why and "fits about" in why
    _a, why = ag.prepare_frontend_call("approve", {"kind": "video", "title": "t", "payload": voiced(["", "", ""], "")}, video_hist(voice="English voice (man)"), has_logo=True, budget=BUDGET, state={})
    assert "no lines" in why
    _a, why = ag.prepare_frontend_call("approve", {"kind": "video", "title": "t", "payload": voiced(outro_say="Message us today on WhatsApp for a free chat")}, video_hist(voice="English voice (man)"), has_logo=True, budget=BUDGET, state={})
    assert "closing card" in why


def test_the_branding_answer_gives_the_logo_the_company_name_or_nothing(ffmpeg):
    args = {"kind": "video", "title": "t", "payload": VIDEO}
    for answer, has_logo, brand in (("Yes, add my logo", True, "logo"), ("Logo uploaded: use it", True, "logo"), ("Company name only", True, "name"), ("No logo", True, "name"),
                                    ("Continue without a logo", False, "name"), ("Company name only", False, "name"), ("No branding", True, "none"), ("No branding", False, "none")):
        out, why = ag.prepare_frontend_call("approve", args, video_hist(logo=answer), has_logo=has_logo, budget=BUDGET, state={})
        assert why == "" and out["payload"]["brand"] == brand and out["payload"]["logo"] is (brand == "logo"), (answer, has_logo, why)


def test_a_publish_card_without_a_post_id_finds_the_only_draft_or_lists_the_choices():
    tenant = SimpleNamespace(id="t1")
    h = [user("x"), *ask("d", "destination", "Only my Status")]
    args = {"kind": "publish", "title": "t", "payload": {"when": "now"}}
    one = {"posts": [{"id": "p1", "state": "draft", "headline": "H"}]}
    out, why = ag.prepare_frontend_call("approve", args, h, has_logo=False, budget=BUDGET, state=one, db=Q(post_row()), tenant=tenant)
    assert why == "" and out["payload"]["post_id"] == "p1"                                          # one draft in this chat: no need to ask the model again
    two = {"posts": [{"id": "p1", "state": "draft", "headline": "First"}, {"id": "p2", "state": "scheduled", "headline": "Second"}, {"id": "p3", "state": "posted", "headline": "Old"}]}
    _a, why = ag.prepare_frontend_call("approve", args, h, has_logo=False, budget=BUDGET, state=two, db=Q(post_row()), tenant=tenant)
    assert "post_id is missing" in why and "p1 = First" in why and "p2 = Second" in why and "p3" not in why and '"post_id"' in why   # several: the model is told which ones exist
    _a, why = ag.prepare_frontend_call("approve", {**args, "payload": {"id": "p9", "when": "now"}}, h, has_logo=False, budget=BUDGET, state=two, db=Q(post_row()), tenant=tenant)
    assert why == ""                                                                                # an 'id' instead of 'post_id' is understood
