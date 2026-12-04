"""Scan anything: one item up close, or a whole aisle/shelf at once."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import Scan, ScanSession
from ..security import Principal, require_device
from ..services import ebay, glance, items, local_llm, telegram
from ..services.pipeline import image_dir, prepare_image

router = APIRouter(prefix="/api/v1/items", tags=["items"])


def _long_side(raw: bytes) -> int:
    import io

    from PIL import Image
    try:
        return max(Image.open(io.BytesIO(raw)).size)
    except Exception:
        return 0
MAX_IMAGE_BYTES = 15 * 1024 * 1024


async def _common(image: UploadFile, session_id: str | None, db: AsyncSession) -> bytes:
    raw = await image.read()
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(422, "Send one image up to 15 MB")
    if session_id and not await db.get(ScanSession, session_id):
        raise HTTPException(404, "Unknown session_id")
    if not await local_llm.available():
        raise HTTPException(503, "Local vision model is not running")
    if not ebay.configured():
        raise HTTPException(503, "eBay app keys not configured (needed for comps)")
    return raw


@router.post("/scan")
async def scan_one(image: UploadFile = File(...), buy_price: float | None = Form(None), session_id: str | None = Form(None),
                   source: str = Form("simulator"), claude: bool = Form(True), who: Principal = Depends(require_device),
                   db: AsyncSession = Depends(get_db)):
    """One item up close: identify, eBay comps (text + image search), flip math. Use this photo to list it later."""
    raw = await _common(image, session_id, db)
    hires = prepare_image(raw, max_side=4032) if _long_side(raw) > 1568 else None  # the item is cut from the full photo
    return await run_item_scan(db, prepare_image(raw), session_id=session_id, token_id=who.token_id, source=source,
                               buy_price=buy_price, use_claude=claude, hires=hires)


async def run_item_scan(db: AsyncSession, photo: bytes, *, session_id: str | None, token_id: str | None, source: str,
                        buy_price: float | None = None, use_claude: bool = True, hires: bytes | None = None) -> dict:
    """Identify + comps + flip math for one prepared photo, saved as a Scan (so 'list it' works afterwards)."""
    scan = Scan(session_id=session_id, token_id=token_id, source=source[:20], status="pending", asking_price=buy_price)
    db.add(scan)
    await db.flush()
    path = image_dir() / f"{scan.id}.jpg"
    path.write_bytes(photo)
    scan.image_path = str(path)
    r = await items.scan_item(photo, buy_price=buy_price, use_claude=use_claude, hires=hires)
    pages = items.item_pages(r)
    it, deal = r["item"], r["deal"]
    result = {"id": scan.id, "kind": "item", "created_at": datetime.now(timezone.utc).isoformat(), "session_id": session_id,
              "status": "complete" if deal.get("est_resale") else "needs_review", **r,
              "display": pages[0], "display_pages": pages, "glance_pages": glance.item_scan(r), "spoken": glance.item_spoken(r),
              "image_url": f"/api/v1/scans/{scan.id}/image", "errors": []}
    scan.status = result["status"]
    scan.card_name = (" ".join(x for x in (it.get("brand"), it.get("model")) if x) or it.get("what", "item"))[:200]
    scan.verdict = deal["verdict"]
    scan.reference_price_usd = deal.get("est_resale")
    scan.duration_ms = r["timings_ms"]["total"]
    scan.result = result
    await db.commit()
    telegram.report_later("item", result, source, photo)
    return result


@router.post("/aisle")
async def scan_aisle(image: UploadFile = File(...), session_id: str | None = Form(None), source: str = Form("simulator"),
                     who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    """A shelf/aisle/table in one photo: every item identified and priced, best deals first."""
    raw = await _common(image, session_id, db)
    photo = prepare_image(raw, max_side=2048)
    hires = prepare_image(raw, max_side=4032) if _long_side(raw) > 2048 else None
    scan = Scan(session_id=session_id, token_id=who.token_id, source=source[:20], status="pending")
    db.add(scan)
    await db.flush()
    path = image_dir() / f"{scan.id}.jpg"
    path.write_bytes(photo)
    scan.image_path = str(path)
    r = await items.scan_aisle(photo, hires)
    found = r["items"]
    for i, f in enumerate(found):
        (image_dir() / f"{scan.id}_{i}.jpg").write_bytes(f.pop("_jpeg"))
        f["crop_url"] = f"/api/v1/scans/{scan.id}/image?part={i}"
    pages = items.aisle_pages(found)
    result = {"id": scan.id, "kind": "aisle", "created_at": datetime.now(timezone.utc).isoformat(), "session_id": session_id,
              "status": "complete" if found else "failed", "count": len(found), "items": found,
              "display": pages[0], "display_pages": pages, "glance_pages": glance.aisle(found), "spoken": glance.aisle_spoken(found), "timings_ms": r["timings_ms"], "image_url": f"/api/v1/scans/{scan.id}/image",
              "errors": [] if found else ["No items found"]}
    scan.status = result["status"]
    scan.card_name = f"aisle: {len(found)} items"
    scan.duration_ms = r["timings_ms"]["total"]
    scan.result = result
    await db.commit()
    telegram.report_later("aisle", result, source, photo)
    return result
