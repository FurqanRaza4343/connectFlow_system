"""Workspaces (brands): one login can belong to several workspaces; the switcher at the top of the app moves between them.

Every workspace is a complete, separate system (its own numbers, Outreach, leads, Status, AI persona, plan). Nothing is shared between them: the whole API is
tenant-scoped, and the only thing that changes here is WHICH of the user's memberships a request works in (see deps.pick_membership: header, cookie, oldest).
A new workspace can be created by the platform owner only for now; its plan is then set in the admin panel."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import Ctx, csrf_guard, pick_membership, session_user, set_workspace_cookie, user_memberships, wanted_workspaces
from ..models import AuditLog, Instance, Membership, Notification, Tenant, User
from .auth import _me

router = APIRouter(prefix="/api/workspaces", tags=["workspaces"])


def workspace_rows(db: Session, user: User, active_id: str) -> list[dict[str, Any]]:
    """The user's workspaces with what the switcher shows: role, plan, brand colour, numbers (connected / all) and unread notifications."""
    rows = db.query(Membership, Tenant).join(Tenant, Tenant.id == Membership.tenant_id).filter(Membership.user_id == user.id).order_by(Tenant.created_at, Membership.id).all()
    ids = [t.id for _m, t in rows]
    nums = {tid: (int(total), int(ready or 0)) for tid, total, ready in
            db.query(Instance.tenant_id, func.count(Instance.id), func.sum(case((Instance.status == "ready", 1), else_=0))).filter(Instance.tenant_id.in_(ids)).group_by(Instance.tenant_id).all()} if ids else {}
    unread = {tid: int(n) for tid, n in db.query(Notification.tenant_id, func.count(Notification.id)).filter(Notification.tenant_id.in_(ids), Notification.read.is_(False)).group_by(Notification.tenant_id).all()} if ids else {}
    return [{"id": t.id, "name": t.name, "role": m.role, "color": t.brand_color, "plan": {"id": t.plan.id, "name": t.plan.name}, "active": t.id == active_id, "suspended": t.status != "active",
             "numbers": {"total": nums.get(t.id, (0, 0))[0], "ready": nums.get(t.id, (0, 0))[1]}, "unread": unread.get(t.id, 0)} for m, t in rows]


def _ctx_for(db: Session, user: User, tenant_id: str) -> Ctx:
    m = db.query(Membership).filter(Membership.user_id == user.id, Membership.tenant_id == tenant_id).first()
    if m is None:
        raise HTTPException(404, "You are not a member of that workspace.")
    t = db.get(Tenant, tenant_id)
    if t is None or (t.status != "active" and not user.is_platform_admin):
        raise HTTPException(403, "That workspace is suspended - contact support.")
    return Ctx(user=user, tenant=t, role=m.role)


class SwitchIn(BaseModel):
    tenantId: str = Field(min_length=1, max_length=64)


class CreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)


@router.get("")
def list_workspaces(request: Request, user: User = Depends(session_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    m = pick_membership(user_memberships(db, user.id), *wanted_workspaces(request))          # the same choice every other request makes
    return {"items": workspace_rows(db, user, m.tenant_id if m else ""), "canCreate": bool(user.is_platform_admin)}


@router.post("/switch")
def switch(body: SwitchIn, response: Response, user: User = Depends(session_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    ctx = _ctx_for(db, user, body.tenantId)
    set_workspace_cookie(response, body.tenantId)
    return _me(ctx)


@router.post("", status_code=201)
def create(body: CreateIn, response: Response, user: User = Depends(session_user), db: Session = Depends(get_db), _: None = Depends(csrf_guard)) -> dict[str, Any]:
    """A new, empty workspace (platform owner only). Growth plan with no trial clock: change it in the admin panel if it should be something else."""
    if not user.is_platform_admin:
        raise HTTPException(403, "Extra workspaces are not available on your plan yet.")
    name = " ".join(body.name.split())
    if len(name) < 2:
        raise HTTPException(422, "Give the workspace a name")
    t = Tenant(name=name, plan_id="growth", trial_ends_at=None)
    db.add(t)
    db.flush()
    db.add(Membership(user_id=user.id, tenant_id=t.id, role="owner"))
    db.add(AuditLog(tenant_id=t.id, user_id=user.id, action="workspace.create", detail=name[:200]))
    db.commit()
    set_workspace_cookie(response, t.id)
    return _me(Ctx(user=user, tenant=db.get(Tenant, t.id), role="owner"))
