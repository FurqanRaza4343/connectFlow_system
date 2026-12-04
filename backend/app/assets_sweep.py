"""Hourly housekeeping for the media library (runs in the worker):
  * upload reservations that never completed (a crash between 'reserve the quota' and 'store the file') are removed after an hour;
  * files on the local volume that no asset, thumbnail or variant refers to (failed uploads, deleted workspaces) are deleted after an hour.
Cloudinary objects are removed when their asset is deleted; the provider has no cheap 'list everything' call, so there is no sweep for it."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from . import storage
from .config import settings
from .db import SessionLocal
from .locks import leader
from .models import Asset, AssetVariant, StatusCampaign, StatusPost

log = logging.getLogger("assets")
MIN_AGE = 3600


def known_keys(db: Session) -> set[str]:
    """Every stored file that something still refers to (library assets, thumbnails, variants, WhatsApp Status pictures, the own pictures of a campaign)."""
    known: set[str] = set()
    for key, thumb in db.query(Asset.storage_key, Asset.thumb_key).filter(Asset.storage_backend == "local").all():
        known.update(k for k in (key, thumb) if k)
    known.update(k for (k,) in db.query(AssetVariant.storage_key).filter(AssetVariant.storage_backend == "local").all() if k)
    for img, bg in db.query(StatusPost.image_key, StatusPost.bg_key).filter((StatusPost.image_key != "") | (StatusPost.bg_key != "")).all():
        known.update(k for k in (img, bg) if k)   # WhatsApp Status pictures live in the same storage but are not library assets
    for (photos,) in db.query(StatusCampaign.photos).filter(StatusCampaign.state.notin_(("cancelled", "done"))).all():
        known.update(str(ph["key"]) for ph in (photos or []) if isinstance(ph, dict) and ph.get("key"))   # the owner's own pictures of a campaign whose posts are not written yet
    return known


async def sweep_once(db: Session) -> dict[str, int]:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=MIN_AGE)
    stale = db.query(Asset).filter(Asset.kind != "link", Asset.storage_key == "", Asset.created_at < cutoff).delete(synchronize_session=False)
    stale_v = db.query(AssetVariant).filter(AssetVariant.storage_key == "", AssetVariant.created_at < cutoff).delete(synchronize_session=False)
    db.commit()
    orphans = 0
    if settings.storage_backend == "local" or db.query(Asset.id).filter(Asset.storage_backend == "local").first():
        orphans = await storage.get_storage("local").sweep_orphans(known_keys(db), MIN_AGE)
    return {"reservations": int(stale), "variantReservations": int(stale_v), "orphanFiles": orphans}


async def assets_loop() -> None:
    await asyncio.sleep(120)  # let the stack settle after a restart
    while True:
        try:
            async with leader("assets-sweep", 300) as is_leader:  # one replica at a time
                if is_leader:
                    with SessionLocal() as db:
                        res = await sweep_once(db)
                    if any(res.values()):
                        log.info("assets sweep: %s", res)
        except Exception:  # noqa: BLE001
            log.exception("assets sweep failed")
        await asyncio.sleep(3600)
