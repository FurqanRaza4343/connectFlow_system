"""Long jobs an agent (MCP) asked for AFTER the owner approved the plan and its price: AI pictures and a story video.

Why a job and not just a call: a story video takes 1-4 minutes, an MCP tool call lives 60 seconds, and a process that is making a video dies when the server is deployed. So the approved plan is written as a row
(`agent_jobs`), the WORKER makes it (loop `agent_jobs_loop`, registered in worker.py), and the agent asks for its state (`GET /api/agent/status/jobs/{id}`). A job whose worker died is put back in the line
(the clips and the voice lines are kept for an hour, so making it again costs nothing more) at most MAX_ATTEMPTS times.

Safety on top of the owner's approval: one paid generation per workspace at a time (`status_agent.spend_lock`), at most MAX_OPEN_PER_TENANT open jobs per workspace, and a kill switch: while the Redis key
`agent:jobs:paused` exists the worker makes nothing (the server e2e sets it so that a test never spends real credits)."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from . import ai, status_agent, status_engine as eng, status_studio as studio, video_studio as vs
from .db import SessionLocal
from .deps import rds
from .models import AgentJob, AuditLog, Tenant

log = logging.getLogger("connectflow.agent_jobs")

PAUSE_KEY = "agent:jobs:paused"
STALE_AFTER = timedelta(minutes=15)       # a video waits at most 10 minutes for GlobalGPT: a job "running" longer than this lost its worker
MAX_ATTEMPTS = 2
MAX_OPEN_PER_TENANT = 3
TICK_S = 8
MAX_AT_ONCE = 2


def paused() -> bool:
    return bool(rds.exists(PAUSE_KEY))


def job_out(j: AgentJob) -> dict[str, Any]:
    return {"id": j.id, "kind": j.kind, "status": j.status, "result": j.result, "error": j.error, "attempts": j.attempts,
            "createdAt": j.created_at.isoformat() if j.created_at else None, "finishedAt": j.finished_at.isoformat() if j.finished_at else None}


def enqueue(db: Session, tenant_id: str, grant_id: str, kind: str, payload: dict[str, Any]) -> AgentJob:
    if db.query(AgentJob).filter(AgentJob.tenant_id == tenant_id, AgentJob.status.in_(("queued", "running"))).count() >= MAX_OPEN_PER_TENANT:
        raise eng.StatusError(429, f"{MAX_OPEN_PER_TENANT} jobs of this workspace are already waiting or running. Wait for one to finish (cf_status_job) and ask again.")
    j = AgentJob(tenant_id=tenant_id, grant_id=grant_id, kind=kind, payload=payload)
    db.add(j)
    db.commit()
    db.refresh(j)
    return j


def claim_next(now: datetime | None = None) -> str | None:
    """The next queued job, marked running (several workers are safe: SKIP LOCKED). First, a job whose worker died goes back in the line, or fails after MAX_ATTEMPTS."""
    now = now or datetime.now(timezone.utc)
    with SessionLocal() as db:
        for j in db.query(AgentJob).filter(AgentJob.status == "running", AgentJob.claimed_at < now - STALE_AFTER).with_for_update(skip_locked=True).all():
            if j.attempts >= MAX_ATTEMPTS:
                j.status, j.error, j.finished_at = "failed", "The server restarted twice while this was being made. Nothing more was charged: ask again.", now
            else:
                j.status = "queued"
        row = db.query(AgentJob).filter(AgentJob.status == "queued").order_by(AgentJob.created_at).with_for_update(skip_locked=True).first()
        if row is None:
            db.commit()
            return None
        row.status, row.claimed_at, row.attempts = "running", now, row.attempts + 1
        db.commit()
        return row.id


def _finish(db: Session, j: AgentJob, status: str, *, result: dict[str, Any] | None = None, error: str = "") -> None:
    j.status, j.result, j.error, j.finished_at = status, result, error[:500], datetime.now(timezone.utc)
    db.add(AuditLog(tenant_id=j.tenant_id, user_id=None, action="agent.job", detail=f"{j.kind} {status}"[:200]))
    db.commit()


async def run_job(job_id: str) -> None:
    """Makes one claimed job. Never raises: the outcome is written on the row."""
    with SessionLocal() as db:
        j = db.get(AgentJob, job_id)
        t = db.get(Tenant, j.tenant_id) if j else None
        if j is None or t is None or j.status != "running":
            return
        try:
            async with status_agent.spend_lock(t.id):
                if j.kind == "video":
                    plan = vs.clean_plan(j.payload)
                    s = await vs.make_story_video(db, t, j.payload)
                    result: dict[str, Any] = {"post": status_agent._post_card(s), "scenes": len(plan["scenes"]), "seconds": vs.total_seconds(plan), "voice": plan["voice"], "brand": plan["brand"],
                                              "next": "A DRAFT was made. Show it to the owner (cf_status_get_post), then schedule or publish it (cf_status_publish, which asks the owner again)."}
                else:
                    pl = ai.normalize_plan({"idea": j.payload.get("idea"), "images": j.payload.get("images")}, "picture")
                    out = await studio.make_pictures(db, t, pl, len(pl["images"]), round_=int(j.payload.get("round") or 0), branded=bool(j.payload.get("branded", True)), template=str(j.payload.get("template") or ""))
                    for c in out["candidates"]:
                        rds.set(f"status:cand:{t.id}:{c['id']}:thumb", c["thumb"], ex=studio.CAND_TTL)       # the finished-post preview the agent can look at (cf_status_get_candidate_image)
                    result = {"candidates": [{"id": c["id"], "title": c["title"]} for c in out["candidates"]], "note": out.get("note", ""), "keptMinutes": out.get("ttlMinutes", 120),
                              "next": "Show the pictures (cf_status_get_candidate_image) and let the owner choose, then cf_status_save_candidates."}
            _finish(db, j, "done", result=result)
        except eng.StatusError as e:
            if e.status == 409 and "Another generation" in str(e):
                j.status, j.claimed_at, j.attempts = "queued", None, max(0, j.attempts - 1)           # the workspace is busy with another generation: wait in the line
                db.commit()
            else:
                db.rollback()
                _finish(db, j, "failed", error=str(e))
        except Exception:  # noqa: BLE001 - one broken job must not stop the worker; the owner is told it failed
            log.exception("agent job %s failed", job_id)
            db.rollback()
            _finish(db, j, "failed", error="It could not be made (an unexpected error). Nothing more was charged: clips and voice lines already made are kept for an hour.")


async def agent_jobs_loop() -> None:
    running: set[asyncio.Task[None]] = set()
    while True:
        try:
            if not paused() and len(running) < MAX_AT_ONCE:
                jid = await asyncio.to_thread(claim_next)
                if jid:
                    t = asyncio.create_task(run_job(jid))
                    running.add(t)
                    t.add_done_callback(running.discard)
                    await asyncio.sleep(1)
                    continue
        except Exception:  # noqa: BLE001
            log.exception("agent jobs loop error")
        await asyncio.sleep(TICK_S)
