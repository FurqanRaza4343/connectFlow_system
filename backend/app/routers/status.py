"""WhatsApp Status (24-hour stories): posts, brand kit + autopilot, AI ideas, campaigns (planner), calendar and charts. Scoped to the caller's workspace.

Everything slow runs in the worker (campaign planning / writing) or is a single short call (ideas, preview). See docs/STATUS.md."""
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import ai, status_agent as agent, status_campaigns as camp, status_engine as eng, status_render as render, status_studio as studio
from ..db import get_db
from ..deps import TCtx, need_role
from .. import status_creativity as cre
from ..models import AuditLog, Instance, OutreachProfile, StatusPost
from ..storage import StorageError, get_storage

router = APIRouter(prefix="/api/status", tags=["status"])


class PostIn(BaseModel):
    mode: str = "own"
    kind: str = "image"
    template: str = "gradient"
    headline: str = Field(default="", max_length=120)
    sub: str = Field(default="", max_length=160)
    badge: str = Field(default="", max_length=14)
    cta: str = Field(default="", max_length=40)
    caption: str = Field(default="", max_length=900)
    link: str = Field(default="", max_length=200)
    btn_link: str = Field(default="", max_length=300)
    prompt: str = Field(default="", max_length=800)
    image_prompt: str = Field(default="", max_length=300)
    accent: str = ""
    dark: str = ""
    ink: str = ""
    overlay: int = 48
    pos: str = "center"
    plain: bool = False
    fit: str = ""                   # how a picture sits in the story: "" (automatic) | contain (whole picture) | cover (fills the screen)
    zoom: int = Field(default=100, ge=30, le=400)     # percent
    px: int = Field(default=0, ge=-100, le=100)       # move left / right (% of the story width)
    py: int = Field(default=0, ge=-100, le=100)       # move up / down (% of the story height)
    style: str = "card"             # card | ai | own (own = bg_upload from /upload)
    bg_upload: str = Field(default="", max_length=200)
    action: str = "draft"            # draft | schedule | post
    scheduled_at: datetime | None = None
    new_background: bool = False


class PreviewIn(PostIn):
    post_id: str = ""               # a post being edited: its own uploaded picture is used when no new one was chosen


class IdeasIn(BaseModel):
    prompt: str = Field(default="", max_length=800)
    count: int = Field(default=3, ge=1, le=3)


class WriteIn(BaseModel):
    prompt: str = Field(default="", max_length=800)         # optional: what the post should be about (empty = the AI decides from the business data)
    scheduled_at: datetime | None = None                    # the day / time clicked in the calendar (kept on the draft)
    visual: str = "auto"                                    # auto (by AI Creativity) | card | picture | video


class StudioPlanIn(BaseModel):
    kind: str = "picture"                                   # picture | video
    prompt: str = Field(default="", max_length=800)         # optional: what the post should be about (empty = the AI decides from the business data)
    plan: dict[str, Any] | None = None                      # a plan the owner already saw (to change it)
    feedback: str = Field(default="", max_length=600)       # what the owner wants changed


class StudioPicturesIn(BaseModel):
    plan: dict[str, Any]
    count: int = Field(default=1, ge=1, le=3)
    round: int = Field(default=0, ge=0, le=50)              # +1 for every "make them again"


class StudioUseIn(BaseModel):
    plan: dict[str, Any]
    candidate_ids: list[str] = Field(min_length=1, max_length=3, description="the pictures the owner kept")
    prompt: str = Field(default="", max_length=800)
    scheduled_at: datetime | None = None


class StudioVideoIn(BaseModel):
    plan: dict[str, Any]
    seconds: int = Field(default=5, ge=3, le=15)
    prompt: str = Field(default="", max_length=800)
    scheduled_at: datetime | None = None


class UploadIn(BaseModel):
    data_url: str = Field(max_length=5_000_000)


class WhenIn(BaseModel):
    scheduled_at: datetime


class ProfileIn(BaseModel):
    instance_id: str | None = None
    auto: bool | None = None
    times: str | None = None
    per_day: int | None = None
    approval: str | None = None
    image_style: str | None = None
    image_daily_cap: int | None = None
    image_monthly_cap: int | None = None
    language: str | None = None
    footer: str | None = None
    accent: str | None = None
    dark: str | None = None
    ink: str | None = None
    button_text: str | None = None
    button_link: str | None = None
    wa_number: str | None = None
    wa_text: str | None = None
    templates: str | None = None
    offers: str | None = None
    recipients: str | None = None
    use_contacts: bool | None = None
    creativity_video: bool | None = None            # AI Creativity may also make short videos
    creativity_credits: int | None = Field(default=None, ge=0, le=100000)      # GlobalGPT credits this workspace may spend in a month


class PhotoIn(BaseModel):
    key: str = Field(max_length=200)
    note: str = Field(default="", max_length=80)


class CampaignIn(BaseModel):
    brief: str = Field(max_length=1200)
    name: str = Field(default="", max_length=80)
    goal: str = "awareness"
    days: int = Field(default=7, ge=1, le=45)
    interval_hours: int = 0
    per_day: int = Field(default=1, ge=1, le=5)
    window_from: str = "10:00"
    window_to: str = "21:00"
    start_date: str = ""
    language: str = ""
    style: str = "card"
    photos: list[PhotoIn] = Field(default_factory=list, max_length=60)   # the owner's own pictures (uploaded first with /upload)
    fill_cards: bool = True       # the posts without a picture of their own become free designed cards
    photo_text: bool = False      # draw the headline on the owner's pictures (off = the picture as it is, the text goes in the caption)


class AnswersIn(BaseModel):
    answers: dict[str, str] = {}


class TextIn(BaseModel):
    instruction: str = Field(default="", max_length=300)


def _profile_out(p: Any) -> dict[str, Any]:
    return {k: getattr(p, k) for k in ("instance_id", "auto", "times", "per_day", "approval", "image_style", "image_daily_cap", "image_monthly_cap", "language", "footer", "accent", "dark", "ink",
                                       "button_text", "button_link", "wa_number", "wa_text", "templates", "offers", "recipients", "use_contacts", "creativity_video", "creativity_credits")}


def _audit(db: Session, ctx: TCtx, action: str, detail: str = "") -> None:
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action=action, detail=detail[:300]))
    db.commit()


# ---------------------------------------------------------------- overview + settings
@router.get("")
def overview(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    p = eng.get_profile(db, ctx.tenant.id)
    op = db.get(OutreachProfile, ctx.tenant.id)
    posts = db.query(StatusPost).filter(StatusPost.tenant_id == ctx.tenant.id).order_by(StatusPost.created_at.desc()).limit(60).all()
    inst = eng.pick_instance(db, ctx.tenant.id, p)
    return {
        "posts": [eng.post_out(s) for s in posts], "usage": eng.usage_out(db, ctx.tenant.id), "profile": _profile_out(p),
        "capabilities": {"renderer": render.renderer_available(), "aiImages": cre.available(), "creativity": cre.budget(db, ctx.tenant, p), "templates": render.TEMPLATES, "plan": eng.plan_limits(ctx.tenant.plan_id),
                         "dryRun": bool(op.dry_run) if op else True, "timezone": (op.timezone if op else "UTC"), "numberReady": bool(inst), "numbers": [{"id": i.id, "label": i.label, "phone": i.phone, "status": i.status} for i in db.query(Instance).filter(Instance.tenant_id == ctx.tenant.id, Instance.over_limit.is_(False)).order_by(Instance.created_at).all()], "audience": len(eng.audience(db, ctx.tenant.id, p)), "contactsFound": len(eng.cached_contacts(inst.id)) if inst else 0,
                         "fake": False},
    }


@router.put("/profile")
def update_profile(body: ProfileIn, ctx: TCtx = Depends(need_role("admin")), db: Session = Depends(get_db)) -> dict[str, Any]:
    p = eng.update_profile(db, ctx.tenant.id, ctx.tenant.plan_id, body.model_dump(exclude_unset=True))
    _audit(db, ctx, "status.profile")
    return _profile_out(p)


@router.post("/contacts/refresh")
async def refresh_contacts(ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Read the connected number's WhatsApp contacts (needed once, then every 6 hours by itself) so the Status audience can use them."""
    p = eng.get_profile(db, ctx.tenant.id)
    inst = eng.pick_instance(db, ctx.tenant.id, p)
    if not inst:
        raise eng.StatusError(409, "No WhatsApp number is connected and ready")
    try:
        found = await eng.refresh_contacts(db, inst)
    except eng.wa_client.WAError as e:
        raise eng.StatusError(502, f"WhatsApp did not return the contacts ({str(e)[:140]}). Try again in a minute.")
    return {"found": found, "used": min(found, eng.MAX_AUDIENCE), "audience": len(eng.audience(db, ctx.tenant.id, p))}


# ---------------------------------------------------------------- ideas / preview / upload
@router.post("/ideas")
async def ideas(body: IdeasIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"ideas": await eng.make_ideas(db, ctx.tenant, body.prompt, body.count)}
    except ai.AILimitError as e:
        raise eng.StatusError(e.status, str(e))


@router.post("/write", status_code=201)
async def write(body: WriteIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """"Write with AI": one post made entirely by the AI (text and, when AI Creativity is on, the picture) as a draft with the planned time. Not a campaign."""
    try:
        s = await eng.write_post(db, ctx.tenant, body.prompt, body.scheduled_at, body.visual)
    except ai.AILimitError as e:
        raise eng.StatusError(e.status, str(e))
    _audit(db, ctx, "status.write", s.id)
    return {"post": eng.post_out(s)}


# ---------------------------------------------------------------- the AI agent (AG-UI): docs/STATUS_AGENT.md
@router.post("/agent/run")
async def agent_run(body: agent.RunInput, ctx: TCtx = Depends(need_role("operator"))) -> StreamingResponse:
    """AG-UI endpoint: the page posts a RunAgentInput, the answer is a stream of AG-UI events (Server-Sent Events)."""
    return StreamingResponse(agent.run_stream(ctx.tenant.id, ctx.user.id, body), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- the studio: plan first, make after the owner approved (docs/STATUS.md)
@router.post("/studio/plan")
async def studio_plan(body: StudioPlanIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The AI reads the business data and plans ONE post (idea + 2-3 picture prompts, or a video story and its length). With ``plan`` + ``feedback`` it changes that plan. Spends no credits."""
    try:
        return await studio.plan(db, ctx.tenant, kind=body.kind, prompt=body.prompt, current=body.plan, feedback=body.feedback)
    except ai.AILimitError as e:
        raise eng.StatusError(e.status, str(e))


@router.post("/studio/pictures")
async def studio_pictures(body: StudioPicturesIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The owner approved the plan: make the pictures (credits are spent here). They come back as candidates to choose from."""
    out = await studio.make_pictures(db, ctx.tenant, body.plan, body.count, round_=body.round)
    _audit(db, ctx, "status.studio.pictures", f"{len(out['candidates'])} picture(s)")
    return out


@router.post("/studio/use", status_code=201)
async def studio_use(body: StudioUseIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    posts = await studio.use_pictures(db, ctx.tenant, body.plan, body.candidate_ids, brief=body.prompt, when=body.scheduled_at)
    for s in posts:
        _audit(db, ctx, "status.studio.use", s.id)
    return {"posts": [eng.post_out(s) for s in posts]}


@router.post("/studio/video", status_code=201)
async def studio_video(body: StudioVideoIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    """The owner approved the story and the length: make the clip (credits are spent here; it can take a few minutes). A draft post."""
    s = await studio.make_video(db, ctx.tenant, body.plan, body.seconds, brief=body.prompt, when=body.scheduled_at)
    _audit(db, ctx, "status.studio.video", s.id)
    return {"post": eng.post_out(s)}


@router.post("/preview")
async def preview(body: PreviewIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    import base64
    bg = body.bg_upload if body.style == "own" and body.bg_upload else ""
    if bg and not eng.rds.exists(f"status:upload:{ctx.tenant.id}:{bg}"):
        raise eng.StatusError(422, "The uploaded picture is missing or expired: upload it again")
    if not bg and body.post_id:      # editing a post that already has its own picture or an AI picture (it belongs to this workspace: get_post checks)
        mine = eng.get_post(db, ctx.tenant.id, body.post_id)
        if mine.bg_key and (mine.bg_is_upload or body.style == "ai"):
            bg = mine.bg_key
    png = await eng.preview_png(db, ctx.tenant, body.model_dump(exclude={"post_id"}), bg)
    return {"png": "data:image/png;base64," + base64.b64encode(png).decode()}


@router.post("/upload")
async def upload(body: UploadIn, ctx: TCtx = Depends(need_role("operator"))) -> dict[str, str]:
    return {"file": await eng.save_upload(ctx.tenant.id, body.data_url)}


# ---------------------------------------------------------------- posts
@router.post("/posts", status_code=201)
async def create_post(body: PostIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    if body.action not in ("draft", "schedule", "post"):
        raise eng.StatusError(422, "action must be draft, schedule or post")
    s = await eng.create_post(db, ctx.tenant, body.model_dump(), action=body.action, scheduled_at=body.scheduled_at, style=body.style, bg_upload=body.bg_upload if body.style == "own" else "")
    _audit(db, ctx, "status.create", s.id)
    return {"post": eng.post_out(s)}


@router.put("/posts/{post_id}")
async def update_post(post_id: str, body: PostIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    s = await eng.update_post(db, ctx.tenant, post_id, body.model_dump(), style=body.style, bg_upload=body.bg_upload if body.style == "own" else "", new_background=body.new_background)
    return {"post": eng.post_out(s)}


@router.get("/posts/{post_id}/image")
async def image(post_id: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> Response:
    s = eng.get_post(db, ctx.tenant.id, post_id)
    if not s.image_key:
        raise eng.StatusError(404, "no image")
    try:
        data = await get_storage().get(s.image_key)
    except StorageError as e:
        raise eng.StatusError(404, str(e))
    return Response(content=data, media_type="video/mp4" if s.kind == "video" else "image/png", headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/posts/{post_id}/post")
async def post_now(post_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    r = await eng.post_now(db, ctx.tenant.id, post_id, manual=True)
    _audit(db, ctx, "status.post", post_id)
    return r


@router.post("/posts/{post_id}/schedule")
def schedule(post_id: str, body: WhenIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"post": eng.post_out(eng.schedule_post(db, ctx.tenant.id, post_id, body.scheduled_at))}


@router.post("/posts/{post_id}/cancel")
def cancel(post_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    eng.cancel_post(db, ctx.tenant.id, post_id)
    return {"ok": True}


@router.post("/posts/{post_id}/delete-wa")
async def delete_wa(post_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    await eng.delete_from_whatsapp(db, ctx.tenant.id, post_id)
    _audit(db, ctx, "status.delete_wa", post_id)
    return {"ok": True}


@router.post("/posts/{post_id}/rewrite")
async def rewrite(post_id: str, body: TextIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"post": eng.post_out(await camp.rewrite_post(db, ctx.tenant, post_id, body.instruction))}
    except ai.AILimitError as e:
        raise eng.StatusError(e.status, str(e))


@router.delete("/posts/{post_id}")
async def remove(post_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    await eng.remove_post(db, ctx.tenant.id, post_id)
    return {"ok": True}


# ---------------------------------------------------------------- calendar + charts
@router.get("/calendar")
def calendar(month: str = Query(default=""), ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return camp.calendar(db, ctx.tenant.id, month)


@router.get("/stats")
def stats(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return camp.stats(db, ctx.tenant.id)


# ---------------------------------------------------------------- campaigns (the AI steps run in the worker; poll GET /campaigns/{id})
@router.get("/campaigns")
def list_campaigns(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"campaigns": camp.list_campaigns(db, ctx.tenant.id)}


@router.post("/campaigns", status_code=201)
def create_campaign(body: CampaignIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    c = camp.create_campaign(db, ctx.tenant, body.model_dump())
    _audit(db, ctx, "status.campaign.create", c.id)
    return {"campaign": camp.campaign_out(db, c)}


@router.get("/campaigns/{cid}")
def get_campaign(cid: str, ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"campaign": camp.campaign_out(db, camp.get_campaign(db, ctx.tenant.id, cid))}


@router.delete("/campaigns/{cid}")
async def delete_campaign(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    await camp.remove_campaign(db, ctx.tenant.id, cid)
    return {"ok": True}


@router.post("/campaigns/{cid}/answer")
def answer(cid: str, body: AnswersIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"campaign": camp.campaign_out(db, camp.answer_questions(db, ctx.tenant.id, cid, body.answers))}


@router.post("/campaigns/{cid}/replan")
def replan(cid: str, body: TextIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"campaign": camp.campaign_out(db, camp.replan(db, ctx.tenant.id, cid, body.instruction))}


@router.post("/campaigns/{cid}/generate")
def generate(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"campaign": camp.campaign_out(db, camp.request_generate(db, ctx.tenant.id, cid))}


@router.post("/campaigns/{cid}/approve")
def approve(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    r = camp.approve(db, ctx.tenant.id, cid)
    _audit(db, ctx, "status.campaign.approve", cid)
    return r


@router.post("/campaigns/{cid}/pause")
def pause(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    camp.pause(db, ctx.tenant.id, cid)
    return {"ok": True}


@router.post("/campaigns/{cid}/resume")
def resume(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    camp.resume(db, ctx.tenant.id, cid)
    return {"ok": True}


@router.post("/campaigns/{cid}/cancel")
def cancel_campaign(cid: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    camp.cancel(db, ctx.tenant.id, cid)
    return {"ok": True}
