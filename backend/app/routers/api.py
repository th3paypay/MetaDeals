from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import get_db
from ..models import LifeTurn, ListingDraft, Scan, ScanSession
from ..schemas import ScanResult, SessionCreate, SessionOut, VoiceIn, VoiceOut
from ..security import Principal, require_device
from ..services import claude, claude_cli, display, ebay, glance, ebay_assistant, life, listings, local_llm, matcher, pipeline, telegram, voice

router = APIRouter(prefix="/api/v1", tags=["api"])
MAX_IMAGE_BYTES = 15 * 1024 * 1024


@router.get("/health")
async def health(db: AsyncSession = Depends(get_db)):
    s = get_settings()
    await db.execute(select(1))
    return {
        "status": "ok",
        "database": "ok",
        "claude": _claude_health(s),
        "local_model": s.local_vlm_model if await local_llm.available() else "unavailable",
        "image_matching": "on" if await matcher.available() else "off",
        "ebay_sold": bool(s.ebay_marketplace_insights and (s.ebay_client_id or ebay.configured())),
        "ebay_active": bool(s.ebay_client_id or ebay.configured()),
        "ebay_seller": ebay.seller_configured(),
        "ebay_browse_remaining_today": await ebay.browse_remaining(),
        "catalog_index_cards": matcher.index_size(),
        "pricecharting": bool(s.pricecharting_token),
    }


def _claude_health(s) -> str:
    if s.claude_mode == "cli":
        st = claude_cli.status()
        if not st["cli_installed"]:
            return "cli not installed"
        return f"configured (subscription, {st['model']})" if st["token"] == "present" else "token missing (run scripts/claude-login.sh)"
    if s.claude_mode == "api":
        return "configured (API key)" if claude.available() else "missing ANTHROPIC_API_KEY"
    return "off"


@router.post("/sessions", response_model=SessionOut)
async def create_session(body: SessionCreate, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    sess = ScanSession(label=body.label, token_id=who.token_id)
    db.add(sess)
    await db.commit()
    return SessionOut(id=sess.id, label=sess.label, created_at=sess.created_at.isoformat())


@router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(limit: int = 20, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(ScanSession).order_by(ScanSession.created_at.desc()).limit(min(limit, 100)))).scalars()
    return [SessionOut(id=r.id, label=r.label, created_at=r.created_at.isoformat()) for r in rows]


@router.post("/scans", response_model=ScanResult)
async def create_scan(
    image: UploadFile | None = File(None),
    session_id: str | None = Form(None),
    asking_price: float | None = Form(None),
    voice_command: str | None = Form(None),
    hint: str | None = Form(None, description="Typed or spoken card, e.g. 'Charizard 4/102'"),
    condition: str | None = Form(None, description="Override: NM/LP/MP/HP/DMG"),
    variant: str | None = Form(None, description="Override: normal/holo/reverse_holo"),
    source: str = Form("simulator"),
    who: Principal = Depends(require_device),
    db: AsyncSession = Depends(get_db),
):
    raw = None
    if image is not None:
        raw = await image.read()
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Image larger than 15 MB")
        if not raw:
            raw = None
    if raw is None and not (hint and hint.strip()):
        raise HTTPException(422, "Send an image, a hint (e.g. 'Charizard 4/102'), or both")
    if session_id and not await db.get(ScanSession, session_id):
        raise HTTPException(404, "Unknown session_id")
    if condition and condition not in ("NM", "LP", "MP", "HP", "DMG"):
        raise HTTPException(422, "condition must be NM, LP, MP, HP or DMG")
    if voice_command and asking_price is None:
        parsed = voice.parse(voice_command)
        if parsed["intent"] == "set_asking_price":
            asking_price = parsed["asking_price"]
    result = await pipeline.run_scan(
        db, image=raw, asking_price=asking_price, hint=hint, condition_override=condition, variant=variant,
        voice_command=voice_command, session_id=session_id, token_id=who.token_id, source=source[:20],
    )
    saved = pipeline.image_dir() / f"{result['id']}.jpg"
    telegram.report_later("card", result, source, saved.read_bytes() if saved.exists() else None)
    return result


@router.post("/scans/multi")
async def create_multi_scan(
    image: UploadFile = File(...),
    session_id: str | None = Form(None),
    source: str = Form("simulator"),
    ebay: bool = Form(True, description="false = catalog/TCGplayer prices only, no live eBay asks (saves Browse quota)"),
    who: Principal = Depends(require_device),
    db: AsyncSession = Depends(get_db),
):
    """Binder page or a table of cards: find, identify and price every card in one photo."""
    from ..services import multi

    raw = await image.read()
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise HTTPException(422, "Send one image up to 15 MB")
    if session_id and not await db.get(ScanSession, session_id):
        raise HTTPException(404, "Unknown session_id")
    return await multi.run_multi(db, image=raw, token_id=who.token_id, session_id=session_id, source=source[:20],
                                 ebay_asks=ebay)


def _summary(s: Scan) -> dict:
    r = s.result or {}
    return {
        "id": s.id, "created_at": s.created_at.isoformat(), "session_id": s.session_id, "status": s.status,
        "source": s.source, "card": r.get("card"), "verdict": s.verdict, "asking_price": s.asking_price,
        "reference_price_usd": s.reference_price_usd, "offer": r.get("offer"), "display": r.get("display"), "kind": r.get("kind", "single"),
        "image_url": r.get("image_url"),
    }


@router.get("/scans")
async def list_scans(session_id: str | None = None, limit: int = 20, who: Principal = Depends(require_device),
                     db: AsyncSession = Depends(get_db)):
    q = select(Scan).order_by(Scan.created_at.desc()).limit(min(limit, 200))
    if session_id:
        q = q.where(Scan.session_id == session_id)
    return [_summary(s) for s in (await db.execute(q)).scalars()]


@router.get("/scans/{scan_id}", response_model=ScanResult)
async def get_scan(scan_id: str, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    s = await db.get(Scan, scan_id)
    if not s or not s.result:
        raise HTTPException(404, "Scan not found")
    if s.result.get("kind") in ("multi", "item", "aisle"):
        return JSONResponse(s.result)
    return s.result


@router.get("/scans/{scan_id}/image")
async def scan_image(scan_id: str, part: int | None = None, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    s = await db.get(Scan, scan_id)
    if not s or not s.image_path or not Path(s.image_path).is_file():
        raise HTTPException(404, "No image")
    if part is not None:
        f = Path(s.image_path).with_name(f"{s.id}_{int(part)}.jpg")
        if not f.is_file():
            raise HTTPException(404, "No such crop")
        return FileResponse(f, media_type="image/jpeg")
    return FileResponse(s.image_path, media_type="image/jpeg")


@router.post("/voice", response_model=VoiceOut)
async def voice_command(body: VoiceIn, who: Principal = Depends(require_device), db: AsyncSession = Depends(get_db)):
    parsed = voice.parse(body.text)
    intent = parsed["intent"]

    async def target_scan() -> Scan | None:
        if body.scan_id:
            return await db.get(Scan, body.scan_id)
        q = select(Scan).order_by(Scan.created_at.desc()).limit(1)
        if body.session_id:
            q = q.where(Scan.session_id == body.session_id)
        return (await db.execute(q)).scalar_one_or_none()

    if intent == "captions_start":
        return VoiceOut(intent=intent, reply="Captions on.", life={"translate_to": parsed["value"]},
                        display=life.card("ask", "Captions on", ["Listening…", "double pinch to stop"], None, accent="teal"))
    if intent == "captions_stop":
        return VoiceOut(intent=intent, display=life.card("ask", "Captions off", [], None, accent="teal"))
    if intent == "set_mode":
        target = parsed["value"] if parsed["value"] != "toggle" else ("life" if body.mode == "deals" else "deals")
        return VoiceOut(intent="set_mode", mode=target, display=life.mode_card(target),
                        reply="Everyday mode." if target == "life" else "Deals mode.")
    if intent in LISTING_INTENTS or intent in STORE_INTENTS:
        return await _ebay_voice(intent, parsed, body, who, db, target_scan)
    if body.mode == "life" and intent not in LIFE_KEEPS:
        return await _life_voice(body, who, db, intent)
    if intent == "set_asking_price":
        scan = await target_scan()
        if not scan or not scan.result:
            return VoiceOut(intent=intent, asking_price=parsed["asking_price"],
                            display=display.message(f"Asking ${parsed['asking_price']:,.2f}", ["Scan a card to compare"], "blue"))
        result = await pipeline.reprice(db, scan, parsed["asking_price"])
        return VoiceOut(intent=intent, asking_price=parsed["asking_price"], display=result["display"], scan=result)
    if intent in ("repeat", "next_page"):
        scan = await target_scan()
        if not scan or not scan.result:
            return VoiceOut(intent=intent, display=display.message("Nothing to show", ["Say \"scan\" first"]))
        return VoiceOut(intent=intent, display=scan.result["display"], scan=scan.result)
    if intent == "history":
        q = select(Scan).order_by(Scan.created_at.desc()).limit(5)
        if body.session_id:
            q = q.where(Scan.session_id == body.session_id)
        rows = list((await db.execute(q)).scalars())
        lines = [f"{(s.card_name or '?')[:16]} {s.verdict or ''} ${s.reference_price_usd or 0:,.0f}" for s in rows]
        return VoiceOut(intent=intent, display=display.message("Recent scans", lines or ["No scans yet"]),
                        history=[_summary(s) for s in rows])
    if intent == "scan":
        return VoiceOut(intent=intent, display=display.message("Scanning…", ["Hold the card steady", "fill the frame"], "blue"))
    if intent in ("scan_item", "scan_aisle"):
        lines = ["Get the whole item in view", "label/brand facing you"] if intent == "scan_item" else ["Step back", "fit the shelf in view"]
        return VoiceOut(intent=intent, display=display.message("Scanning…", lines, "blue"))
    if intent == "scan_multi":
        return VoiceOut(intent=intent, display=display.message("Scanning page…", ["Get every card in view", "hold still"], "blue"))
    if intent == "help":
        return VoiceOut(intent=intent, display=display.message("Voice commands", voice.HELP_LINES))
    if EBAY_WORDS.search(body.text.lower()) and ebay.seller_configured():
        out = await ebay_assistant.ask(body.text[:1000])
        return VoiceOut(intent="ebay_assistant", reply=out["reply"], display=display.message("eBay", [display._clip(out["reply"], 110)]))
    return await _life_voice(body, who, db, "unknown")


LIFE_KEEPS = {"scan_item", "scan_aisle", "scan_multi"}


async def _life_voice(body: VoiceIn, who: Principal, db: AsyncSession, intent: str) -> VoiceOut:
    """Everyday mode by voice (and anything deals mode doesn't understand): ask Scout."""
    from . import life as life_router
    if intent == "help":
        return VoiceOut(intent="help", display=display.message("Ask Scout", life.HELP_LINES, "violet"))
    if intent in ("next_page", "repeat"):
        last = (await db.execute(select(LifeTurn).where(LifeTurn.token_id == who.token_id)
                                 .order_by(LifeTurn.created_at.desc()).limit(1))).scalar_one_or_none()
        if last and last.result:
            return VoiceOut(intent=intent, display=last.result["display"], display_pages=last.result["display_pages"],
                            glance_pages=last.result.get("glance_pages"), life=last.result)
    out = await life_router.handle(db, who, body.text[:1000], None, body.session_id)
    if out.get("kind") in ("item", "single", "multi"):  # "price it" went to the deal scanner
        return VoiceOut(intent="price_it", display=out["display"], display_pages=out.get("display_pages"),
                        glance_pages=out.get("glance_pages"), reply=out.get("spoken"), life=out)
    return VoiceOut(intent="life_" + out.get("skill", "ask"), display=out["display"], display_pages=out.get("display_pages"),
                    glance_pages=out.get("glance_pages"),
                    reply=out.get("spoken"), life=out)


LISTING_INTENTS = {"list_item", "approve_listing", "cancel_listing", "set_list_price", "set_floor", "set_condition", "set_shipping",
                   "set_weight"}
STORE_INTENTS = {"ebay_listings", "ebay_offers", "ebay_sales"}
EBAY_WORDS = __import__("re").compile(r"\b(ebay|listing|listings|offer|offers|sold|sell|store|watchers|fees?)\b")


async def _ebay_voice(intent, parsed, body: VoiceIn, who: Principal, db: AsyncSession, target_scan) -> VoiceOut:
    if not ebay.seller_configured():
        return VoiceOut(intent=intent, display=display.error("eBay not set up", ["Secrets file missing on Spark"]))

    async def current_draft() -> ListingDraft | None:
        if body.draft_id:
            return await db.get(ListingDraft, body.draft_id)
        q = select(ListingDraft).where(ListingDraft.status == "draft").order_by(ListingDraft.updated_at.desc()).limit(1)
        if who.token_id:
            q = q.where(ListingDraft.token_id == who.token_id)
        elif body.session_id:
            q = q.where(ListingDraft.session_id == body.session_id)
        return (await db.execute(q)).scalar_one_or_none()

    try:
        if intent == "list_item":
            scan = await target_scan()
            if not scan or not scan.result:
                return VoiceOut(intent=intent, display=display.message("Nothing to list", ["Say \"scan\" first"], "amber"))
            d = await listings.create_draft(db, scan, token_id=who.token_id, price=parsed["asking_price"])
            return VoiceOut(intent=intent, display=d.preview["display"], glance_pages=[glance.listing(d.preview)],
                            draft=listings.draft_out(d))
        if intent in STORE_INTENTS:
            if intent == "ebay_offers":
                offers = await ebay.best_offers()
                lines = [f"${o['price']:,.2f} on {(o.get('title') or o.get('item_id') or '?')[:22]}" for o in offers[:5]]
                return VoiceOut(intent=intent, display=display.message(f"{len(offers)} open offers", lines or ["None right now"]))
            sel = await ebay.my_selling(active_limit=5, sold_days=7 if intent == "ebay_sales" else 30)
            if intent == "ebay_sales":
                total = sum(x["price"] for x in sel["sold"])
                lines = [f"${x['price']:,.0f} {x['title'][:24]}" for x in sel["sold"][:5]]
                return VoiceOut(intent=intent, display=display.message(f"{sel['sold_total']} sold (7 days)", [f"Shown total ${total:,.2f}"] + lines))
            lines = [f"${x['price']:,.0f} {x['title'][:24]}" for x in sel["active"][:5]]
            return VoiceOut(intent=intent, display=display.message(f"{sel['active_total']} active listings", lines))

        d = await current_draft()
        if d is None or d.status != "draft":
            return VoiceOut(intent=intent, display=display.message("No open draft", ["Scan, then say \"list it\""], "amber"))
        if intent == "cancel_listing":
            await listings.cancel(db, d)
            return VoiceOut(intent=intent, display=display.message("Listing cancelled", ["Nothing sent to eBay"]), draft=listings.draft_out(d))
        if intent == "approve_listing":
            if body.preview_hash and body.preview_hash != d.preview_hash:
                return VoiceOut(intent=intent, display=display.error("Preview changed", ["Check the new preview", "then approve again"]))
            result = await listings.publish(db, d, "APPROVE", d.preview_hash)
            return VoiceOut(intent=intent, display=result["display"], listing=result, draft=listings.draft_out(d))
        changes = {"set_list_price": {"price": parsed["asking_price"]}, "set_floor": {"floor": parsed["asking_price"]},
                   "set_condition": {"condition": parsed["value"]}, "set_shipping": {"shipping": parsed["value"]},
                   "set_weight": {"weight_lb": parsed["value"]}}[intent]
        d = await listings.update_draft(db, d, **changes)
        return VoiceOut(intent=intent, display=d.preview["display"], glance_pages=[glance.listing(d.preview)],
                        draft=listings.draft_out(d))
    except listings.DraftError as e:
        return VoiceOut(intent=intent, display=display.error("Can't list yet", [display._clip(str(e), 40), display._clip(str(e)[40:], 40)]))
    except ebay.EbayError as e:
        return VoiceOut(intent=intent, display=display.error("eBay error", [display._clip(str(e), 40)]))
