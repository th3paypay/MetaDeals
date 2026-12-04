from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_db
from ..models import ListingDraft, Scan
from ..security import Principal, require_device
from ..services import display, ebay, ebay_assistant, listings

router = APIRouter(prefix="/api/v1", tags=["ebay"])


class DraftIn(BaseModel):
    scan_id: str
    price: float | None = None
    floor: float | None = None
    condition: str | None = None
    shipping: str | None = None  # free | calculated
    promote: bool | None = None


class DraftPatch(BaseModel):
    weight_lb: float | None = None
    price: float | None = None
    floor: float | None = None
    condition: str | None = None
    shipping: str | None = None
    promote: bool | None = None
    title: str | None = None


class ApproveIn(BaseModel):
    confirmation: str  # must be "APPROVE"
    preview_hash: str


class AskIn(BaseModel):
    text: str


def _need_ebay():
    if not ebay.seller_configured():
        raise HTTPException(503, "eBay account not configured on the Spark")


async def _draft(db: AsyncSession, draft_id: str) -> ListingDraft:
    d = await db.get(ListingDraft, draft_id)
    if not d:
        raise HTTPException(404, "Draft not found")
    return d


@router.post("/listings/draft")
async def create_draft(body: DraftIn, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    _need_ebay()
    scan = await db.get(Scan, body.scan_id)
    if not scan:
        raise HTTPException(404, "Scan not found")
    if body.shipping not in (None, "free", "calculated"):
        raise HTTPException(422, "shipping must be free or calculated")
    try:
        d = await listings.create_draft(db, scan, token_id=who.token_id, price=body.price, floor=body.floor,
                                        condition=body.condition, shipping=body.shipping, promote=body.promote)
    except listings.DraftError as e:
        raise HTTPException(409, str(e))
    return listings.draft_out(d)


@router.patch("/listings/{draft_id}")
async def patch_draft(draft_id: str, body: DraftPatch, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    d = await _draft(db, draft_id)
    try:
        d = await listings.update_draft(db, d, **body.model_dump())
    except listings.DraftError as e:
        raise HTTPException(409, str(e))
    return listings.draft_out(d)


@router.post("/listings/{draft_id}/verify")
async def verify_draft(draft_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    """Optional eBay dry run (VerifyAddFixedPriceItem). Lists nothing and uploads nothing."""
    _need_ebay()
    d = await _draft(db, draft_id)
    try:
        res = await listings.dry_run(db, d)
    except listings.DraftError as e:
        raise HTTPException(409, str(e))
    return {"draft": listings.draft_out(d), "verify": res}


@router.post("/listings/{draft_id}/approve")
async def approve_draft(draft_id: str, body: ApproveIn, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    _need_ebay()
    d = await _draft(db, draft_id)
    try:
        return await listings.publish(db, d, body.confirmation, body.preview_hash)
    except listings.DraftError as e:
        raise HTTPException(409, str(e))


@router.post("/listings/{draft_id}/cancel")
async def cancel_draft(draft_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    d = await _draft(db, draft_id)
    await listings.cancel(db, d)
    return listings.draft_out(d)


@router.get("/listings")
async def list_drafts(limit: int = 20, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ListingDraft).order_by(ListingDraft.created_at.desc()).limit(min(limit, 100)))).scalars()
    return [listings.draft_out(d) for d in rows]


@router.get("/listings/{draft_id}")
async def get_draft(draft_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    return listings.draft_out(await _draft(db, draft_id))


# ---------------------------------------------------------------- read-only store views

@router.get("/ebay/summary")
async def ebay_summary(who: Principal = Depends(require_device)):
    _need_ebay()
    try:
        acct = await ebay.account_summary()
        selling = await ebay.my_selling(active_limit=5, sold_days=30)
        camp = await ebay.campaign_status()
    except ebay.EbayError as e:
        raise HTTPException(502, str(e))
    return {"account": acct, "selling": selling, "promo_campaign": camp}


@router.get("/ebay/offers")
async def ebay_offers(who: Principal = Depends(require_device)):
    _need_ebay()
    try:
        return await ebay.best_offers()
    except ebay.EbayError as e:
        raise HTTPException(502, str(e))


@router.post("/ebay/assistant")
async def ebay_ask(body: AskIn, who: Principal = Depends(require_device)):
    _need_ebay()
    out = await ebay_assistant.ask(body.text[:1000])
    return {**out, "display": display.message("eBay", [display._clip(out["reply"], 110)])}
