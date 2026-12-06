"""Scan anything: identify an item from a photo, pull eBay comps (text + image search), and do the flip math.

Local model first (free); Claude Sonnet via the subscription only for unclear or high-potential items.
eBay's public APIs only expose ACTIVE listings (asks), never sold prices; resale is estimated from asks with a
stated haircut, and every number says where it came from.
"""

import asyncio
import base64
import io
import json
import logging
import math
import re
import time

import httpx
from PIL import Image

from ..config import get_settings
from . import barcode, claude_cli, ebay, http, listings, local_llm

log = logging.getLogger(__name__)

BROWSE = "https://api.ebay.com/buy/browse/v1/item_summary"
TAXONOMY = "https://api.ebay.com/commerce/taxonomy/v1"
METADATA = "https://api.ebay.com/sell/metadata/v1/marketplace/EBAY_US"

ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "is_item": {"type": "boolean"},
        "what": {"type": "string"},
        "brand": {"type": ["string", "null"]},
        "model": {"type": ["string", "null"]},
        "key_text": {"type": "array", "items": {"type": "string"}},
        "attributes": {"type": "array", "items": {"type": "string"}},
        "condition": {"type": "string", "enum": ["new_sealed", "new_open", "used_good", "used_fair", "for_parts", "unknown"]},
        "condition_notes": {"type": "string"},
        "flags": {"type": "array", "items": {"type": "string"}},
        "price_tag_usd": {"type": ["number", "null"]},
        "search_query": {"type": "string"},
        "est_weight_lb": {"type": ["number", "null"]},
        "confidence": {"type": "number"},
    },
    "required": ["is_item", "what", "brand", "model", "key_text", "attributes", "condition", "condition_notes", "flags",
                 "price_tag_usd", "search_query", "est_weight_lb", "confidence"],
    "additionalProperties": False,
}

ITEM_PROMPT = """You help a reseller in a thrift store, looking through smart glasses. Identify this item for resale on eBay.
what: short noun phrase ("cast iron skillet", "film camera"). brand/model: only if printed or unmistakable (null otherwise).
key_text: words/numbers you can actually read (model numbers, labels, sizes). attributes: up to 6 "Name: value" facts eBay
buyers search by (Color, Size, Material, Era, Pattern...). condition from what is visible. flags: concerns like "possible
counterfeit", "missing parts", "needs testing", "chips/cracks", "stains". price_tag_usd: the store's price tag if visible, else
null. search_query: the best 4-9 word eBay search for this exact item (brand model type key detail), no condition words.
est_weight_lb: shipping weight estimate in pounds incl. packaging. confidence 0-1 that brand/model/type are right.
is_item: false when the photo shows a screen (phone, monitor, TV), a person, a wall or a whole room rather than one item.
Be terse; never invent a brand or model you cannot see."""

def _shrink(jpeg: bytes, max_side: int = 1024) -> bytes:
    import io

    from PIL import Image

    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    if max(im.size) <= max_side:
        return jpeg
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# Shipping cost estimates by weight (USPS Ground Advantage-like retail; assumptions, shown with every result)
SHIP_TABLE = [(1, 6.0), (2, 9.0), (5, 14.0), (10, 22.0), (20, 35.0), (70, 60.0)]
ASK_TO_SOLD = 0.85  # active asks run above what things actually sell for; conservative haircut (assumption)
EXCLUDE = re.compile(r"\b(lot of|bundle|for parts|parts only|not working|broken|repair|read description|empty box|box only|"
                     r"manual only|replacement|case only|charger only|cover only|sticker|decal)\b", re.I)


def _excluded(title: str, own: str) -> bool:
    """A listing for a lot, a part or a broken unit - unless that word is in the item's own name: a Magic: The Gathering
    "Bundle" is a product, and dropping every "bundle" listing left it with no comps (real shelf, Dec 5)."""
    return any(m.group(0).lower() not in own for m in EXCLUDE.finditer(title))


TAG_SCHEMA = {"type": "object", "properties": {"sticker_visible": {"type": "boolean"}, "price_usd": {"type": ["number", "null"]}},
              "required": ["sticker_visible", "price_usd"], "additionalProperties": False}
TAG_PROMPT = """Is there a store price sticker or a handwritten price tag physically stuck on or placed next to this item?
Ignore prices printed on packaging, boxes, ads, screens or any listing text. sticker_visible: true only if you can see such
a sticker/tag. price_usd: the price written on it, else null."""


async def verify_tag(crop: bytes) -> tuple[bool, float | None]:
    out, _ = await local_llm.vision_json(crop, TAG_PROMPT, TAG_SCHEMA, max_tokens=40)
    return bool(out.get("sticker_visible")), out.get("price_usd")


async def verify_tags(pairs: list[tuple[dict, dict]], sem: asyncio.Semaphore, look_everywhere: bool = False) -> None:
    """The item read invents prices from packaging/listing text; keep a price only if a sticker is actually seen.
    look_everywhere: also ask about items the read found no price on (the short shelf read misses some stickers)."""
    async def one(c, it):
        if it.get("price_tag_source") == "sticker" or (it.get("price_tag_usd") is None and not look_everywhere):
            return
        async with sem:
            try:
                seen, price = await verify_tag(c["jpeg"])
            except Exception:
                return
        if not seen or price is None:
            if it.get("price_tag_usd") is not None:
                it["price_tag_source"] = "dropped (no sticker seen)"
            it["price_tag_usd"] = None
        else:
            it["price_tag_usd"] = price
            it["price_tag_source"] = "sticker (verified)"

    await asyncio.gather(*(one(c, it) for c, it in pairs))


TAG_WORDS = re.compile(r"\b(price|tag|sticker|label|sign|ticket)\b", re.I)


def assign_tags(pairs: list[tuple[dict, dict]], max_dist: float = 0.6) -> list[tuple[dict, dict]]:
    """Boxes the model read as a price sticker/tag are not items: give their price to the nearest item instead.
    An explicit sticker beats a price guessed from inside an item's own crop. max_dist is in item-box widths."""
    tags, items_ = [], []
    for c, it in pairs:
        if TAG_WORDS.search(it.get("what") or "") and not it.get("brand") and it.get("price_tag_usd") is not None:
            tags.append((c, it["price_tag_usd"]))
        else:
            items_.append((c, it))
    for tc, price in tags:
        tx, ty = (tc["box"][0] + tc["box"][2]) / 2, (tc["box"][1] + tc["box"][3]) / 2
        best, best_d = None, None
        for c, it in items_:
            x1, y1, x2, y2 = c["box"]
            dx = max(x1 - tx, 0, tx - x2)
            dy = max(y1 - ty, 0, ty - y2)
            d = (dx * dx + dy * dy) ** 0.5 / max(1, x2 - x1)
            if best_d is None or d < best_d:
                best, best_d = it, d
        if best is not None and best_d <= max_dist:
            best["price_tag_usd"] = price
            best["price_tag_source"] = "sticker"
    return items_


def item_key(it: dict) -> str:
    """Same product -> same key (brand + model, else brand + item type), so shelf duplicates share one comps lookup."""
    norm = lambda x: re.sub(r"[^a-z0-9]+", "", (x or "").lower())
    return f"{norm(it.get('brand'))}|{norm(it.get('model')) or norm(it.get('what'))}"


def ship_estimate(weight_lb: float | None) -> float:
    w = weight_lb or 2.0
    for limit, cost in SHIP_TABLE:
        if w <= limit:
            return cost
    return SHIP_TABLE[-1][1]


# ---------------------------------------------------------------- identification

# A shelf item needs less than a single close-up: no condition notes, attributes, flags or weight (the shelf result
# shows the name, value and tag). Fewer output tokens is most of a crop's read time.
QUICK_FIELDS = ("is_item", "what", "brand", "model", "key_text", "condition", "price_tag_usd", "search_query", "confidence")
QUICK_SCHEMA = {**ITEM_SCHEMA, "properties": {k: ITEM_SCHEMA["properties"][k] for k in QUICK_FIELDS}, "required": list(QUICK_FIELDS)}
QUICK_PROMPT = """You help a reseller in a thrift store. Identify this item on a shelf for resale on eBay.
what: short noun phrase. brand/model: only if printed or unmistakable (null otherwise). key_text: at most 4 words or numbers
you can actually read. condition from what is visible. price_tag_usd: a store price sticker or tag on or next to the item,
else null. search_query: the best 4-8 word eBay search for this exact item, no condition words. confidence 0-1.
Boxed collectibles (Funko Pop, figures, trading card products): model = the character or product name and number printed
on the box (e.g. "Pocahontas #1017", "Lorwyn Eclipsed Commander Deck"), and put them in search_query.
Be terse; never invent a brand or model you cannot see."""


# On a Funko box the model reads the character and number ("ZERO", "71", "GLITTER") but files them under key_text and
# answers model "Pop": 15 of 16 boxes on the real Funko wall came out as "Funko Pop vinyl figure" with generic comps
# although their names had been read (Dec 5). The box number is how Funko collectors search, so it goes in the query.
PRICE_TOKEN = re.compile(r"^\$?\d+\.\d\d$")


def name_funko(it: dict) -> None:
    """A Funko Pop read as "Pop" with its name and box number in key_text: name it "<Name> #<number>"."""
    text = " ".join(str(x) for x in (it.get("brand"), it.get("what")) if x)
    model = (it.get("model") or "").strip()
    if not re.search(r"funko", text, re.I) or re.search(r"#\d", model):
        return
    words, number = [], None
    for tok in it.get("key_text") or []:
        tok = str(tok).strip()
        m = re.fullmatch(r"#?(\d{1,4})", tok)
        if m and number is None:
            number = m.group(1)
        elif tok and not PRICE_TOKEN.match(tok) and not tok.upper().startswith(("POP", "FUNKO")):
            words.append(tok)
    if not (number and words):
        return
    name = " ".join(w if any(c.islower() for c in w) else w.title() for w in words)
    it["brand"] = "Funko"
    it["model"] = f"{name} #{number}"
    it["search_query"] = f"Funko Pop {name} {number}"


async def identify_local(photo: bytes, quick: bool = False) -> dict:
    if quick:
        out, _ = await local_llm.vision_json(photo, QUICK_PROMPT, QUICK_SCHEMA, max_tokens=220)
        out.update({"attributes": [], "condition_notes": "", "flags": [], "est_weight_lb": None})
    else:
        try:
            out, _ = await local_llm.vision_json(photo, ITEM_PROMPT, ITEM_SCHEMA, max_tokens=500)
        except ValueError:  # the reply was cut off or empty (a 500 on a real thrift scan, Dec 3): the short read instead
            out, _ = await local_llm.vision_json(photo, QUICK_PROMPT, QUICK_SCHEMA, max_tokens=220)
            out.update({"attributes": [], "condition_notes": "", "flags": [], "est_weight_lb": None})
    _clean_nulls(out)
    out["provider"] = f"local:{get_settings().local_vlm_model}"
    return out


# what the model writes when it's looking at a screen or a scene rather than something for sale (a phone screen came
# back as "phone screen showing Card Scout app (not a thrift item)" with is_item true and was priced at $1,700)
NOT_ITEM = re.compile(r"\bnot an? (?:\w+ )?item\b|\bscreen showing\b|\b(?:phone|smartphone|monitor|laptop|tv) screen\b|"
                      r"\bno (?:single|clear) item\b|\bunidentifiable\b", re.I)


NULL_WORDS = {"null", "none", "unknown", "n/a", "na", "unbranded", "no brand", "generic", ""}


def _clean_nulls(out: dict) -> None:
    """The model sometimes writes the word "null" for a field it couldn't read; downstream that looked like a brand
    called "null" and every eBay comparable was rejected for not containing it (seen on shelf scans, Dec 2)."""
    for k in ("brand", "model"):
        v = out.get(k)
        if isinstance(v, str) and v.strip().lower() in NULL_WORDS:
            out[k] = None


async def identify_claude(photo: bytes, hint: dict | None = None) -> dict:
    s = get_settings()
    extra = f"\nA faster model guessed: {hint.get('what')} / {hint.get('brand')} {hint.get('model')} (may be wrong)." if hint else ""
    r = await claude_cli.run(ITEM_PROMPT + extra, image=photo, schema=ITEM_SCHEMA, model=s.claude_cli_model,
                             effort=s.claude_cli_effort)
    out = r["structured"]
    out["provider"] = f"claude-cli:{r.get('model') or s.claude_cli_model}"
    return out


# ---------------------------------------------------------------- eBay comps

async def _browse(params: dict) -> list[dict]:
    key = json.dumps(params, sort_keys=True)
    cached = ebay.cache_get("search", key)
    if cached is not None:
        return cached
    if not await ebay.browse_allowed():
        return []
    tok = await ebay._token("app")
    ebay.note_browse_call()
    r = await http.client().get(BROWSE + "/search", params=params,
                                headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"}, timeout=20)
    out = r.json().get("itemSummaries") or [] if r.status_code == 200 else []
    if r.status_code == 200:
        ebay.cache_put("search", key, out)
    return out


async def _browse_image(photo: bytes, limit: int = 40) -> list[dict]:
    import hashlib

    key = hashlib.sha1(photo).hexdigest() + f":{limit}"
    cached = ebay.cache_get("image", key)
    if cached is not None:
        return cached
    if not await ebay.browse_allowed("image"):
        return []  # quota running low: text search only, save the rest for real scans
    tok = await ebay._token("app")
    ebay.note_browse_call()
    r = await http.client().post(BROWSE + "/search_by_image", params={"limit": limit, "filter": "buyingOptions:{FIXED_PRICE},itemLocationCountry:US"},
                                 json={"image": base64.b64encode(photo).decode()},
                                 headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                                          "Content-Type": "application/json"}, timeout=30)
    out = r.json().get("itemSummaries") or [] if r.status_code == 200 else []
    if r.status_code == 200:
        ebay.cache_put("image", key, out)
    return out


def _norm_tokens(s: str | None) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(w) > 2}


def _summ(it: dict, via: str) -> dict | None:
    price = float((it.get("price") or {}).get("value") or 0)
    if price <= 0:
        return None
    ship = min((float((o.get("shippingCost") or {}).get("value") or 0) for o in it.get("shippingOptions") or []), default=0.0)
    cats = it.get("categories") or []
    return {"id": it.get("itemId"), "title": it.get("title", ""), "price": round(price + ship, 2), "item_price": price,
            "shipping": ship, "condition": it.get("condition"), "url": it.get("itemWebUrl"),
            "image": (it.get("image") or {}).get("imageUrl"), "category_id": cats[0]["categoryId"] if cats else None,
            "category": cats[0].get("categoryName") if cats else None, "via": via}


# ---------------------------------------------------------------- visual consensus

# words that say nothing about which product it is (condition, marketing, packaging, units)
FILLER = set("""vintage vtg rare htf euc excellent great good nice used new nib nwt mint tested works working clean cleaned
lot set bundle with and the for from made usa original authentic genuine oem free shipping ship fast estate find
qt quart quarts cup cups inch inches size sz pre owned preowned only see pics photos read description condition box
retro antique classic collectible collectable beautiful pretty cute old style choose color colors""".split())


def _brand_in(brand: str | None, title: str) -> bool:
    if not brand:
        return True
    b = re.sub(r"[^a-z0-9]", "", brand.lower())
    return b[:6] in re.sub(r"[^a-z0-9]", "", title.lower())


def visual_consensus(item: dict, image_items: list[dict], top: int = 15) -> dict | None:
    """What eBay's look-alike listings agree this is. Returns {"words": [...], "support": n, "drop": [...]} or None.

    Verified on the eval photos (Dec 2): the Spark read a Pyrex Butterprint bowl as "Harvest" and a Corningware Blue
    Cornflower casserole as a "blue floral butter dish", while 12 of the top 12 visually matching listings named the
    right pattern. Words most look-alikes share become the product name; words the photo read that almost none of them
    use (a misread pattern) are dropped. Needs a strong match: most top results must carry the brand the photo read.
    """
    titles = [it.get("title") or "" for it in image_items[:top]]
    titles = [t for t in titles if _brand_in(item.get("brand"), t)]
    if len(titles) < max(6, int(0.5 * min(top, len(image_items)))):
        return None  # the look-alikes don't agree on the brand: no consensus to lean on
    counts: dict[str, int] = {}
    casing: dict[str, str] = {}
    place: dict[str, float] = {}  # average position in the title: keeps "Star Wars Millennium Falcon" in listing order
    for t in titles:
        found = re.findall(r"[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]|[A-Za-z]{3,}", t)
        seen_here: set[str] = set()
        for i, w in enumerate(found):
            k = w.lower()
            if k in FILLER or len(k) < 3 or k in seen_here:
                continue
            seen_here.add(k)
            counts[k] = counts.get(k, 0) + 1
            place[k] = place.get(k, 0.0) + i / max(1, len(found))
            casing.setdefault(k, w if not w.isupper() or len(w) <= 4 else w.title())
    n = len(titles)
    brand_c = _compact(item.get("brand"))
    brand_words = _norm_tokens(item.get("brand"))
    agreed = [k for k, c in counts.items() if c >= 0.5 * n and k not in brand_words and (not brand_c or _compact(k) not in brand_c)]
    agreed = sorted(sorted(agreed, key=lambda k: -counts[k])[:6], key=lambda k: place[k] / counts[k])
    words = [casing[k] for k in agreed]
    said = _norm_tokens(" ".join(x for x in (item.get("model"), item.get("search_query")) if x))
    drop = sorted(w for w in said - brand_words - FILLER if counts.get(w, 0) <= 0.1 * n and not any(ch.isdigit() for ch in w))
    return {"words": words, "support": n, "drop": drop} if words else None


def _compact(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def brand_overruled(item: dict, image_items: list[dict], top: int = 15) -> str | None:
    """The look-alikes' brand when it clearly isn't the one the model read: "MK" on a mug read as Michael Kors while
    15 of eBay's 20 visual matches were that exact Mary Kay pedestal mug (real seller photos, Dec 3), and the brand
    filter then threw the Mary Kay listings away and priced it as a $182 gift bag."""
    titles = [it.get("title") or "" for it in image_items[:top]]
    if len(titles) < 6 or sum(_brand_in(item["brand"], t) for t in titles) > 1:
        return None
    # the read brand has no support at all, so a clear majority of the look-alikes is enough
    other = brand_from_lookalikes({**item, "brand": None}, image_items, top, need=0.5, sure=0.5)
    if not other or _compact(other) in _compact(item["brand"]) or not _looks_like_brand(other, titles):
        return None
    return other


# Words eBay titles lead with that are never a brand (a Dodge watch's look-alikes were display glass; "display" replaced
# DODGE and priced it at $169, real thrift scan Dec 3)
GENERIC = set("""display glass screen protector case cover stand holder mount replacement repair part parts kit pack piece
pcs lot set pair dozen box bag tray frame sign decor home kitchen office kids mens womens women men girls boys baby unisex
large small mini big medium black white silver gold brown blue red green pink clear wooden metal plastic leather steel
ceramic glassware handmade custom personalized gift premium deluxe digital electric wireless portable heavy duty""".split())


def _looks_like_brand(word: str, titles: list[str]) -> bool:
    """A brand reads like a name: not a generic product word, and written capitalised where the titles use it."""
    first = word.split()[0].lower()
    if first in GENERIC or first in FILLER:
        return False
    uses = re.findall(rf"\b({re.escape(word.split()[0])})\b", " ".join(titles), flags=re.I)
    return bool(uses) and sum(u[:1].isupper() for u in uses) >= 0.8 * len(uses)


def brand_from_lookalikes(item: dict, image_items: list[dict], top: int = 15, need: float = 0.7, sure: float = 0.85) -> str | None:
    """A brand the photo didn't show, from the look-alike listings: the word most of them share near the start of the
    title. Only taken when nearly all agree, or the model's own description already contains it."""
    titles = [it.get("title") or "" for it in image_items[:top]]
    if len(titles) < 6:
        return None
    counts: dict[str, int] = {}
    place: dict[str, float] = {}
    casing: dict[str, str] = {}
    for t in titles:
        words = re.findall(r"[A-Za-z][A-Za-z'&-]*[A-Za-z]", t)
        seen: set[str] = set()
        for i, w in enumerate(words[:6]):  # brands lead eBay titles
            full = w.lower()
            if full in FILLER or len(full) < 3:
                continue
            k = full[:5]  # "Fiesta" and "Fiestaware" are one brand
            if k in seen:
                continue
            seen.add(k)
            counts[k] = counts.get(k, 0) + 1
            place[k] = place.get(k, 0.0) + i
            if k not in casing or len(w) < len(casing[k]):
                casing[k] = w
    said = " ".join(str(item.get(x) or "") for x in ("what", "search_query")).lower() + " " + " ".join(item.get("key_text") or []).lower()
    n = len(titles)
    # the item's own type ("pitcher" in "pink pitcher") is what the listings share most, not a brand
    head = re.findall(r"[a-z]+", (item.get("what") or "").lower())
    kind = {head[-1][:5]} if head else set()
    cands = [k for k, c in counts.items() if c >= need * n and k not in kind]
    if not cands:
        return None
    k = min(cands, key=lambda k: place[k] / counts[k])
    if not (counts[k] >= sure * n or casing[k].lower() in said):
        return None
    # the brand as the listings write it, with a short word that leads it ("Le Creuset", not "Creuset")
    phrases: dict[str, int] = {}
    for t in titles:
        words = [w for w in re.split(r"\s+", t.strip()) if w]
        while words and words[0].lower().strip(",.:;!") in FILLER:
            words = words[1:]
        for i, w in enumerate(words[:3]):
            if w.lower().startswith(k):
                lead = words[i - 1] if i == 1 and len(words[0]) <= 3 and words[0][:1].isupper() else None
                ph = re.sub(r"[^A-Za-z0-9'& -]", "", " ".join(x for x in (lead, w) if x))
                phrases[ph] = phrases.get(ph, 0) + 1
                break
    best = max(phrases.items(), key=lambda kv: (kv[1], -len(kv[0])))[0] if phrases else casing[k]
    return best if best.split()[-1].lower().startswith(k) else casing[k]


def check_brand(item: dict, image_items: list[dict]) -> None:
    """Fill a brand the photo didn't show, or replace one nearly all look-alikes contradict (a Le Creuset read as
    "Lodge": both blue enamel Dutch ovens). The read's brand stays unless the listings clearly name another."""
    alt = brand_from_lookalikes(item, image_items)
    if not alt:
        return
    have = item.get("brand")
    if not have:
        item["brand"] = alt
        return
    titles = [it.get("title") or "" for it in image_items[:15]]
    with_have = sum(1 for t in titles if _brand_in(have, t))
    if _compact(alt)[:5] != _compact(have)[:5] and with_have <= 0.15 * len(titles):
        item["brand_read"] = have
        item["brand"] = alt


def apply_consensus(item: dict, cons: dict) -> None:
    """Rename the item to what the look-alikes agree on, keeping the brand the photo read and any model number it read."""
    words = cons["words"]
    taken = {_compact(w) for w in words} | set(cons["drop"])
    brand = item.get("brand") or ""
    brand_c = _compact(brand)
    keep = []
    for w in (item.get("search_query") or "").split():
        c = _compact(w)
        if not c or c in taken or (brand_c and c in brand_c) or c in FILLER:
            continue
        if any(ch.isdigit() for ch in w):
            if re.search(r"\d{3,}", w) and "." not in w:  # a model / set number like 75257 or AWRCC1; not "2.5" or "8"
                keep.append(w)
        taken.add(c)
    item["search_query"] = " ".join([brand] + words[:5] + keep[:2]).strip()
    if cons["drop"] or not item.get("model"):
        item["model"] = " ".join(w for w in words[:2])
    item["confidence"] = max(item.get("confidence", 0), 0.8)
    item["consensus"] = {"words": words, "support": cons["support"], "dropped": cons["drop"]}


async def comps(item: dict, photo: bytes, image_items: list[dict] | None = None) -> dict:
    """Text search + eBay image search, cleaned. Returns asks stats (incl. shipping) and the best-matching listings."""
    q = item.get("search_query") or " ".join(x for x in (item.get("brand"), item.get("model"), item.get("what")) if x)
    cond = item.get("condition", "unknown")
    cond_filter = "conditionIds:{1000|1500}" if cond.startswith("new") else "conditionIds:{3000|2500|2750|4000|5000|6000}" if cond.startswith("used") else ""
    flt = ",".join(x for x in ("buyingOptions:{FIXED_PRICE}", "itemLocationCountry:US", cond_filter) if x)
    code = item.get("barcode")
    # the barcode fixes the product, not its condition: search every condition (the photo's condition guess can be off)
    gtin_q = _browse({"gtin": code, "limit": 50, "filter": "buyingOptions:{FIXED_PRICE},itemLocationCountry:US"}) if code \
        else asyncio.sleep(0, result=[])
    img_q = asyncio.sleep(0, result=image_items) if image_items is not None else _browse_image(photo)
    text_items, image_items, gtin_items = await asyncio.gather(_browse({"q": q, "limit": 60, "filter": flt}), img_q, gtin_q)
    key = _norm_tokens(" ".join(x for x in (item.get("brand"), item.get("model"), item.get("what")) if x))
    brand = _norm_tokens(item.get("brand"))
    allow_parts = cond == "for_parts"
    own = " ".join(x for x in (q, item.get("brand"), item.get("model"), item.get("what")) if x).lower()
    seen, pool = set(), []
    # Same barcode = same product: these comps skip the fuzzy title checks below.
    for it in gtin_items:
        s = _summ(it, "barcode")
        if s and s["id"] not in seen and (allow_parts or not _excluded(s["title"], own)):
            s["overlap"] = 1.0
            seen.add(s["id"])
            pool.append(s)
    exact = len(pool) >= 3  # enough exact-barcode listings: fuzzy text/image matches would only add noise
    for via, items_ in ([] if exact else [("text", text_items), ("image", image_items)]):
        for it in items_:
            s = _summ(it, via)
            if not s or s["id"] in seen or (not allow_parts and _excluded(s["title"], own)):
                continue
            t = _norm_tokens(s["title"])
            overlap = len(key & t) / max(1, len(key))
            if brand and not (brand & t):
                continue  # a different brand is a different item
            if via == "text" and overlap < 0.34:
                continue
            s["overlap"] = round(overlap, 2)
            seen.add(s["id"])
            pool.append(s)
    image_agree = sum(1 for s in pool if s["via"] == "image") / max(1, len(image_items[:40])) if image_items else 0.0
    # Keep comps in the category eBay's image search puts this object in: stops a console being priced against its
    # controllers, or a radio against its remote.
    img_cats: dict[str, int] = {}
    for it in image_items[:20]:
        for c in (it.get("categories") or [])[:1]:
            img_cats[c["categoryId"]] = img_cats.get(c["categoryId"], 0) + 1
    main_cat = max(img_cats.items(), key=lambda kv: kv[1]) if img_cats else None
    if not exact and main_cat and main_cat[1] >= 0.3 * min(20, len(image_items)):
        same = [s for s in pool if s["category_id"] == main_cat[0]]
        if len(same) >= 3:
            pool = same
    prices = sorted(s["price"] for s in pool)
    if len(prices) >= 4:  # drop accessory-priced stragglers and wild outliers
        med = prices[len(prices) // 2]
        pool = [s for s in pool if 0.3 * med <= s["price"] <= 4 * med]
        prices = sorted(s["price"] for s in pool)

    def pct(p):
        k = (len(prices) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return round(prices[lo] + (prices[hi] - prices[lo]) * (k - lo), 2)

    cats: dict[str, list] = {}
    for s in pool:
        if s["category_id"]:
            cats.setdefault(s["category_id"], []).append(s["category"])
    top_cat = max(cats.items(), key=lambda kv: len(kv[1])) if cats else None
    stats = {"n": len(prices), "floor": prices[0], "p25": pct(0.25), "median": pct(0.5), "p75": pct(0.75)} if prices else {"n": 0}
    pool.sort(key=lambda s: (-s["overlap"], s["price"]))
    sold_link = "https://www.ebay.com/sh/research?marketplace=EBAY-US&tabName=SOLD&keywords=" + "+".join(q.split())
    return {"query": q, "stats": stats, "items": pool[:8], "image_search_agreement": round(image_agree, 2),
            "barcode_matches": sum(1 for s in pool if s["via"] == "barcode"),
            "sold_research_url": sold_link,
            "category": {"id": top_cat[0], "name": top_cat[1][0], "votes": len(top_cat[1])} if top_cat else None,
            "note": "eBay's public API has no sold prices; these are current asks incl. shipping"
                    + ("" if text_items or image_items else " (none fetched: eBay quota low or no results)")}


# ---------------------------------------------------------------- flip math

FAKE_PRONE = re.compile(r"\b(louis vuitton|lv|gucci|chanel|prada|coach|michael kors|kate spade|nike|jordan|supreme|yeezy|"
                        r"rolex|omega|cartier|tiffany|pandora|beats|airpods|apple watch|ray-?ban|oakley|north face|"
                        r"canada goose|ugg|lululemon|funko|lego)\b", re.I)
ELECTRONIC = re.compile(r"\b(console|camera|radio|speaker|headphone|phone|tablet|laptop|computer|mixer|vacuum|player|"
                        r"receiver|amplifier|tv|monitor|game|controller|drone|watch)\b", re.I)


def risk_flags(item: dict) -> list[str]:
    text = " ".join(str(x) for x in (item.get("brand"), item.get("model"), item.get("what")) if x)
    # the model sometimes answers with a checklist key ("no_missing_parts"): those are non-findings, not concerns
    out = [f.strip() for f in (item.get("flags") or [])
           if f.strip() and " " in f.strip() and not f.lower().startswith(("no ", "none", "seller claims"))]
    if FAKE_PRONE.search(text):
        out.append("often counterfeited: check tags/serials")
    if ELECTRONIC.search(text):
        out.append("test it powers on and works")
    return list(dict.fromkeys(out))


def flip_math(item: dict, comp: dict, buy_price: float | None) -> dict:
    s = get_settings()
    st = comp["stats"]
    if st["n"] < 3:
        return {"verdict": "UNSURE", "reason": f"only {st['n']} comparable listings", "est_resale": None}
    est_resale = round(st["median"] * ASK_TO_SOLD, 2)
    free = est_resale >= s.ebay_free_shipping_min_price
    ship = ship_estimate(item.get("est_weight_lb"))
    fee = listings.fee_estimate(est_resale, free_shipping=False)["fee"]
    net = round(est_resale - fee - (ship if free else 0), 2)
    out = {"est_resale": est_resale, "basis": f"median ask ${st['median']:,.2f} of {st['n']} listings × {ASK_TO_SOLD}",
           "fees": round(fee, 2), "shipping_est": ship, "shipping_paid_by": "seller" if free else "buyer",
           "net_after_fees": net, "buy_price": buy_price}
    if buy_price is None:
        out.update({"verdict": "CHECK", "reason": f"worth ~${est_resale:,.0f}; no price tag seen",
                    "max_buy": round(max(0.0, net * 0.5), 2)})
        return out
    profit = round(net - buy_price, 2)
    roi = profit / buy_price if buy_price else None
    out.update({"profit": profit, "roi": round(roi, 2) if roi is not None else None, "max_buy": round(max(0.0, net * 0.5), 2)})
    if item.get("confidence", 0) < 0.5:
        out.update({"verdict": "UNSURE", "reason": "item identity unclear"})
    elif profit >= max(15.0, buy_price * 2) and est_resale >= 3 * buy_price:  # resellers' 3x rule plus a dollar floor
        out.update({"verdict": "BUY", "reason": f"~${profit:,.0f} profit ({roi:.0%} ROI)" if roi is not None else f"~${profit:,.0f} profit"})
    elif profit >= 8:
        out.update({"verdict": "MAYBE", "reason": f"~${profit:,.0f} profit; thin"})
    else:
        out.update({"verdict": "PASS", "reason": f"~${profit:,.0f} profit after fees" + (" and shipping" if free else "")})
    return out


async def category_suggestion(query: str) -> dict | None:
    tok = await ebay._token("app")
    try:
        r = await http.client().get(f"{TAXONOMY}/category_tree/0/get_category_suggestions", params={"q": query},
                                    headers={"Authorization": f"Bearer {tok}"}, timeout=15)
        sug = r.json().get("categorySuggestions") or []
    except (httpx.HTTPError, ValueError):
        return None
    if not sug:
        return None
    c = sug[0]["category"]
    return {"id": c["categoryId"], "name": c["categoryName"],
            "path": " > ".join(a["categoryName"] for a in reversed(sug[0].get("categoryTreeNodeAncestors") or [])) + " > " + c["categoryName"]}


async def category_aspects(category_id: str) -> list[dict]:
    tok = await ebay._token("app")
    try:
        r = await http.client().get(f"{TAXONOMY}/category_tree/0/get_item_aspects_for_category", params={"category_id": category_id},
                                    headers={"Authorization": f"Bearer {tok}"}, timeout=15)
        aspects = r.json().get("aspects") or []
    except (httpx.HTTPError, ValueError):
        return []
    out = []
    for a in aspects:
        cons = a.get("aspectConstraint") or {}
        out.append({"name": a["localizedAspectName"], "required": bool(cons.get("aspectRequired")),
                    "usage": cons.get("aspectUsage"), "mode": cons.get("aspectMode"),
                    "values": [v["localizedValue"] for v in (a.get("aspectValues") or [])[:40]]})
    return out


async def allowed_conditions(category_id: str) -> list[dict]:
    tok = await ebay._token("app")
    try:
        r = await http.client().get(f"{METADATA}/get_item_condition_policies", params={"filter": f"categoryIds:{{{category_id}}}"},
                                    headers={"Authorization": f"Bearer {tok}"}, timeout=15)
        pol = (r.json().get("itemConditionPolicies") or [{}])[0]
    except (httpx.HTTPError, ValueError):
        return []
    return [{"id": c["conditionId"], "name": c["conditionDescription"]} for c in pol.get("itemConditions") or []]


# ---------------------------------------------------------------- one item end to end

async def scan_item(photo: bytes, *, buy_price: float | None = None, use_claude: bool = True,
                    hires: bytes | None = None) -> dict:
    """Identify -> comps -> flip math. Escalates to Claude when the local read is weak or the item looks valuable."""
    from .pipeline import claude_ready

    t0 = time.perf_counter()
    timings: dict[str, int] = {}
    route = ["local"]
    # Focus on the item being looked at before anything else: a glasses photo is a whole room, and both eBay's
    # image search and the model latched onto the background (glasses-like eval, Dec 2: 7/12 -> see IMPROVEMENT_LOOP)
    whole = photo
    try:
        got = await local_llm.focus_item(photo, source=hires)
    except Exception as e:
        log.warning("focus failed: %s", e)
        got = None
    if got and 0.03 <= got[1] < 0.6:  # fills most of the frame already: keep the whole photo; under 3% is a sliver
        # (a 1% crop of a rack was priced as "clothing", Dec 3)
        photo = got[0]
        route.append(f"focus {got[1]:.0%}")
    timings["focus"] = int((time.perf_counter() - t0) * 1000)
    # eBay's image search needs only the photo: run it alongside the Spark's read instead of after it
    image_task = asyncio.create_task(_browse_image(photo))
    item, bc = await asyncio.gather(identify_local(photo), barcode.identify(whole))
    image_items = None
    if not item.get("brand") and not bc:
        image_items = await image_task
        item["brand"] = brand_from_lookalikes(item, image_items)
    if bc:
        apply_barcode(item, bc)
        route.append(f"barcode {bc['code']}" + (f" ({bc['product']['source']})" if bc.get("product") else " (unknown product)"))
    timings["identify_local"] = int((time.perf_counter() - t0) * 1000)
    if (item.get("is_item") is False or NOT_ITEM.search(item.get("what") or "")) and not bc:
        # a screen, a wall, a person: no comps, no price (a phone screen came back at $4,258, Dec 3)
        image_task.cancel()
        comp = {"query": item.get("search_query") or "", "stats": {"n": 0}, "items": [], "image_search_agreement": 0.0,
                "barcode_matches": 0, "sold_research_url": None, "category": None, "note": "not an item for sale"}
        timings["total"] = int((time.perf_counter() - t0) * 1000)
        item["flags"] = []
        return {"item": item, "comps": comp, "deal": flip_math(item, comp, buy_price), "route": route + ["not an item"],
                "timings_ms": timings}
    s = time.perf_counter()
    image_items = image_items if image_items is not None else await image_task
    if item.get("brand") and not bc:
        fix = brand_overruled(item, image_items)
        if fix:
            route.append(f"brand {item['brand']} -> {fix} (look-alikes)")
            item["search_query"] = re.sub(re.escape(item["brand"]), fix, item.get("search_query") or "", flags=re.I)
            if fix.lower() not in item["search_query"].lower():
                item["search_query"] = f"{fix} {item['search_query']}".strip()
            item["brand"] = fix
    cons = None if bc and bc.get("product") else visual_consensus(item, image_items)
    if cons:
        apply_consensus(item, cons)
        route.append("visual consensus (" + " ".join(cons["words"][:3]) + (f"; dropped {' '.join(cons['drop'])}" if cons["drop"] else "") + ")")
    name_funko(item)
    comp = await comps(item, photo, image_items)
    timings["comps"] = int((time.perf_counter() - s) * 1000)
    price = buy_price if buy_price is not None else item.get("price_tag_usd")
    deal = flip_math(item, comp, price)
    item["flags"] = risk_flags(item)
    weak = (item.get("confidence", 0) < 0.6 or comp["stats"]["n"] < 3 or comp["image_search_agreement"] < 0.15) and \
        not comp.get("barcode_matches", 0) >= 3
    # Look-alikes agreeing on the name is the check Claude would have done (it ran on 64% of scans at ~9 s): only a
    # valuable item with no consensus still gets a second look.
    valuable = (deal.get("est_resale") or 0) >= get_settings().claude_review_min_usd / 3 and not cons
    if use_claude and claude_ready() and (weak or valuable):
        s = time.perf_counter()
        try:
            c_item = await identify_claude(photo, item)
            route.append("claude (" + ("unclear" if weak else "valuable") + ")")
            c_comp = await comps(c_item, photo, image_items)
            if c_comp["stats"]["n"] >= comp["stats"]["n"] * 0.6 or c_item.get("confidence", 0) > item.get("confidence", 0):
                item, comp = c_item, c_comp
                item["flags"] = risk_flags(item)
                price = buy_price if buy_price is not None else item.get("price_tag_usd")
                deal = flip_math(item, comp, price)
        except Exception as e:
            log.warning("claude item check failed: %s", e)
            route.append("claude failed")
        timings["claude"] = int((time.perf_counter() - s) * 1000)
    timings["total"] = int((time.perf_counter() - t0) * 1000)
    return {"item": item, "comps": comp, "deal": deal, "route": route, "timings_ms": timings}


def apply_barcode(item: dict, bc: dict) -> None:
    """A barcode's product record is an exact identity: it names the item and drives an exact-match eBay search."""
    item["barcode"] = bc["code"]
    p = bc.get("product")
    if not p:
        return
    item["barcode_product"] = p
    item["search_query"] = (p.get("title") or "")[:80] or item.get("search_query")
    if p.get("brand") and p["kind"] != "book":
        item["brand"] = p["brand"]
    if p.get("model") and p["kind"] == "product":
        item["model"] = p["model"]
    if p["kind"] == "book":
        item["what"] = "book: " + (p.get("title") or "")
    item["confidence"] = max(float(item.get("confidence") or 0), 0.9)


def item_pages(r: dict) -> list[dict]:
    from . import display

    it, deal, comp = r["item"], r["deal"], r["comps"]
    money = display._money
    accent = {"BUY": "green", "MAYBE": "amber", "PASS": "red", "CHECK": "blue", "UNSURE": "blue"}.get(deal["verdict"], "blue")
    name = " ".join(x for x in (it.get("brand"), it.get("model")) if x) or it.get("what", "?")
    lines = []
    if deal.get("est_resale"):
        lines.append(f"Resale ~{money(deal['est_resale'])} ({comp['stats']['n']} asks)")
        lines.append(f"Net ~{money(deal['net_after_fees'])} after fees" + (" + ship" if deal["shipping_paid_by"] == "seller" else ""))
    if deal.get("buy_price") is not None:
        lines.append(f"Tag {money(deal['buy_price'])} → profit {money(deal.get('profit'))}")
    elif deal.get("max_buy"):
        lines.append(f"Pay at most {money(deal['max_buy'])}")
    for f in (it.get("flags") or [])[:2]:
        lines.append("⚠ " + f)
    p1 = {"layout": "scan_result", "headline": display._clip(name, 28), "subhead": display._clip(it.get("what", ""), 40),
          "lines": [display._clip(l) for l in lines][:6], "verdict": deal["verdict"], "accent": accent, "footer": None}
    p2 = display.message("eBay asks", [f"{money(c['price'])} {c['title'][:26]}" for c in comp["items"][:5]] or ["No comparable listings"],
                         footer=display._clip(comp["note"], 60))
    p3 = display.message("Details", [display._clip(x) for x in (it.get("key_text") or [])[:3] + (it.get("attributes") or [])[:3]] or ["—"])
    pages = [p1, p2, p3]
    for i, p in enumerate(pages):
        p["footer"] = f"{i + 1}/{len(pages)}" + (f" · {p['footer']}" if p.get("footer") else "")
    return pages


# ---------------------------------------------------------------- whole aisle / shelf in one photo

# The model's own detection format ("bbox_2d" + label). The old bare-array request failed on real thrift photos
# (Dec 3): glass display cases came back as an empty list, and a pegboard as quoted strings ("870,205,978,464") that
# looped through dozens of keychains until the reply was cut off.
DETECT_PROMPT = ('Detect every separate product for sale in this store photo, including items on shelves, hooks and inside '
                 'glass display cases; skip shelves, walls, signs and people. Output JSON: [{"bbox_2d": [x1, y1, x2, y2], '
                 '"label": "short product name"}], at most 25, biggest and most valuable-looking first.')
BBOX_RE = re.compile(r'"bbox_2d"\s*:\s*\[?\s*"?\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)')


# A crowded shelf is looked at in two overlapping halves: asked about the whole thing, the model summarised it and
# skipped a full row of Funko Pop boxes; per half it named all 16 by character (real thrift photo, Dec 3).
TILES = ((0.0, 0.55), (0.45, 1.0))
# A retail shelf holds 25-30 products and a thrift Funko wall 39 things (real shelves, Dec 5); at 15, then 30, the
# smallest items were cut first, which on a Funko wall means figures. Each item costs ~4.5 eBay Browse calls, so a full
# 40-item shelf uses ~180 of the 5,000 a day.
MAX_SHELF_ITEMS = 40
SHELF_CROP_SIDE = 768


async def _detect_tile(photo: bytes) -> list[list[int]]:
    msg, _ = await local_llm.chat([{"role": "user", "content": [local_llm._image_part(photo), {"type": "text", "text": DETECT_PROMPT}]}],
                                  max_tokens=700)
    text = msg.get("content") or ""
    # every complete box, even when the reply was cut off mid-list
    return [[int(float(v)) for v in m.groups()] for m in BBOX_RE.finditer(text)] or local_llm.parse_boxes(text)


def _tiles(photo: bytes, regions=None) -> list[tuple[tuple, bytes]]:
    """Crops of the photo: (region, jpeg). A region is (x0, y0, x1, y1) as shares of the photo; default the two rows."""
    img = Image.open(io.BytesIO(photo)).convert("RGB")
    W, H = img.size
    tiles = []
    for r in regions or [(0.0, top, 1.0, bottom) for top, bottom in TILES]:
        buf = io.BytesIO()
        img.crop((int(r[0] * W), int(r[1] * H), int(r[2] * W), int(r[3] * H))).save(buf, "JPEG", quality=90)
        tiles.append((r, buf.getvalue()))
    return tiles


def _untile(r: tuple, b: list) -> list[int]:
    """A tile's 0-1000 box back to whole-photo 0-1000 coordinates."""
    return [int(r[0] * 1000 + b[0] * (r[2] - r[0])), int(r[1] * 1000 + b[1] * (r[3] - r[1])),
            int(r[0] * 1000 + b[2] * (r[2] - r[0])), int(r[1] * 1000 + b[3] * (r[3] - r[1]))]


async def _detect(photo: bytes, regions=None) -> list[list[int]]:
    tiles = _tiles(photo, regions)
    found = await asyncio.gather(*(_detect_tile(b) for _, b in tiles))
    return [_untile(r, b) for (r, _), bs in zip(tiles, found) for b in bs]


# Listing 20+ boxes in one half of a dense wall, the model leaves a few out or boxes two neighbours as one, and which
# ones changes from run to run (Funko wall, Dec 5: 13-17 of 18 found). A dense shelf gets a second look in four
# overlapping quarters, where each figure is bigger and the list shorter; the two passes are merged. Sparse shelves
# skip it, so big items are never cut up by the quarter edges.
DENSE_SHELF = 12
QUARTERS = ((0.0, 0.0, 0.55, 0.55), (0.45, 0.0, 1.0, 0.55), (0.0, 0.45, 0.55, 1.0), (0.45, 0.45, 1.0, 1.0))


async def _item_boxes(photo: bytes) -> list[list[int]]:
    raw = await _detect(photo)
    if len(clean_boxes(raw)) >= DENSE_SHELF:
        raw += await _detect(photo, QUARTERS)
    return clean_boxes(raw)


# Retail shelves price products with labels on the shelf edge (or on the peg hook), not stickers on the product. Read
# from each product's crop, the price came from whichever label sat in the crop's margin: a $250 racing wheel got a
# neighbour's $29 and a $40 booster box a $5.99 single-pack hook label (real shelves, Dec 5). The labels are read once
# for the whole shelf and each product takes the one in its own column.
LABEL_PROMPT = ('Find every printed store price label on the shelf edges and on peg hooks in this photo (electronic or paper '
                'shelf labels; not stickers on products, not prices printed on packaging). Electronic labels print the cents '
                'as small raised digits next to the dollars ("$59" with a small "99" = 59.99): include them. Output JSON: [{"bbox_2d": [x1, y1, '
                'x2, y2], "price": 19.99, "text": "the product words printed on the label, if readable, else empty"}].')
LABEL_RE = re.compile(r'\{[^{}]*?"bbox_2d"\s*:\s*\[([^\]]*)\][^{}]*?"price"\s*:\s*"?\$?(\d+(?:\.\d+)?)"?(?:[^{}]*?"text"\s*:\s*"([^"]*)")?', re.S)


async def _label_tile(photo: bytes) -> list[dict]:
    msg, _ = await local_llm.chat([{"role": "user", "content": [local_llm._image_part(photo), {"type": "text", "text": LABEL_PROMPT}]}],
                                  max_tokens=900)
    out = []
    for m in LABEL_RE.finditer(re.sub(r"^.*?</think>", "", msg.get("content") or "", flags=re.S)):
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", m.group(1))][:4]
        if len(nums) == 4 and 0 < float(m.group(2)) < 10000:
            out.append({"box": nums, "price": float(m.group(2)), "text": (m.group(3) or "").strip()})
    return out


async def shelf_labels(photo: bytes) -> list[dict]:
    tiles = _tiles(photo)
    found = await asyncio.gather(*(_label_tile(b) for _, b in tiles))
    labels = []
    for (r, _), ls in zip(tiles, found):
        for lab in ls:
            box = _untile(r, lab["box"])
            # the tiles overlap: a label seen in both halves is one label
            if not any(abs(box[0] - o["box"][0]) < 15 and abs(box[1] - o["box"][1]) < 15 and o["price"] == lab["price"] for o in labels):
                labels.append({**lab, "box": box})
    # the raised cents are the easiest part to miss ("$47" for $47.99): where most of the shelf's labels end in .99,
    # a whole-dollar reading is one of them
    cents99 = [lab for lab in labels if round(lab["price"] % 1, 2) == 0.99]
    if len(cents99) >= 0.6 * len(labels):
        for lab in labels:
            if lab["price"] % 1 == 0:
                lab["price"] += 0.99
    return labels


GENERIC = {"pack", "packs", "card", "cards", "game", "games", "box", "boxes", "edition", "collection", "collector", "trading",
           "booster", "set", "the", "and", "for", "with", "new", "series", "deck", "kit", "bundle", "tcg"}
# a maker or platform name says little about WHICH product: a "Nintendo Joy-Con" label went to a Nintendo screen
# protector (Dec 5)
PLATFORM = {"nintendo", "switch", "magic", "gathering", "pokemon", "disney", "marvel", "star", "wars", "playstation", "xbox",
            "sony", "apple", "kayou", "topps", "panini", "wizards", "coast", "netflix", "funko"}


def _label_contradicts(label_text: str, item: dict) -> bool:
    """The label names a product and none of its specific words are in what we think the item is (both read off one photo)."""
    words = {w for w in re.findall(r"[a-z0-9]{3,}", label_text.lower()) if w not in GENERIC and w not in PLATFORM}
    own = " ".join(str(x) for x in (item.get("brand"), item.get("model"), item.get("what"), item.get("search_query")) if x).lower()
    return bool(words) and not any(w in own for w in words)


def assign_shelf_labels(pairs: list[tuple[dict, dict]], labels: list[dict], W: int, H: int) -> int:
    """Give each item the price label in its own column: on the shelf edge just below it, or on the hook just above it.
    Box coordinates: items in pixels (c["box"]), labels in 0-1000. Returns how many items got a label."""
    n = 0
    for c, it in pairs:
        x1, y1, x2, y2 = c["box"][0] / W * 1000, c["box"][1] / H * 1000, c["box"][2] / W * 1000, c["box"][3] / H * 1000
        h = max(1.0, y2 - y1)
        below_best, above_best = None, None  # (gap, label)
        for lab in labels:
            lx = (lab["box"][0] + lab["box"][2]) / 2
            if not x1 <= lx <= x2 or _label_contradicts(lab["text"], it):
                continue
            if y1 <= (lab["box"][1] + lab["box"][3]) / 2 <= y2:  # on the product itself (a clearance sticker)
                below_best = (-1e9, lab)
                break
            below, above = lab["box"][1] - y2, y1 - lab["box"][3]
            # a shelf-edge label sits under the product (allowing the box to overlap it a little); a hook label just above
            if -0.15 * h <= below <= 0.6 * h and (below_best is None or below < below_best[0]):
                below_best = (below, lab)
            elif -0.1 * h <= above <= 0.35 * h and (above_best is None or above < above_best[0]):
                above_best = (above, lab)
        # the rail above a shelf item prices the shelf above it (a Displate took the Yu-Gi-Oh label over it, Dec 5):
        # a label above counts only when there is none below, as for an item hanging from a hook
        best = (below_best or above_best or (None, None))[1]
        if best is not None:
            it["price_tag_usd"], it["price_tag_source"] = best["price"], "shelf label"
            if best["text"]:
                it["price_label_text"] = best["text"]
            n += 1
        else:
            # a retail shelf: a price read from the crop is a neighbour's label, not this item's
            it["price_tag_usd"], it["price_tag_source"] = None, "no shelf label in its column"
    return n


RETAIL_MIN_LABELS = 3


def is_retail_shelf(labels: list[dict], boxes: list[list[int]]) -> bool:
    """Priced by labels on the shelf edges and hooks (a store), not stickers on each item (a thrift store). The label
    pass also finds stickers, but those sit inside an item's box; shelf labels sit outside, on the rails."""
    def inside(lab):
        cx, cy = (lab["box"][0] + lab["box"][2]) / 2, (lab["box"][1] + lab["box"][3]) / 2
        return any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes)

    return len(labels) >= RETAIL_MIN_LABELS and sum(not inside(lab) for lab in labels) > len(labels) / 2


# eBay asks run above what sells, and new stock at full price rarely resells for even 2x: the four 2.3-2.6x "deals" left on
# the real retail shelves were all a wrong label or comps of a bigger product (Joy-Con priced as console bundles, Dec 5)
RETAIL_GUARD_RATIO = 2.0


def retail_guard(deal: dict) -> dict:
    """New retail stock almost never sells on eBay for 2x its shelf price. When the math says it does, the label belongs
    to a neighbour or the comps are a bigger product (a $45 Commander deck priced as the $196 set of four, Dec 5): show
    the numbers but ask for a check instead of saying buy."""
    tag, resale = deal.get("buy_price"), deal.get("est_resale")
    if deal.get("verdict") in ("BUY", "MAYBE") and tag and resale and resale >= RETAIL_GUARD_RATIO * tag:
        return {**deal, "verdict": "CHECK", "reason": f"~${resale:,.0f} on eBay vs ${tag:,.2f} here looks too good for new "
                                                      "stock: check the label is this item's and the comps are the same product"}
    return deal


def clean_boxes(boxes: list[list[int]], max_items: int = MAX_SHELF_ITEMS) -> list[list[int]]:
    """Tidy the model's item boxes (0-1000 coords): it sometimes repeats boxes in a loop, boxes parts of one item
    (a lens, a controller in a bundle), or boxes price stickers and shelf boards."""
    def area(b):
        return max(0, b[2] - b[0]) * max(0, b[3] - b[1])

    def inter(a, b):
        return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))

    cands = []
    for b in boxes:
        if len(b) != 4:
            continue
        x1, y1, x2, y2 = (max(0, min(1000, v)) for v in b)
        w, h = x2 - x1, y2 - y1
        # stickers, slivers, shelf boards. A boxed figure on a dense wall is ~1% of a glasses still: at 1.2% the Funko
        # wall lost Red Guardian and Kronk (Dec 5); price stickers stay under 0.5%
        if w <= 0 or h <= 0 or w * h < 6000 or w / h > 6 or h / w > 6:
            continue
        cands.append([x1, y1, x2, y2])
    kept: list[list[int]] = []
    for b in sorted(cands, key=area, reverse=True):  # biggest first: whole items win over their parts
        if any(inter(b, k) >= 0.8 * area(b) or inter(b, k) >= 0.6 * area(k) for k in kept):
            continue
        kept.append(b)
        if len(kept) >= max_items:
            break
    return kept


# Boxes come from the full shelf photo: a 1280 px copy was faster but missed and merged items (shelf0: 9 -> 5 found,
# brands 4 -> 1 of 4; Dec 2), so detection keeps the 2048 px photo.
DETECT_SIDE = 2048


async def scan_aisle(photo: bytes, hires: bytes | None = None) -> dict:
    """[photo]: the shelf (<= 2048 px). [hires]: the same photo at full resolution, if larger: items are cropped from it
    so a sharp 12 MP glasses still keeps its detail for reading brands and stickers."""
    import io

    from PIL import Image

    t0 = time.perf_counter()
    small = _shrink(photo, DETECT_SIDE)
    boxes, labels = await asyncio.gather(_item_boxes(small), shelf_labels(small))
    retail = is_retail_shelf(labels, boxes)
    img = Image.open(io.BytesIO(hires or photo)).convert("RGB")
    W, H = img.size
    crops = []
    for b in boxes:
        x1, y1, x2, y2 = b[0] / 1000 * W, b[1] / 1000 * H, b[2] / 1000 * W, b[3] / 1000 * H
        if x2 - x1 < 24 or y2 - y1 < 24 or (x2 - x1) * (y2 - y1) > 0.8 * W * H:
            continue
        mx, my = (x2 - x1) * 0.12, (y2 - y1) * 0.12  # margin so a price tag next to the item comes along
        crop = img.crop((int(max(0, x1 - mx)), int(max(0, y1 - my)), int(min(W, x2 + mx)), int(min(H, y2 + my))))
        # small items get blown up so their printed names are big enough to read: at 320 px a Funko box in a glasses
        # still came back as "Funko Pop vinyl figure" for 15 of 18 boxes whose names a person can read (Dec 5)
        if max(crop.size) < SHELF_CROP_SIDE:
            k = SHELF_CROP_SIDE / max(crop.size)
            crop = crop.resize((int(crop.size[0] * k), int(crop.size[1] * k)), Image.LANCZOS)
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=90)
        jpeg = _shrink(buf.getvalue(), 1024)
        # eBay's image search for this item starts now, alongside the Spark's read of it
        crops.append({"box": [round(x1), round(y1), round(x2), round(y2)], "jpeg": jpeg,
                      "image_task": asyncio.create_task(_browse_image(jpeg))})
    t_detect = int((time.perf_counter() - t0) * 1000)
    sem = asyncio.Semaphore(12)  # the Qwen4 server batches up to 16 requests

    async def ident(c):  # phase 1: read every crop, 8 at a time on 1024 px crops (vLLM batches these)
        async with sem:
            try:
                it = await identify_local(c["jpeg"], quick=True)
                it["provider"] += " (aisle)"
                return it
            except Exception as e:
                log.warning("aisle identify failed: %s", e)
                return None

    t1 = time.perf_counter()
    idents = await asyncio.gather(*(ident(c) for c in crops))
    t_ident = int((time.perf_counter() - t1) * 1000)
    pairs = assign_tags([(c, it) for c, it in zip(crops, idents) if it and it.get("is_item", True)])
    if retail:
        assign_shelf_labels(pairs, labels, W, H)
    else:
        await verify_tags(pairs, sem, look_everywhere=True)
    # name each item from what its look-alikes agree on (as single scans do)
    for c, it in pairs:
        try:
            c["image_items"] = await c["image_task"]
        except Exception:
            c["image_items"] = []
        check_brand(it, c["image_items"])
        cons = visual_consensus(it, c["image_items"])
        if cons:
            apply_consensus(it, cons)
        name_funko(it)  # after the look-alikes: they are often what says "Funko"
    for c in crops:
        if "image_items" not in c:
            c["image_task"].cancel()

    # phase 2: one eBay comps lookup per distinct product (duplicates on a shelf share it)
    groups: dict[str, list[int]] = {}
    for i, (_, it) in enumerate(pairs):
        groups.setdefault(item_key(it), []).append(i)
    comp_by_key: dict[str, dict] = {}

    async def comp_for(key, idx):
        c, it = pairs[idx[0]]
        async with sem:
            try:
                comp_by_key[key] = await comps(it, c["jpeg"], c.get("image_items"))
            except Exception as e:
                log.warning("aisle comps failed: %s", e)

    t2 = time.perf_counter()
    await asyncio.gather(*(comp_for(k, idx) for k, idx in groups.items()))
    t_comps = int((time.perf_counter() - t2) * 1000)

    found = []
    for i, (c, it) in enumerate(pairs):
        comp = comp_by_key.get(item_key(it))
        if not comp:
            continue
        it["flags"] = risk_flags(it)
        deal = flip_math(it, comp, it.get("price_tag_usd"))
        if retail:
            deal = retail_guard(deal)
        cx = (c["box"][0] + c["box"][2]) / 2 / W
        cy = (c["box"][1] + c["box"][3]) / 2 / H
        where = ("top" if cy < 0.34 else "middle" if cy < 0.67 else "bottom") + " " + ("left" if cx < 0.34 else "center" if cx < 0.67 else "right")
        found.append({"where": where, "box": c["box"], "item": it, "comps": comp, "deal": deal, "route": ["local"],
                      "shared_comps": len(groups[item_key(it)]) > 1, "_jpeg": c["jpeg"]})

    def score(f):
        d = f["deal"]
        return (d.get("profit") if d.get("profit") is not None else (d.get("net_after_fees") or 0) * 0.5)

    found.sort(key=score, reverse=True)
    return {"items": found, "shelf_type": "retail" if retail else "thrift", "labels": len(labels),
            "timings_ms": {"detect": t_detect, "identify": t_ident, "comps": t_comps, "comp_lookups": len(groups),
                                           "total": int((time.perf_counter() - t0) * 1000)}}


def aisle_pages(found: list[dict]) -> list[dict]:
    from . import display

    money = display._money
    if not found:
        return [display.error("No items found", ["Step back so the shelf fits", "avoid glare"])]
    good = [f for f in found if f["deal"]["verdict"] in ("BUY", "MAYBE", "CHECK") and f["deal"].get("est_resale")]
    lines = []
    for f in good[:5]:
        it, d = f["item"], f["deal"]
        name = (" ".join(x for x in (it.get("brand"), it.get("model")) if x) or it["what"])[:16]
        val = f"+{money(d['profit'])}" if d.get("profit") is not None else f"~{money(d['est_resale'])}"
        lines.append(f"{f['where']}: {name} {val}")
    p1 = {"layout": "scan_result", "headline": f"{len(found)} items · {len(good)} worth a look", "subhead": "Best first",
          "lines": lines or ["Nothing above fees here"], "verdict": None, "accent": "green" if good else "blue", "footer": None}
    rest = [display.message("Everything", [f"{f['where']}: {(f['item'].get('brand') or f['item']['what'])[:14]} "
                                           f"{f['deal']['verdict']} {money(f['deal'].get('est_resale'))}" for f in found[i:i + 6]])
            for i in range(0, len(found), 6)]
    pages = [p1] + rest
    for i, p in enumerate(pages):
        p["footer"] = f"{i + 1}/{len(pages)} · say 'scan item' up close to list"
    return pages
