"""Reply templates: a ready-made answer (when to use it, the exact text, up to 4 files / links of the media library) that the AI may send when a customer asks
for it, e.g. 'address / location' (text + map picture + PDF) or 'our services' (text + brochure).

Reads need role viewer, writes need operator. Every query is filtered by tenant_id. The files must belong to the same workspace."""
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import assetlib, media
from ..db import get_db
from ..deps import TCtx, need_role
from ..models import Asset, AuditLog, ReplyTemplate

router = APIRouter(prefix="/api/templates", tags=["reply templates"])


class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    prompt: str = Field(default="", max_length=600)   # when the AI should use it
    body: str = Field(default="", max_length=media.TEMPLATE_BODY_MAX + 500)
    assetIds: list[str] = Field(default_factory=list, max_length=20)
    enabled: bool = True


def _assets(db: Session, tenant_id: str) -> dict[str, Asset]:
    return {a.id: a for a in db.query(Asset).filter(Asset.tenant_id == tenant_id).all() if a.storage_key or a.kind == "link"}


def _clean(db: Session, ctx: TCtx, body: TemplateIn) -> dict[str, Any]:
    name = body.name.strip()
    prompt = media.clean_prompt(body.prompt)
    text = body.body.strip()
    if not name:
        raise HTTPException(422, "Give the template a name")
    if len(prompt) < 8:
        raise HTTPException(422, "Say when the AI should use it (at least a few words), e.g. “when the customer asks for our address or location”")
    if len(text) > media.TEMPLATE_BODY_MAX:
        raise HTTPException(422, f"The text can be at most {media.TEMPLATE_BODY_MAX} characters")
    ids = list(dict.fromkeys(body.assetIds))
    if len(ids) > media.TEMPLATE_MAX_ASSETS:
        raise HTTPException(422, f"A template can carry at most {media.TEMPLATE_MAX_ASSETS} files or links")
    have = _assets(db, ctx.tenant.id)
    if any(i not in have for i in ids):
        raise HTTPException(422, "Some chosen files do not exist in your library")
    if not text and not ids:
        raise HTTPException(422, "A template needs a text, a file, or both")
    return {"name": name[:80], "prompt": prompt, "body": text, "asset_ids": ids, "enabled": body.enabled}


@router.get("")
def list_templates(ctx: TCtx = Depends(need_role("viewer")), db: Session = Depends(get_db)) -> dict[str, Any]:
    by_id = _assets(db, ctx.tenant.id)
    rows = db.query(ReplyTemplate).filter(ReplyTemplate.tenant_id == ctx.tenant.id).order_by(ReplyTemplate.created_at).all()
    return {"items": [assetlib.template_out(t, by_id) for t in rows], "limit": media.MAX_TEMPLATES}


@router.post("", status_code=201)
def create_template(body: TemplateIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    if db.query(ReplyTemplate).filter(ReplyTemplate.tenant_id == ctx.tenant.id).count() >= media.MAX_TEMPLATES:
        raise HTTPException(409, f"You can keep up to {media.MAX_TEMPLATES} templates. Delete one you no longer use.")
    t = ReplyTemplate(tenant_id=ctx.tenant.id, **_clean(db, ctx, body))
    db.add(t)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="template.create", detail=t.name))
    db.commit()
    return assetlib.template_out(t, _assets(db, ctx.tenant.id))


def _own(db: Session, ctx: TCtx, template_id: str) -> ReplyTemplate:
    t = db.query(ReplyTemplate).filter(ReplyTemplate.id == template_id, ReplyTemplate.tenant_id == ctx.tenant.id).first()
    if not t:
        raise HTTPException(404, "template not found")
    return t


@router.put("/{template_id}")
def update_template(template_id: str, body: TemplateIn, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, Any]:
    t = _own(db, ctx, template_id)
    for k, v in _clean(db, ctx, body).items():
        setattr(t, k, v)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="template.update", detail=t.name))
    db.commit()
    return assetlib.template_out(t, _assets(db, ctx.tenant.id))


@router.delete("/{template_id}")
def delete_template(template_id: str, ctx: TCtx = Depends(need_role("operator")), db: Session = Depends(get_db)) -> dict[str, bool]:
    t = _own(db, ctx, template_id)
    db.add(AuditLog(tenant_id=ctx.tenant.id, user_id=ctx.user.id, action="template.delete", detail=t.name))
    db.delete(t)
    db.commit()
    return {"ok": True}
