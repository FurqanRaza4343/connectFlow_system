"""Tools: WhatsApp Status (24-hour stories): posts, AI writing, the campaign planner, calendar and charts, the brand kit and autopilot.

Reading and drafting never publish anything. Publishing (post now, schedule, approve a campaign, autopilot) needs the separate permission status:post, and test mode (dry-run) still stops it."""
from datetime import datetime
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Image
from pydantic import BaseModel, Field

from .api import api
from .registry import clip, tool, untrusted

POST_KEYS = ("id", "state", "kind", "template", "headline", "sub", "badge", "cta", "caption", "link", "btnLink", "scheduledAt", "postedAt", "error", "campaignId", "hasImage", "auto", "planTheme")
CAMPAIGN_KEYS = ("id", "name", "goal", "state", "days", "perDay", "intervalHours", "windowFrom", "windowTo", "startDate", "language", "style", "total", "generated", "counts", "summary", "error")


def _post(p: dict[str, Any]) -> dict[str, Any]:
    return {k: (clip(v, 500) if isinstance(v, str) else v) for k, v in p.items() if k in POST_KEYS and v not in ("", None, False)}


def _campaign(c: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    out = {k: (clip(v, 600) if isinstance(v, str) else v) for k, v in c.items() if k in CAMPAIGN_KEYS and v not in ("", None)}
    qs = c.get("questions") or []
    if qs:
        out["questions"] = qs if full else len(qs)
    if full:
        out["brief"] = clip(c.get("brief"), 1200)
        out["slots"] = (c.get("slots") or [])[:60]
    return out


@tool("cf_status_overview", "status:read", title="WhatsApp Status overview", read=True)
async def cf_status_overview() -> dict[str, Any]:
    """The state of the workspace's WhatsApp Status: test mode, whether a number is ready, the audience size, autopilot and brand-kit settings, today's usage and the latest posts (draft, scheduled, posted, failed). START HERE for anything about Status."""
    r = await api.get("/api/status", tool="cf_status_overview")
    cap = r.get("capabilities") or {}
    prof = r.get("profile") or {}
    return {"dryRun": cap.get("dryRun"), "numberReady": cap.get("numberReady"), "audience": cap.get("audience"), "timezone": cap.get("timezone"), "numbers": cap.get("numbers"),
            "aiPictures": cap.get("aiImages"), "creativity": cap.get("creativity"), "plan": cap.get("plan"),
            "autopilot": {k: prof.get(k) for k in ("auto", "times", "per_day", "approval", "instance_id")},
            "brandKit": {k: prof.get(k) for k in ("accent", "dark", "ink", "footer", "button_text", "button_link", "wa_number", "wa_text", "templates", "offers", "language", "image_style")},
            "usage": r.get("usage"), "posts": [_post(p) for p in (r.get("posts") or [])[:25]],
            "next": "In test mode (dryRun true) nothing is posted. Draft with cf_status_write_post or cf_status_create_draft, show the picture with cf_status_get_image, then schedule or post when the user agrees."}


@tool("cf_status_get_post", "status:read", title="Read one Status post", read=True)
async def cf_status_get_post(post_id: str) -> dict[str, Any]:
    """One Status post with all its text, its state and its planned time."""
    r = await api.get(f"/api/agent/status/posts/{post_id}", tool="cf_status_get_post")
    return {"post": _post(r.get("post") or {})}


@tool("cf_status_get_image", "status:read", title="See the picture of a Status post", read=True, structured=False)
async def cf_status_get_image(post_id: str) -> list[Any]:
    """The finished picture of a post exactly as it will be shown on WhatsApp (1080x1920). Show it to the user before they approve posting. A video post cannot be shown here."""
    data, ctype = await api.get_bytes(f"/api/status/posts/{post_id}/image", tool="cf_status_get_image")
    if not ctype.startswith("image/"):
        return ["This post is a short video: it cannot be shown here. Its words are in cf_status_get_post."]
    return [Image(data=data, format="png"), "This is the picture that will be posted."]


@tool("cf_status_calendar", "status:read", title="Status calendar of a month", read=True)
async def cf_status_calendar(month: Annotated[str, Field(pattern=r"^(\d{4}-\d{2})?$", description="YYYY-MM, empty = this month")] = "") -> Any:
    """Every Status post planned or posted in that month (by day), with its state and theme."""
    return await api.get("/api/status/calendar", tool="cf_status_calendar", params={"month": month})


@tool("cf_status_stats", "status:read", title="Status charts", read=True)
async def cf_status_stats() -> Any:
    """How many Status posts were posted, are planned or failed per day (10 days back, 14 ahead), by theme and by state, and when the next one goes out."""
    return await api.get("/api/status/stats", tool="cf_status_stats")


@tool("cf_status_list_campaigns", "status:read", title="List Status campaigns", read=True)
async def cf_status_list_campaigns() -> dict[str, Any]:
    """The Status campaigns (a planned series of posts for days or weeks), newest first, with their state and how many posts are generated."""
    r = await api.get("/api/status/campaigns", tool="cf_status_list_campaigns")
    return {"campaigns": [_campaign(c) for c in (r.get("campaigns") or [])[:30]]}


@tool("cf_status_get_campaign", "status:read", title="Read one Status campaign", read=True)
async def cf_status_get_campaign(campaign_id: str) -> dict[str, Any]:
    """A campaign with its plan (the day-by-day slots), the questions the AI still has, and progress. The AI steps run in the background: poll this until the state changes."""
    r = await api.get(f"/api/status/campaigns/{campaign_id}", tool="cf_status_get_campaign")
    return {"campaign": _campaign(r.get("campaign") or {}, full=True)}


@tool("cf_status_ideas", "status:draft", title="Ideas for Status posts")
async def cf_status_ideas(prompt: Annotated[str, Field(max_length=800, description="What to post about; empty = the AI decides from the business profile")] = "",
                          count: Annotated[int, Field(ge=1, le=3)] = 3) -> Any:
    """Up to 3 post ideas written from the business profile and offers (uses the plan's AI allowance). Nothing is saved."""
    return await api.post("/api/status/ideas", tool="cf_status_ideas", json={"prompt": prompt, "count": count})


@tool("cf_status_write_post", "status:draft", title="Let the AI write a Status post (draft)")
async def cf_status_write_post(prompt: Annotated[str, Field(max_length=800, description="What the post is about; empty = the AI decides")] = "",
                               scheduled_at: Annotated[datetime | None, Field(description="The time it is planned for (kept on the draft; it is NOT scheduled)")] = None,
                               visual: Literal["auto", "card", "picture", "video"] = "auto") -> dict[str, Any]:
    """One post written entirely by the AI (text and, when AI Creativity is on, the picture) and saved as a DRAFT. It costs AI allowance (and maybe picture credits). Show it with cf_status_get_image, edit with cf_status_edit_post, then schedule or post it."""
    r = await api.post("/api/status/write", tool="cf_status_write_post", json={"prompt": prompt, "scheduled_at": scheduled_at.isoformat() if scheduled_at else None, "visual": visual})
    return {"post": _post(r.get("post") or {}), "next": "Draft saved. Nothing is posted yet."}


@tool("cf_status_create_draft", "status:draft", title="Create a Status post (draft)")
async def cf_status_create_draft(headline: Annotated[str, Field(max_length=120)] = "", sub: Annotated[str, Field(max_length=160)] = "", caption: Annotated[str, Field(max_length=900, description="The text shown with the picture (or the whole text of a text post)")] = "",
                                 badge: Annotated[str, Field(max_length=14, description="A small label such as 20% OFF")] = "", cta: Annotated[str, Field(max_length=40)] = "",
                                 link: Annotated[str, Field(max_length=200)] = "", btn_link: Annotated[str, Field(max_length=300, description="Button link: https://... or wa for a WhatsApp chat")] = "",
                                 kind: Literal["image", "text"] = "image", template: Annotated[str, Field(max_length=30, description="A design name from the brand kit's templates (see cf_status_overview)")] = "gradient",
                                 style: Annotated[Literal["card", "ai"], Field(description="card = a free designed card; ai = also an AI background picture (uses picture credits)")] = "card",
                                 scheduled_at: Annotated[datetime | None, Field(description="The time it is planned for (kept on the draft; it is NOT scheduled)")] = None) -> dict[str, Any]:
    """Saves a Status post with exactly the words you give, as a DRAFT (it is never posted by this call). Use only facts and offers the user gave; do not invent discounts or prices."""
    body = {"headline": headline, "sub": sub, "caption": caption, "badge": badge, "cta": cta, "link": link, "btn_link": btn_link, "kind": kind, "template": template, "style": style,
            "scheduled_at": scheduled_at.isoformat() if scheduled_at else None}
    r = await api.post("/api/agent/status/draft", tool="cf_status_create_draft", json=body)
    return {"post": _post(r.get("post") or {}), "next": "Draft saved. Show the picture with cf_status_get_image."}


@tool("cf_status_edit_post", "status:draft", title="Edit a Status post", idempotent=True)
async def cf_status_edit_post(post_id: str, headline: Annotated[str | None, Field(max_length=120)] = None, sub: Annotated[str | None, Field(max_length=160)] = None, caption: Annotated[str | None, Field(max_length=900)] = None,
                              badge: Annotated[str | None, Field(max_length=14)] = None, cta: Annotated[str | None, Field(max_length=40)] = None, link: Annotated[str | None, Field(max_length=200)] = None,
                              btn_link: Annotated[str | None, Field(max_length=300)] = None, template: Annotated[str | None, Field(max_length=30)] = None) -> dict[str, Any]:
    """Changes only the fields you pass on a draft, scheduled, failed or cancelled post (a posted one cannot be edited). The picture is redrawn from the new words."""
    body = {k: v for k, v in dict(headline=headline, sub=sub, caption=caption, badge=badge, cta=cta, link=link, btn_link=btn_link, template=template).items() if v is not None}
    r = await api.call("PATCH", f"/api/agent/status/posts/{post_id}", tool="cf_status_edit_post", json=body)
    return {"post": _post(r.get("post") or {}), "changed": r.get("changed")}


@tool("cf_status_rewrite_post", "status:draft", title="Let the AI rewrite a Status post")
async def cf_status_rewrite_post(post_id: str, instruction: Annotated[str, Field(max_length=300, description="e.g. 'shorter and friendlier', 'mention the weekend offer'")] = "") -> dict[str, Any]:
    """The AI rewrites the words of a post following your instruction (uses AI allowance)."""
    r = await api.post(f"/api/status/posts/{post_id}/rewrite", tool="cf_status_rewrite_post", json={"instruction": instruction})
    return {"post": _post(r.get("post") or {})}


@tool("cf_status_cancel_post", "status:draft", title="Cancel a draft or scheduled Status post")
async def cf_status_cancel_post(post_id: str) -> Any:
    """Stops a draft or scheduled post from being posted (it stays in the list as cancelled; editing it brings it back as a draft). Deleting posts is done by the user in the dashboard."""
    return await api.post(f"/api/status/posts/{post_id}/cancel", tool="cf_status_cancel_post")


@tool("cf_status_schedule_post", "status:post", title="Schedule a Status post", destructive=True, open_world=True)
async def cf_status_schedule_post(post_id: str, when: Annotated[datetime, Field(description="ISO time in the future, at most 45 days ahead (include the timezone, e.g. 2026-12-05T19:00:00+05:00)")]) -> dict[str, Any]:
    """Plans a post to be shown on the workspace's WhatsApp Status at that time, to the Status audience (leads, the Status list and, if on, recent contacts). Do this only after the user saw the picture and agreed. In test mode it stays on the calendar but is not posted."""
    r = await api.post(f"/api/status/posts/{post_id}/schedule", tool="cf_status_schedule_post", json={"scheduled_at": when.isoformat()})
    return {"post": _post(r.get("post") or {})}


@tool("cf_status_post_now", "status:post", title="Post a Status now", destructive=True, open_world=True)
async def cf_status_post_now(post_id: str) -> Any:
    """Posts it to WhatsApp Status right now, visible to the audience for 24 hours. Only after the user saw the picture and said yes. In test mode (dry-run) nothing is posted and the answer says dryRun: true."""
    return await api.post(f"/api/status/posts/{post_id}/post", tool="cf_status_post_now")


@tool("cf_status_create_campaign", "status:draft", title="Plan a Status campaign")
async def cf_status_create_campaign(brief: Annotated[str, Field(min_length=8, max_length=1200, description="What to promote, for whom, the tone; only facts the user gave")],
                                    name: Annotated[str, Field(max_length=80)] = "", goal: Literal["awareness", "leads", "offer", "trust"] = "awareness",
                                    days: Annotated[int, Field(ge=1, le=45)] = 7, per_day: Annotated[int, Field(ge=1, le=5)] = 1, interval_hours: Literal[0, 6, 8, 12, 24] = 0,
                                    window_from: Annotated[str, Field(pattern=r"^\d{1,2}:\d{2}$")] = "10:00", window_to: Annotated[str, Field(pattern=r"^\d{1,2}:\d{2}$")] = "21:00",
                                    start_date: Annotated[str, Field(pattern=r"^(\d{4}-\d{2}-\d{2})?$", description="YYYY-MM-DD; empty = tomorrow")] = "",
                                    language: Annotated[str, Field(max_length=12, description="English, Roman Urdu or Urdu; empty = the brand kit's language")] = "",
                                    style: Literal["card", "ai", "mixed"] = "card", fill_cards: bool = True) -> dict[str, Any]:
    """Starts a campaign: the AI plans the series in the background (it may first ask questions). Then: cf_status_get_campaign, answer with cf_status_campaign_step, let it write the posts, review them, and only then cf_status_approve_campaign. Nothing is posted until approved."""
    body = {"brief": brief, "name": name, "goal": goal, "days": days, "per_day": per_day, "interval_hours": interval_hours, "window_from": window_from, "window_to": window_to,
            "start_date": start_date, "language": language, "style": style, "fill_cards": fill_cards}
    r = await api.post("/api/status/campaigns", tool="cf_status_create_campaign", json=body)
    return {"campaign": _campaign(r.get("campaign") or {}, full=True), "next": "Planning runs in the background. Poll cf_status_get_campaign every few seconds."}


@tool("cf_status_campaign_step", "status:draft", title="Answer, replan or write a campaign")
async def cf_status_campaign_step(campaign_id: str, action: Annotated[Literal["answer", "replan", "generate"], Field(description="answer = reply to the AI's questions; replan = change the plan; generate = write all the posts")],
                                  answers: Annotated[dict[str, str] | None, Field(description="For answer: {question id: answer}")] = None,
                                  instruction: Annotated[str, Field(max_length=300, description="For replan: what to change")] = "") -> dict[str, Any]:
    """Moves a campaign forward. All three run in the background; poll cf_status_get_campaign. Generating writes drafts only: they are posted after cf_status_approve_campaign."""
    if action == "answer":
        r = await api.post(f"/api/status/campaigns/{campaign_id}/answer", tool="cf_status_campaign_step", json={"answers": answers or {}})
    elif action == "replan":
        r = await api.post(f"/api/status/campaigns/{campaign_id}/replan", tool="cf_status_campaign_step", json={"instruction": instruction})
    else:
        r = await api.post(f"/api/status/campaigns/{campaign_id}/generate", tool="cf_status_campaign_step")
    return {"campaign": _campaign(r.get("campaign") or {}, full=True)}


@tool("cf_status_approve_campaign", "status:post", title="Approve a Status campaign", destructive=True, open_world=True)
async def cf_status_approve_campaign(campaign_id: str) -> Any:
    """Schedules every post of the campaign at its planned time: from then on they go out to the Status audience by themselves. Show the user the posts first (cf_status_calendar, cf_status_get_image) and get a clear yes."""
    return await api.post(f"/api/status/campaigns/{campaign_id}/approve", tool="cf_status_approve_campaign")


@tool("cf_status_campaign_control", "status:draft", title="Pause, resume or cancel a campaign", idempotent=True)
async def cf_status_campaign_control(campaign_id: str, action: Literal["pause", "resume", "cancel"]) -> Any:
    """pause = scheduled posts go back to drafts; cancel = the campaign ends; resume (needs the permission status:post) schedules the drafts again."""
    return await api.post(f"/api/status/campaigns/{campaign_id}/{action}", tool="cf_status_campaign_control")


@tool("cf_status_update_brand", "status:draft", title="Edit the Status brand kit", idempotent=True)
async def cf_status_update_brand(accent: Annotated[str | None, Field(max_length=9, description="Colour like #1a73e8")] = None, dark: Annotated[str | None, Field(max_length=9)] = None, ink: Annotated[str | None, Field(max_length=9)] = None,
                                 footer: Annotated[str | None, Field(max_length=160)] = None, button_text: Annotated[str | None, Field(max_length=40)] = None,
                                 button_link: Annotated[str | None, Field(max_length=300, description="https://... or wa")] = None, wa_number: Annotated[str | None, Field(max_length=40)] = None,
                                 wa_text: Annotated[str | None, Field(max_length=120)] = None, templates: Annotated[str | None, Field(max_length=300, description="Comma-separated design names")] = None,
                                 offers: Annotated[str | None, Field(max_length=2000, description="The current offers the AI may use; only what the user told you")] = None,
                                 language: Literal["English", "Roman Urdu", "Urdu"] | None = None, image_style: Literal["card", "ai", "mixed"] | None = None) -> dict[str, Any]:
    """Changes only the fields you pass (colours, footer, button, offers, language, designs). The audience lists, autopilot and the AI spending limits are not changed here. Needs the admin role."""
    body = {k: v for k, v in dict(accent=accent, dark=dark, ink=ink, footer=footer, button_text=button_text, button_link=button_link, wa_number=wa_number, wa_text=wa_text, templates=templates,
                                  offers=offers, language=language, image_style=image_style).items() if v is not None}
    if not body:
        return {"changed": False, "message": "Nothing to change."}
    return await api.call("PATCH", "/api/agent/status/brand", tool="cf_status_update_brand", json=body)


@tool("cf_status_set_autopilot", "status:post", title="Status autopilot on/off and times", destructive=True, open_world=True)
async def cf_status_set_autopilot(auto: bool | None = None, times: Annotated[str | None, Field(max_length=40, description="Up to 5 local times, e.g. 11:00,19:00")] = None,
                                  per_day: Annotated[int | None, Field(ge=1, le=5)] = None, approval_id: Annotated[str, Field(description="Only after the user approved it on the web page")] = "") -> dict[str, Any]:
    """Autopilot makes a post by itself at the set times (needs a plan that includes it). While posts wait for review, switching it on is fine. If posts would go out WITHOUT review the answer is needs_human_approval with a link: give it to the user, then repeat with approval_id."""
    body = {k: v for k, v in dict(auto=auto, times=times, per_day=per_day).items() if v is not None}
    if approval_id:
        body["approval_id"] = approval_id
    if not body:
        return {"changed": False, "message": "Nothing to change."}
    return await api.call("PATCH", "/api/agent/status/autopilot", tool="cf_status_set_autopilot", json=body)



# ---------------------------------------------------------------- pictures from the web, AI pictures, story videos and sending a draft
def _idea(headline: str, sub: str, caption: str) -> dict[str, str]:
    return {"headline": headline, "sub": sub, "caption": caption}


@tool("cf_status_find_web_pictures", "status:draft", title="Find free-to-use photos for a Status post", open_world=True)
async def cf_status_find_web_pictures(headline: Annotated[str, Field(min_length=1, max_length=120, description="The headline of the post (the finished post is drawn with it so the user judges the real result)")],
                                      query: Annotated[str, Field(max_length=120, description="2-4 ENGLISH keywords of concrete things a photographer would shoot, e.g. 'call center headset', 'laptop office team' (not 'automation')")] = "",
                                      url: Annotated[str, Field(max_length=500, description="Instead of a search: a picture or page link the user gave (the page's preview picture is used; the user is responsible for having the right to use it)")] = "",
                                      sub: Annotated[str, Field(max_length=160)] = "", caption: Annotated[str, Field(max_length=900)] = "",
                                      count: Annotated[int, Field(ge=1, le=6)] = 4,
                                      branded: Annotated[bool, Field(description="True = the finished post has the words, brand colours and logo on the picture; false = the picture alone")] = True) -> dict[str, Any]:
    """Free photos only from sources whose licence lets a business use and change them (Wikimedia Commons, Openverse: CC0, public domain, CC BY; the author of a CC BY photo is credited in the caption automatically). No credits are used. The pictures are kept for 2 hours: look at them with cf_status_get_candidate_image, let the user choose, then cf_status_save_candidates."""
    r = await api.post("/api/agent/status/web-pictures", tool="cf_status_find_web_pictures", json={"idea": _idea(headline, sub, caption), "query": query, "url": url, "count": count, "branded": branded})
    cands = [{k: clip(c.get(k), 200) for k in ("id", "title", "credit", "license", "source", "page") if c.get(k)} for c in (r.get("candidates") or [])]
    return untrusted({"candidates": cands, "template": r.get("template"), "note": r.get("note", ""), "keptMinutes": r.get("keptMinutes"),
                      "next": "Show each picture (cf_status_get_candidate_image), ask which to keep, then cf_status_save_candidates with the same headline, sub, caption and the template shown here."})


@tool("cf_status_get_candidate_image", "status:read", title="See a found or made picture as the finished post", read=True, structured=False)
async def cf_status_get_candidate_image(candidate_id: Annotated[str, Field(max_length=40)]) -> list[Any]:
    """The preview of a picture that was found (cf_status_find_web_pictures) or made (cf_status_job) and is not a draft yet: the picture with the words, colours and logo drawn on it, as the post will look."""
    data, ctype = await api.get_bytes(f"/api/agent/status/candidates/{candidate_id}/image", tool="cf_status_get_candidate_image")
    if not ctype.startswith("image/"):
        return ["This picture is no longer available."]
    return [Image(data=data, format="jpeg"), "The finished post with this picture."]


@tool("cf_status_save_candidates", "status:draft", title="Keep the chosen pictures as draft posts")
async def cf_status_save_candidates(candidate_ids: Annotated[list[Annotated[str, Field(max_length=40)]], Field(min_length=1, max_length=3)], headline: Annotated[str, Field(min_length=1, max_length=120)],
                                    sub: Annotated[str, Field(max_length=160)] = "", caption: Annotated[str, Field(max_length=900)] = "", branded: bool = True,
                                    template: Annotated[str, Field(max_length=30, description="The template cf_status_find_web_pictures returned")] = "") -> dict[str, Any]:
    """The chosen pictures become DRAFT posts with those words (a CC BY photo's author is added to the caption). Nothing is posted; use cf_status_publish for that."""
    r = await api.post("/api/agent/status/candidates/save", tool="cf_status_save_candidates", json={"ids": candidate_ids, "idea": _idea(headline, sub, caption), "branded": branded, "template": template})
    return {"posts": [_post(p) for p in (r.get("posts") or [])], "next": "Drafts saved. Nothing is posted yet. Show them with cf_status_get_image, then cf_status_publish."}


class PicturePrompt(BaseModel):
    title: str = Field(default="", max_length=60)
    prompt: str = Field(min_length=3, max_length=600, description="One concrete English sentence, vertical 9:16, no text or letters in the picture; show the SERVICE (workflow nodes, a phone with chat bubbles), not an abstract backdrop")


@tool("cf_status_make_pictures", "status:make", title="Make AI pictures for a post (uses credits, the owner approves first)", destructive=True)
async def cf_status_make_pictures(headline: Annotated[str, Field(min_length=1, max_length=120)], pictures: Annotated[list[PicturePrompt], Field(min_length=1, max_length=3, description="2-3 DIFFERENT directions")],
                                  sub: Annotated[str, Field(max_length=160)] = "", caption: Annotated[str, Field(max_length=900)] = "", branded: bool = True,
                                  template: Annotated[str, Field(max_length=30)] = "", approval_id: Annotated[str, Field(description="Empty the first time. After the owner approved on the link, repeat the SAME call with the approval id")] = "") -> dict[str, Any]:
    """AI pictures cost credits. The first call answers needs_human_approval with a link: the owner sees the prompts and the price there and approves. Repeat the identical call with approval_id and a job is queued (about a minute): follow it with cf_status_job."""
    return await api.post("/api/agent/status/pictures", tool="cf_status_make_pictures", json={"idea": _idea(headline, sub, caption), "images": [i.model_dump() for i in pictures], "branded": branded,
                                                                                               "template": template, "approval_id": approval_id})


class VideoScene(BaseModel):
    title: str = Field(default="", max_length=60)
    prompt: str = Field(min_length=3, max_length=700, description="English: ONE subject, ONE action, ONE calm camera move, no text in the scene")
    seconds: int = Field(default=5, ge=3, le=8)
    say: str = Field(default="", max_length=240, description="The spoken line when a voice is chosen: at most 2.2 words per second in English (1.8 in Urdu), Urdu script for the Urdu voice. Empty = silence in this scene")


@tool("cf_status_make_video", "status:make", title="Make a story video (uses credits, the owner approves first)", destructive=True)
async def cf_status_make_video(headline: Annotated[str, Field(min_length=1, max_length=120)], scenes: Annotated[list[VideoScene], Field(min_length=2, max_length=4, description="2-4 scenes of one story, 3-8 s each, 24 s at most together")],
                               voice: Annotated[Literal["none", "en_m", "en_f", "ur_m"], Field(description="none = silent. en_f/en_m = English woman/man, ur_m = Urdu man. ASK THE OWNER: never choose for them")] = "none",
                               brand: Annotated[Literal["logo", "name", "none"], Field(description="logo = the workspace logo, name = the company name, none = unbranded. ASK THE OWNER")] = "name",
                               style_anchor: Annotated[str, Field(max_length=600, description="English: who the people are, clothes, place, light, colours: put in front of every scene so they look like one film")] = "",
                               sub: Annotated[str, Field(max_length=160)] = "", caption: Annotated[str, Field(max_length=900)] = "", outro_headline: Annotated[str, Field(max_length=60)] = "",
                               outro_cta: Annotated[str, Field(max_length=50)] = "", outro_contact: Annotated[str, Field(max_length=90)] = "", outro_say: Annotated[str, Field(max_length=120, description="At most 5 words")] = "",
                               approval_id: Annotated[str, Field(description="Empty the first time. After the owner approved on the link, repeat the SAME call with the approval id")] = "") -> dict[str, Any]:
    """A short vertical story video: your scenes as AI clips joined with a closing card, the logo or the company name on every scene, and an optional voice-over. It costs credits (about 600-700 per 5 s scene): the first call answers needs_human_approval with a link where the owner sees every scene, the spoken lines, the voice, the branding and the price. Repeat the identical call with approval_id and a job is queued (1-4 minutes): poll cf_status_job every 20-30 seconds. The result is a DRAFT."""
    plan = {"idea": _idea(headline, sub, caption), "style_anchor": style_anchor, "scenes": [sc.model_dump() for sc in scenes],
            "outro": {"headline": outro_headline, "cta": outro_cta, "contact": outro_contact, "say": outro_say}}
    return await api.post("/api/agent/status/video", tool="cf_status_make_video", json={"plan": plan, "voice": voice, "brand": brand, "approval_id": approval_id})


@tool("cf_status_job", "status:read", title="State of a picture or video job", read=True)
async def cf_status_job(job_id: Annotated[str, Field(max_length=40)]) -> dict[str, Any]:
    """queued | running | done | failed. When done: a video job gives the draft post (look at it with cf_status_get_post), a pictures job gives the pictures (cf_status_get_candidate_image). A failed job says why; clips already made are kept for an hour, so asking again costs nothing more."""
    return await api.get(f"/api/agent/status/jobs/{job_id}", tool="cf_status_job")


@tool("cf_status_publish", "status:post", title="Send a draft to the Status and/or groups (the owner approves first)", destructive=True, open_world=True)
async def cf_status_publish(post_id: str, destination: Annotated[Literal["status", "both", "groups"], Field(description="status = the owner's WhatsApp Status; groups = groups and people; both. A video can only go to the Status. ASK THE OWNER where it should go")],
                            when: Annotated[datetime | None, Field(description="Empty = right now. Otherwise the time (with its UTC offset) it should go out")] = None,
                            number_id: Annotated[str, Field(max_length=40, description="The WhatsApp number to send from (cf_list_numbers); needed for groups")] = "",
                            chat_ids: Annotated[list[Annotated[str, Field(max_length=80)]], Field(max_length=100, description="Group / chat ids from cf_list_groups or cf_list_chats; needed for groups. Sending to groups also needs the chats:send permission")] = [],  # noqa: B006
                            approval_id: Annotated[str, Field(description="Empty the first time. After the owner approved on the link, repeat the SAME call with the approval id")] = "") -> dict[str, Any]:
    """Sends a finished DRAFT: the picture and caption to the chosen groups and people (one by one, a gap between chats, the number's daily cap, STOP leads skipped) and/or to the owner's Status, now or at a time. The first call answers needs_human_approval with a link where the owner sees the post, every chat and the time. Test mode (dry-run) still stops real sending."""
    r = await api.post("/api/agent/status/publish", tool="cf_status_publish", json={"post_id": post_id, "destination": destination, "when": when.isoformat() if when else None, "instance_id": number_id,
                                                                                    "chat_ids": chat_ids, "approval_id": approval_id})
    return r
