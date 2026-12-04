"""eBay listing drafts and the APPROVE gate.

Rules enforced here (not just in prompts):
- Drafts are local. Nothing is sent to eBay until publish() gets the exact word APPROVE for the exact preview
  the user saw (preview_hash), within the draft's time-to-live, with writes enabled.
- publish() runs UploadSiteHostedPictures -> VerifyAddFixedPriceItem -> AddFixedPriceItem -> GetItem, stopping at
  the first failure, and logs every call to ebay_actions.
- A draft can only move draft -> publishing once (atomic UPDATE), so a repeated "approve" cannot double-list.
- Condition must come from the user or a confident Claude read; NM/LP/MP only (no invented grades).
"""

import asyncio
import hashlib
import io
import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import Image

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..models import EbayAction, ListingDraft, Scan
from . import catalog, display, ebay, matcher, offer

CATEGORY_CCG = "183454"
CONDITION_ID_UNGRADED = "4000"
CARD_CONDITION_DESCRIPTOR = "40001"
CONDITION_VALUES = {"NM": "400010", "LP": "400015", "MP": "400016"}  # from the store's listing defaults
CONDITION_TEXT = {"NM": "Near Mint", "LP": "Lightly Played", "MP": "Moderately Played"}
MIN_CONDITION_CONFIDENCE = 0.6
MIN_ID_CONFIDENCE = 0.7
_campaign_cache: tuple[dict, float] | None = None


class DraftError(Exception):
    pass


# ---------------------------------------------------------------- pricing helpers

def fee_estimate(price: float, free_shipping: bool) -> dict:
    s = get_settings()
    fee = s.ebay_fee_rate * (price * s.ebay_fee_tax_factor) + s.ebay_fee_fixed
    postage = s.ebay_free_shipping_cost if free_shipping else 0.0
    return {"fee": round(fee, 2), "postage": postage, "net": round(price - fee - postage, 2)}


def suggest_price(reference_usd: float, condition: str) -> float:
    expected = reference_usd * offer.CONDITION_MULTIPLIER.get(condition, 1.0)
    return max(0.99, round(expected) - 0.01)


def suggest_floor(price: float) -> float:
    f = price * get_settings().ebay_floor_ratio
    return float(math.floor(f)) if f >= 20 else round(f, 2)


# ---------------------------------------------------------------- title / specifics

def build_title(card: dict, year: str | None, condition: str, read: dict | None) -> str:
    variant = (card.get("variant") or "").lower()
    edition = "1st Edition" if "1st" in variant else ""
    finish = "Reverse Holo" if "reverse" in variant else "Holo" if "holo" in variant else ""
    language = (read or {}).get("language") or "English"
    lang = "" if language.lower().startswith("en") else language.title()
    number = f"{card['number']}/{card['set_total']}" if card.get("set_total") else str(card.get("number") or "")
    vintage = "WOTC Vintage" if year and year.isdigit() and int(year) <= 2003 else ""
    core = [year or "", "Pokemon", lang, card.get("set_name") or "", card["name"], number, edition, finish, condition]
    extras = [vintage]
    title = " ".join(p for p in core + extras if p)
    while len(title) > 80 and extras:
        extras.pop()
        title = " ".join(p for p in core + extras if p)
    if len(title) > 80:
        core.remove("Pokemon")
        title = " ".join(p for p in core if p)
    return title[:80].strip()


def item_specifics(card: dict, year: str | None, read: dict | None) -> list[tuple[str, str]]:
    variant = (card.get("variant") or "").lower()
    features = [f for f, cond in (("1st Edition", "1st" in variant), ("Reverse Holo", "reverse" in variant),
                                  ("Holo", "holo" in variant and "reverse" not in variant)) if cond]
    specs = [("Game", "Pokémon TCG"), ("Card Name", card["name"]), ("Set", card.get("set_name") or "")]
    if card.get("number"):
        specs.append(("Card Number", f"{card['number']}/{card['set_total']}" if card.get("set_total") else card["number"]))
    if card.get("rarity"):
        specs.append(("Rarity", card["rarity"]))
    specs.append(("Language", ((read or {}).get("language") or "English").title()))
    if year:
        specs.append(("Year Manufactured", year))
        specs.append(("Manufacturer", "Wizards of the Coast" if year.isdigit() and int(year) <= 2003 else "The Pokémon Company"))
    for f in features:
        specs.append(("Features", f))
    return [(k, v) for k, v in specs if v]


def description_html(card: dict, title: str, condition: str) -> str:
    rows = [("Card", card["name"]), ("Set", card.get("set_name") or ""),
            ("Number", f"{card.get('number')}/{card.get('set_total')}" if card.get("set_total") else card.get("number") or ""),
            ("Condition", f"{CONDITION_TEXT[condition]} ({condition}), ungraded raw card")]
    body = "".join(f"<li><b>{escape(k)}:</b> {escape(str(v))}</li>" for k, v in rows if v)
    return (f"<h2>{escape(title)}</h2><ul>{body}</ul>"
            "<p>Please see the photos for the exact card you will receive and its condition.</p>")


MIN_PHOTO_PX = 500  # eBay rejects pictures whose longest side is under 500 px


def check_photo_size(photo: bytes) -> None:
    try:
        size = max(Image.open(io.BytesIO(photo)).size)
    except Exception:
        raise DraftError("Photo unreadable: take another photo")
    if size < MIN_PHOTO_PX:
        raise DraftError(f"Photo too small for eBay ({size} px, {MIN_PHOTO_PX} px minimum): take a closer photo")


def item_xml(f: dict, picture_urls: list[str]) -> str:
    s = get_settings()
    shipping_policy = s.ebay_shipping_free_policy_id if f["shipping"] == "free" else s.ebay_shipping_calc_policy_id
    specs = "".join(f"<NameValueList><Name>{escape(k)}</Name><Value>{escape(v)}</Value></NameValueList>" for k, v in f["specifics"])
    pics = "".join(f"<PictureURL>{escape(u)}</PictureURL>" for u in picture_urls)
    # City/state only (as on the store's existing listings); never a street address.
    location = f"<Location>{escape(s.ebay_item_location)}</Location>" if s.ebay_item_location else ""
    if f.get("shipping") == "calculated" and f.get("kind") == "item" and s.ebay_postal_code:
        location += f"<PostalCode>{escape(s.ebay_postal_code)}</PostalCode>"  # ship-from for calculated rates only
    if f.get("kind") == "item":
        category = f["category_id"]
        condition = f"<ConditionID>{escape(str(f['condition_id']))}</ConditionID>" if f.get("condition_id") else ""
        pk = f.get("package") or {}
        package = ""
        if f["shipping"] != "free" and pk:  # calculated shipping needs weight and box size
            lb = int(pk["weight_lb"])
            oz = int(round((pk["weight_lb"] - lb) * 16))
            package = ("<ShippingPackageDetails><MeasurementUnit>English</MeasurementUnit>"
                       f"<PackageDepth>{pk['h']}</PackageDepth><PackageLength>{pk['l']}</PackageLength><PackageWidth>{pk['w']}</PackageWidth>"
                       f"<ShippingPackage>PackageThickEnvelope</ShippingPackage>"
                       f"<WeightMajor unit=\"lbs\">{lb}</WeightMajor><WeightMinor unit=\"oz\">{oz}</WeightMinor></ShippingPackageDetails>")
    else:
        category = CATEGORY_CCG
        condition = (f"<ConditionID>{CONDITION_ID_UNGRADED}</ConditionID>"
                     f"<ConditionDescriptors><ConditionDescriptor><Name>{CARD_CONDITION_DESCRIPTOR}</Name>"
                     f"<Value>{CONDITION_VALUES[f['condition']]}</Value></ConditionDescriptor></ConditionDescriptors>")
        package = ""
    return (
        "<Item>"
        f"<Title>{escape(f['title'])}</Title>"
        f"<Description><![CDATA[{f['description']}]]></Description>"
        f"<PrimaryCategory><CategoryID>{escape(str(category))}</CategoryID></PrimaryCategory>"
        f"<StartPrice currencyID=\"USD\">{f['price']:.2f}</StartPrice>"
        f"{condition}{package}"
        "<Country>US</Country><Currency>USD</Currency>"
        "<ListingDuration>GTC</ListingDuration><ListingType>FixedPriceItem</ListingType><Quantity>1</Quantity>"
        f"{location}"
        f"<PictureDetails>{pics}</PictureDetails>"
        "<BestOfferDetails><BestOfferEnabled>true</BestOfferEnabled></BestOfferDetails>"
        # Best Offer auto-decline floor ("MinimumBestOfferPrice" in the Trading API schema)
        f"<ListingDetails><MinimumBestOfferPrice currencyID=\"USD\">{f['floor']:.2f}</MinimumBestOfferPrice></ListingDetails>"
        f"<ItemSpecifics>{specs}</ItemSpecifics>"
        "<SellerProfiles>"
        f"<SellerShippingProfile><ShippingProfileID>{shipping_policy}</ShippingProfileID></SellerShippingProfile>"
        f"<SellerReturnProfile><ReturnProfileID>{s.ebay_return_policy_id}</ReturnProfileID></SellerReturnProfile>"
        f"<SellerPaymentProfile><PaymentProfileID>{s.ebay_payment_policy_id}</PaymentProfileID></SellerPaymentProfile>"
        "</SellerProfiles>"
        f"<SKU>{escape(f['sku'])}</SKU>"
        "</Item>"
    )


# ---------------------------------------------------------------- drafts

async def _campaign() -> dict:
    global _campaign_cache
    now = datetime.now(timezone.utc).timestamp()
    if _campaign_cache and now - _campaign_cache[1] < 600:
        return _campaign_cache[0]
    try:
        c = await ebay.campaign_status()
    except ebay.EbayError as e:
        c = {"status": f"unknown ({e})"}
    _campaign_cache = (c, now)
    return c


def _hash(f: dict) -> str:
    keys = ("title", "price", "floor", "condition", "shipping", "promote", "scan_id", "category_id", "condition_id", "package",
            "specifics")
    return hashlib.sha256(json.dumps({k: f.get(k) for k in keys}, sort_keys=True).encode()).hexdigest()


async def _render(draft_fields: dict, notes: list[str]) -> dict:
    s = get_settings()
    f = draft_fields
    est = fee_estimate(f["price"], f["shipping"] == "free")
    if f.get("kind") == "item" and f["shipping"] == "free" and f.get("package"):
        from . import items
        post = items.ship_estimate(f["package"]["weight_lb"])
        est = {**est, "postage": post, "net": round(est["net"] + s.ebay_free_shipping_cost - post, 2)}
    is_item = f.get("kind") == "item"
    ship_txt = "free ship" if f["shipping"] == "free" else (
        f"calc ship {f['package']['weight_lb']:g} lb" if is_item and f.get("package") else "calc ship")
    lines = [f"${f['price']:,.2f} · floor ${f['floor']:,.2f}",
             f"{f.get('condition_name') if is_item else f['condition']} · {ship_txt}"
             + (f" · promo {s.ebay_promote_rate:.0f}%" if f["promote"] else ""),
             f"Net ≈ ${est['net']:,.2f} (fee ${est['fee']:,.2f}"
             + (f", post ${est['postage']:.2f})" if est["postage"] else ")")]
    if f["price"] > 100:
        lines.append("Add extra insurance on the label")
    lines += notes[:2]
    asks = f.get("ebay_asks_line")
    if asks:
        lines.insert(3, asks)
    page = {"layout": "message", "headline": "List on eBay?", "subhead": f["title"], "lines": [display._clip(l, 40) for l in lines][:6],
            "verdict": "PREVIEW", "accent": "amber", "footer": "Say APPROVE to list · CANCEL to drop"}
    return {"display": page, "fees": est, "notes": notes, "title": f["title"], "price": f["price"], "floor": f["floor"],
            "condition": f["condition"], "condition_text": f.get("condition_name") if is_item else CONDITION_TEXT[f["condition"]],
            "shipping": f["shipping"], "promote": f["promote"], "specifics": f["specifics"], "kind": f.get("kind", "card"),
            "category": f.get("category_name"), "package": f.get("package")}


async def create_draft(db: AsyncSession, scan: Scan, *, token_id: str | None = None, price: float | None = None,
                       floor: float | None = None, condition: str | None = None, shipping: str | None = None,
                       promote: bool | None = None) -> ListingDraft:
    if not ebay.seller_configured():
        raise DraftError("eBay seller account not configured on the Spark")
    r = scan.result or {}
    if r.get("kind") == "item":
        return await create_item_draft(db, scan, token_id=token_id, price=price, floor=floor, shipping=shipping, promote=promote)
    if r.get("kind") in ("aisle", "multi"):
        raise DraftError("Scan that one item up close first (say 'scan item'), then 'list it'")
    card = r.get("card")
    if not card:
        raise DraftError("Scan has no identified card")
    ident = r.get("identification") or {}
    if ident.get("confidence", 0) < MIN_ID_CONFIDENCE:
        raise DraftError(f"Card identity only {ident.get('confidence', 0):.0%} sure; confirm set and number first")
    if not scan.image_path or not Path(scan.image_path).is_file():
        raise DraftError("No photo of the actual card; listing needs a real photo")

    cond_read = r.get("condition") or {}
    if condition is None:
        g = cond_read.get("grade_estimate")
        if g in CONDITION_VALUES and cond_read.get("confidence", 0) >= MIN_CONDITION_CONFIDENCE:
            condition = g
    if condition not in CONDITION_VALUES:
        raise DraftError("Condition needed: say 'condition NM', 'LP' or 'MP'"
                         + (f" (Claude read {cond_read.get('grade_estimate')} at {cond_read.get('confidence', 0):.0%})"
                            if cond_read.get("grade_estimate") not in (None, "unknown") else ""))

    ref = (r.get("market") or {}).get("reference_price_usd")
    if (r.get("market") or {}).get("offline") and price is None:
        raise DraftError("Card catalog is offline, so prices are unverified; rescan later or say 'list it for <price>'")
    check_photo_size(Path(scan.image_path).read_bytes())
    notes: list[str] = []
    if price is None:
        if not ref:
            raise DraftError("No market price to base a list price on; say 'list for <price>'")
        price = suggest_price(ref, condition)
        notes.append(f"Price from ${ref:,.2f} × {condition}")
        asks = (r.get("market") or {}).get("ebay_asks") or {}
        if asks.get("available") and not asks.get("suspect") and asks["n"] >= 3 and price > asks["p25"]:
            # stay competitive with the cheaper quarter of live ungraded asks (incl. shipping)
            price = max(0.99, round(asks["p25"]) - 0.01)
            notes.append(f"Under eBay low asks (25% ${asks['p25']:,.0f}, n={asks['n']})")
    floor = suggest_floor(price) if floor is None else floor
    if floor >= price:
        raise DraftError("Best Offer floor must be below the list price")
    s = get_settings()
    shipping = shipping or ("free" if price >= s.ebay_free_shipping_min_price else "calculated")
    if promote is None:
        promote = price >= s.ebay_promote_min_price
    if promote:
        camp = await _campaign()
        if camp.get("status") != "RUNNING":
            promote = False
            notes.append(f"No promo: campaign {camp.get('status', 'missing')}")

    if "model read" in (card.get("variant") or ""):
        notes.insert(0, "Finish from photo only: check holo/reverse")
    year = None
    if card.get("set_id"):
        try:
            year = ((await catalog.get_set(card["set_id"])) or {}).get("releaseDate", "")[:4] or None
        except catalog.CatalogError:
            year = None
    read = ident.get("read")
    title = build_title(card, year, condition, read)
    fields = {"scan_id": scan.id, "title": title, "price": round(float(price), 2), "floor": round(float(floor), 2),
              "condition": condition, "shipping": shipping, "promote": bool(promote),
              "specifics": item_specifics(card, year, read), "description": description_html(card, title, condition),
              "catalog_image": card.get("image_url"), "year": year, "notes": notes,
              "ebay_asks_line": (lambda a: f"eBay asks: low ${a['floor']:,.0f} · med ${a['median']:,.0f} (n={a['n']})" if a.get("available") else None)(
                  (r.get("market") or {}).get("ebay_asks") or {})}
    draft_id = uuid.uuid4().hex
    fields["sku"] = f"cardscout-{draft_id[:12]}"
    draft = ListingDraft(id=draft_id, scan_id=scan.id, session_id=scan.session_id, token_id=token_id, status="draft",
                         fields=fields, preview_hash=_hash(fields), preview=await _render(fields, notes))
    db.add(draft)
    await db.commit()
    return draft


async def update_draft(db: AsyncSession, draft: ListingDraft, **changes) -> ListingDraft:
    if draft.status != "draft":
        raise DraftError(f"Draft is {draft.status}; start a new one")
    f = dict(draft.fields)
    is_item = f.get("kind") == "item"
    for k in ("price", "floor", "shipping", "promote", "title") + (() if is_item else ("condition",)):
        if changes.get(k) is not None:
            f[k] = changes[k]
    if is_item and changes.get("weight_lb"):
        f["package"] = package_for(float(changes["weight_lb"]))
    if not is_item and f["condition"] not in CONDITION_VALUES:
        raise DraftError("Condition must be NM, LP or MP")
    if changes.get("price") is not None and changes.get("floor") is None:
        f["floor"] = suggest_floor(f["price"])
    if f["floor"] >= f["price"]:
        raise DraftError("Best Offer floor must be below the list price")
    if len(f["title"]) > 80:
        raise DraftError("Title over 80 characters")
    old = draft.fields["condition"]
    if not is_item and changes.get("condition") and changes["condition"] != old:
        words = f["title"].split(" ")
        if old in words:
            i = len(words) - 1 - words[::-1].index(old)
            words[i] = f["condition"]
            f["title"] = " ".join(words)
        f["description"] = f["description"].replace(CONDITION_TEXT[draft.fields["condition"]], CONDITION_TEXT[f["condition"]])
    if f.get("promote"):
        camp = await _campaign()
        if camp.get("status") != "RUNNING":
            f["promote"] = False
    draft.fields = f
    draft.preview = await _render(f, f.get("notes", []))
    draft.preview_hash = _hash(f)
    draft.updated_at = datetime.now(timezone.utc)
    draft.verify = None
    await db.commit()
    return draft


def _expired(draft: ListingDraft) -> bool:
    ttl = timedelta(minutes=get_settings().ebay_draft_ttl_minutes)
    return datetime.now(timezone.utc) - draft.updated_at > ttl


async def _audit(db: AsyncSession, draft_id: str | None, call: str, ok: bool, detail: dict) -> None:
    db.add(EbayAction(draft_id=draft_id, call=call, ok=ok, detail=detail))
    await db.commit()


async def dry_run(db: AsyncSession, draft: ListingDraft) -> dict:
    """VerifyAddFixedPriceItem with the catalog image as a stand-in photo. Lists nothing, uploads nothing."""
    f = draft.fields
    if not f.get("catalog_image"):
        raise DraftError("No catalog image available for a dry run")
    try:
        res = await ebay.verify_add_item(item_xml(f, [f["catalog_image"]]))
        await _audit(db, draft.id, "VerifyAddFixedPriceItem(dry-run)", True, {"warnings": res["warnings"], "fees": res["fees"]})
    except ebay.EbayError as e:
        res = {"ack": "Failure", "errors": e.errors, "message": str(e)}
        await _audit(db, draft.id, "VerifyAddFixedPriceItem(dry-run)", False, {"errors": e.errors})
    draft.verify = res
    await db.commit()
    return res


async def publish(db: AsyncSession, draft: ListingDraft, confirmation: str, preview_hash: str | None) -> dict:
    """The only path that writes to eBay."""
    s = get_settings()
    if (confirmation or "").strip().upper() != "APPROVE":
        raise DraftError("Listing needs the word APPROVE")
    if not s.ebay_writes_enabled:
        raise DraftError("eBay writes are switched off (EBAY_WRITES_ENABLED=false)")
    if draft.status != "draft":
        raise DraftError(f"Draft is already {draft.status}")
    if _expired(draft):
        raise DraftError("Preview expired; say 'list it' again to refresh")
    if preview_hash != draft.preview_hash:
        raise DraftError("Draft changed since the preview you approved; review the new preview")

    claimed = await db.execute(update(ListingDraft).where(ListingDraft.id == draft.id, ListingDraft.status == "draft")
                               .values(status="publishing", approved_at=datetime.now(timezone.utc)))
    await db.commit()
    if claimed.rowcount != 1:
        raise DraftError("Draft is already being published")
    await db.refresh(draft)

    f = draft.fields
    scan = await db.get(Scan, f["scan_id"])
    steps: list[dict] = []

    async def fail(call: str, e: Exception) -> dict:
        errs = getattr(e, "errors", [])
        await _audit(db, draft.id, call, False, {"errors": errs, "message": str(e)[:300]})
        draft.status = "failed"
        draft.errors = [str(e)[:300]]
        await db.commit()
        return {"status": "failed", "failed_step": call, "error": str(e)[:300], "steps": steps,
                "display": display.error("Not listed", [display._clip(str(e), 40), f"Step: {call}"])}

    try:
        sources = [p for p in (f.get("white_photo"), scan.image_path) if p and Path(p).is_file()]
        pics = [await ebay.upload_picture(Path(p).read_bytes(), f["title"]) for p in sources]
        steps.append({"call": "UploadSiteHostedPictures", "ok": True, "count": len(pics)})
        await _audit(db, draft.id, "UploadSiteHostedPictures", True, {"count": len(pics)})
    except (ebay.EbayError, OSError) as e:
        return await fail("UploadSiteHostedPictures", e)

    xml = item_xml(f, pics)
    try:
        v = await ebay.verify_add_item(xml)
        steps.append({"call": "VerifyAddFixedPriceItem", "ok": True, "fees": v["fees"]})
        await _audit(db, draft.id, "VerifyAddFixedPriceItem", True, {"warnings": v["warnings"], "fees": v["fees"]})
    except ebay.EbayError as e:
        return await fail("VerifyAddFixedPriceItem", e)

    try:
        added = await ebay.add_item(xml)
        draft.item_id = added["item_id"]
        await db.commit()
        steps.append({"call": "AddFixedPriceItem", "ok": True, "item_id": added["item_id"]})
        await _audit(db, draft.id, "AddFixedPriceItem", True, {"item_id": added["item_id"], "warnings": added["warnings"]})
    except ebay.EbayError as e:
        return await fail("AddFixedPriceItem", e)

    confirmed: dict = {}
    try:
        confirmed = await ebay.get_item(added["item_id"])
        steps.append({"call": "GetItem", "ok": True, "status": confirmed.get("status")})
        await _audit(db, draft.id, "GetItem", True, {"status": confirmed.get("status")})
    except ebay.EbayError as e:
        steps.append({"call": "GetItem", "ok": False, "error": str(e)[:200]})

    warnings: list[str] = []
    if f.get("promote"):
        try:
            await ebay.promote_listing(added["item_id"], s.ebay_promote_rate)
            steps.append({"call": "Marketing.createAd", "ok": True})
            await _audit(db, draft.id, "Marketing.createAd", True, {"item_id": added["item_id"]})
        except ebay.EbayError as e:
            warnings.append(f"Listed, but promotion failed: {str(e)[:120]}")
            await _audit(db, draft.id, "Marketing.createAd", False, {"message": str(e)[:300]})

    draft.status = "listed"
    draft.errors = warnings
    await db.commit()
    url = f"https://www.ebay.com/itm/{added['item_id']}"
    lines = [f"Item {added['item_id']}", f"${f['price']:,.2f} · {confirmed.get('status') or 'status unconfirmed'}"] + \
            [display._clip(w, 40) for w in warnings[:2]]
    if f["price"] > 100:
        lines.append("Remember extra insurance")
    return {"status": "listed", "item_id": added["item_id"], "url": url, "confirmed": confirmed, "steps": steps,
            "warnings": warnings, "display": {**display.message("Listed on eBay", lines, "green"), "footer": url}}


async def cancel(db: AsyncSession, draft: ListingDraft) -> None:
    if draft.status == "draft":
        draft.status = "cancelled"
        await db.commit()


def draft_out(d: ListingDraft) -> dict:
    return {"id": d.id, "scan_id": d.scan_id, "session_id": d.session_id, "status": d.status,
            "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat(),
            "preview": d.preview, "preview_hash": d.preview_hash, "verify": d.verify, "item_id": d.item_id,
            "url": f"https://www.ebay.com/itm/{d.item_id}" if d.item_id else None, "errors": d.errors,
            "expires_in_s": max(0, int(get_settings().ebay_draft_ttl_minutes * 60 - (datetime.now(timezone.utc) - d.updated_at).total_seconds()))}


# ---------------------------------------------------------------- any item (thrift finds)

ITEM_CONDITION_MAP = {"new_sealed": ["1000", "1500"], "new_open": ["1500", "1000", "3000"], "used_good": ["3000", "2750"],
                      "used_fair": ["3000"], "for_parts": ["7000", "3000"], "unknown": ["3000"]}


def package_for(weight_lb: float) -> dict:
    """Box size by weight class (estimates; say 'weight N pounds' to correct before APPROVE)."""
    w = max(0.25, round(weight_lb * 4) / 4)
    l, wd, h = (10, 8, 2) if w <= 1 else (12, 10, 6) if w <= 3 else (16, 12, 10) if w <= 10 else (20, 16, 14)
    return {"weight_lb": w, "l": l, "w": wd, "h": h}


def item_title(it: dict) -> str:
    """Factual title from what was read: brand, model, item type, then attributes. Never invented."""
    parts = [it.get("brand") or "", it.get("model") or "", it.get("what") or ""]
    attrs = [a.split(":", 1)[1].strip() for a in (it.get("attributes") or []) if ":" in a]
    title = " ".join(p for p in parts if p)
    for a in attrs:
        if a.lower() not in title.lower() and len(title) + len(a) + 1 <= 80:
            title += " " + a
    return re.sub(r"\s+", " ", title).strip()[:80]


def item_description(it: dict, condition_name: str) -> str:
    rows = [("Item", it.get("what")), ("Brand", it.get("brand")), ("Model", it.get("model")),
            ("Condition", f"{condition_name}. {it.get('condition_notes') or ''}".strip())]
    rows += [(a.split(":", 1)[0], a.split(":", 1)[1].strip()) for a in (it.get("attributes") or []) if ":" in a]
    body = "".join(f"<li><b>{escape(str(k))}:</b> {escape(str(v))}</li>" for k, v in rows if v)
    caveat = ""
    if any("test" in f.lower() or "working" in f.lower() for f in it.get("flags") or []):
        caveat = "<p>Untested beyond what is shown in the photos; sold as pictured.</p>"
    return f"<h2>{escape(item_title(it))}</h2><ul>{body}</ul>{caveat}<p>Please see the photos for exact condition.</p>"


async def fill_aspects(photo: bytes, it: dict, aspects: list[dict]) -> list[tuple[str, str]]:
    """Required (and a few recommended) item specifics, filled by the local model from the photo, using eBay's own
    allowed values when the aspect is selection-only. Unknown values are left out rather than guessed."""
    from . import local_llm

    wanted = [a for a in aspects if a["required"]] + [a for a in aspects if not a["required"] and a["usage"] == "RECOMMENDED"][:8]
    if not wanted:
        return []
    props = {}
    for a in wanted:
        if a["mode"] == "SELECTION_ONLY" and a["values"]:
            props[a["name"]] = {"type": ["string", "null"], "enum": a["values"] + [None]}
        else:
            props[a["name"]] = {"type": ["string", "null"]}
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    known = {"Brand": it.get("brand"), "Model": it.get("model"), "Type": it.get("what")}
    prompt = ("Fill eBay item specifics for this item from the photo and these facts: "
              + json.dumps({"item": it.get("what"), "brand": it.get("brand"), "model": it.get("model"),
                            "readable_text": it.get("key_text"), "attributes": it.get("attributes")})
              + ". Use null for anything you cannot see or know. Never guess a brand.")
    try:
        out, _ = await local_llm.vision_json(photo, prompt, schema, max_tokens=500)
    except Exception:
        out = {}
    specs = []
    for a in wanted:
        v = out.get(a["name"]) or known.get(a["name"])
        if v and str(v).strip().lower() not in ("null", "none", "n/a", "unknown", "not specified", ""):
            specs.append((a["name"], str(v)[:65]))
    if not any(k == "Brand" for k, _ in specs):
        specs.append(("Brand", it.get("brand") or "Unbranded"))
    return specs


async def create_item_draft(db: AsyncSession, scan: Scan, *, token_id: str | None = None, price: float | None = None,
                            floor: float | None = None, shipping: str | None = None, promote: bool | None = None) -> ListingDraft:

    from . import items

    r = scan.result or {}
    it, comp = r["item"], r["comps"]
    if not scan.image_path or not Path(scan.image_path).is_file():
        raise DraftError("No photo of the item")
    photo = Path(scan.image_path).read_bytes()
    check_photo_size(photo)
    white = await matcher.cutout(photo)  # clean main photo on white; the real photo stays as the 2nd picture
    white_path = None
    if white:
        white_path = Path(scan.image_path).with_name(f"{scan.id}_white.jpg")
        white_path.write_bytes(white)
    if it.get("confidence", 0) < 0.5:
        raise DraftError("Not sure what this item is; scan it closer or type what it is")
    notes: list[str] = []
    cat = comp.get("category") or await items.category_suggestion(comp.get("query") or it.get("what", ""))
    if not cat:
        raise DraftError("Couldn't find an eBay category for this item")
    aspects, allowed = await asyncio.gather(items.category_aspects(cat["id"]), items.allowed_conditions(cat["id"]))
    specs = await fill_aspects(photo, it, aspects)
    missing = [a["name"] for a in aspects if a["required"] and not any(k == a["name"] for k, _ in specs)]
    if missing:
        notes.append("Missing: " + ", ".join(missing[:3]))
    allowed_ids = {c["id"]: c["name"] for c in allowed}
    cond_id = next((cid for cid in ITEM_CONDITION_MAP.get(it.get("condition", "unknown"), ["3000"]) if cid in allowed_ids),
                   next(iter(allowed_ids), None))
    cond_name = allowed_ids.get(cond_id, "Used") if cond_id else "Not specified"
    st = comp.get("stats") or {}
    if price is None:
        if not st.get("n"):
            raise DraftError("No comparable listings to price from; say 'list it for <price>'")
        price = max(0.99, round(st["median"] * 0.95) - 0.01)
        notes.append(f"Priced under median ask ${st['median']:,.0f} (n={st['n']})")
    floor = round(price * get_settings().ebay_floor_ratio, 2) if floor is None else floor
    if floor >= price:
        raise DraftError("Best Offer floor must be below the list price")
    pkg = package_for(float(it.get("est_weight_lb") or 2))
    if shipping == "calculated" and not get_settings().ebay_postal_code:
        raise DraftError("Buyer-paid shipping needs EBAY_POSTAL_CODE set on the Spark; use free shipping")
    # Free shipping by default: comps are priced incl. shipping, so listing at that total is like-for-like.
    shipping = shipping or "free"
    notes.append(f"Postage ~${items.ship_estimate(pkg['weight_lb']):.0f} ({pkg['weight_lb']:g} lb est, say 'weight N pounds')")
    for fl in [x for x in (it.get("flags") or []) if not x.lower().startswith(("no ", "none"))][:2]:
        notes.append("⚠ " + fl)
    title = item_title(it)
    draft_id = uuid.uuid4().hex
    fields = {"kind": "item", "scan_id": scan.id, "title": title, "price": round(float(price), 2), "floor": round(float(floor), 2),
              "condition": it.get("condition", "unknown"), "condition_id": cond_id, "condition_name": cond_name,
              "category_id": cat["id"], "category_name": cat.get("name"), "shipping": shipping, "package": pkg,
              "promote": bool(promote) and price >= get_settings().ebay_promote_min_price,
              "specifics": specs, "description": item_description(it, cond_name),
              # stand-in picture for the no-listing dry run only (an eBay-hosted comp photo); the real listing uploads yours
              "catalog_image": next((c["image"] for c in comp.get("items") or [] if c.get("image")), None),
              "notes": notes, "sku": f"cardscout-{draft_id[:12]}",
              "white_photo": str(white_path) if white_path else None}
    if white_path:
        notes.append("Photos: item on white + your photo")
    if fields["promote"]:
        camp = await _campaign()
        if camp.get("status") != "RUNNING":
            fields["promote"] = False
    draft = ListingDraft(id=draft_id, scan_id=scan.id, session_id=scan.session_id, token_id=token_id, status="draft",
                         fields=fields, preview_hash=_hash(fields), preview=await _render(fields, notes))
    db.add(draft)
    await db.commit()
    return draft
