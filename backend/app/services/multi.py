"""Many cards in one photo: a binder page or a table at a card show.

Cards are found with OpenCV (plus the local model's multi-box grounding for overlapping/rotated cards on tables),
identified by image against the whole catalog with geometric verification, priced in parallel, and laid out
by row/column so the glasses can say where the valuable ones are. No per-card language-model call.
"""

import asyncio
import io
import logging
import time
from datetime import datetime, timezone

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Scan
from . import catalog, display, glance, local_llm, matcher, pricing
from .pipeline import RERANK_STRONG, image_dir, prepare_image

log = logging.getLogger(__name__)
MULTI_STRONG = 90  # small cards in a binder/table photo give fewer matches than a close-up (calibrated on eval/multi)


async def _model_boxes(photo: bytes) -> list[list[float]]:
    """Qwen3-VL grounding of every whole card (0-1000 normalised). Compact output keeps it to ~3 s for a page."""
    if not await local_llm.available():
        return []
    try:
        msg, _ = await local_llm.chat([{"role": "user", "content": [local_llm._image_part(photo), {"type": "text", "text":
            "Locate every trading card. Reply with only a JSON array of boxes [[x1,y1,x2,y2],...] in 0-1000 normalized "
            "coordinates, one box per whole card."}]}], max_tokens=500)
    except Exception:
        return []
    return local_llm.parse_boxes(msg.get("content") or "")


def _inside(pt, quad) -> bool:
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    return min(xs) <= pt[0] <= max(xs) and min(ys) <= pt[1] <= max(ys)


def _area(quad) -> float:
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


async def _detect(photo: bytes) -> list[dict]:
    """The vision model says where each whole card is; OpenCV then finds the exact outline inside each box.
    OpenCV's own detections only fill gaps, and only when they're full card-sized (not an artwork window)."""
    cv_cards, boxes = await asyncio.gather(matcher.detect_all(photo), _model_boxes(photo))
    W, H = Image.open(io.BytesIO(photo)).size
    px = [[b[0] / 1000 * W, b[1] / 1000 * H, b[2] / 1000 * W, b[3] / 1000 * H] for b in boxes]
    px = [b for b in px if b[2] - b[0] > 25 and b[3] - b[1] > 35 and (b[2] - b[0]) * (b[3] - b[1]) < 0.7 * W * H]
    cards = await matcher.refine_boxes(photo, px) if px else []
    if cards:
        med = sorted(_area(c["quad"]) for c in cards)[len(cards) // 2]
        for c in cv_cards:
            centre = (sum(p[0] for p in c["quad"]) / 4, sum(p[1] for p in c["quad"]) / 4)
            if not any(_inside(centre, k["quad"]) for k in cards) and _area(c["quad"]) > 0.6 * med:
                cards.append({**c, "via": "opencv"})
        return cards
    # no vision model: OpenCV alone, dropping small inner rectangles (artwork windows, attack boxes)
    if cv_cards:
        med = sorted(_area(c["quad"]) for c in cv_cards)[len(cv_cards) // 2]
        cv_cards = [c for c in cv_cards if _area(c["quad"]) > 0.55 * med]
    return [{**c, "via": "opencv"} for c in cv_cards]


def _layout(cards: list[dict]) -> None:
    """Row/column labels from card centres (rows = cards whose centres are within half a card height)."""
    for c in cards:
        xs, ys = [p[0] for p in c["quad"]], [p[1] for p in c["quad"]]
        c["_cx"], c["_cy"], c["_h"] = sum(xs) / 4, sum(ys) / 4, max(ys) - min(ys)
    rows: list[list[dict]] = []
    for c in sorted(cards, key=lambda c: c["_cy"]):
        if rows and abs(c["_cy"] - sum(x["_cy"] for x in rows[-1]) / len(rows[-1])) < 0.5 * c["_h"]:
            rows[-1].append(c)
        else:
            rows.append([c])
    for r, row in enumerate(rows, 1):
        for col, c in enumerate(sorted(row, key=lambda c: c["_cx"]), 1):
            c["position"] = {"row": r, "col": col, "label": f"R{r}C{col}"}


async def _identify(card: dict, cands: list[dict]) -> None:
    if not cands:
        card.update({"catalog_id": None, "confidence": 0.0})
        return
    inl = await matcher.rerank(card["jpeg"], [c["catalog_id"] for c in cands[:6]])
    order = sorted(inl.items(), key=lambda kv: -kv[1]) if inl else []
    top = cands[0]
    margin = cands[0]["sim"] - (cands[1]["sim"] if len(cands) > 1 else 0)
    conf = 0.85 if margin >= 0.05 else 0.7 if margin >= 0.02 else 0.5
    if top["sim"] < 0.8:
        conf = min(conf, 0.5)
    if order:
        best, b_in = order[0]
        second = order[1][1] if len(order) > 1 else 0
        if b_in >= MULTI_STRONG and b_in >= 1.5 * max(second, 1):
            top = next(c for c in cands if c["catalog_id"] == best)
            conf = max(conf, 0.92 if b_in >= RERANK_STRONG else 0.85)
        elif b_in < 40:
            conf = min(conf, 0.6)
        card["inliers"] = dict(order[:3])
    twin = next((c for c in cands if c["catalog_id"] != top["catalog_id"] and matcher._norm(c["name"]) == matcher._norm(top["name"])
                 and abs(c["sim"] - top["sim"]) < 0.03), None)
    if twin:
        # a same-name printing that looks just as close is a reprint with the same art (Base Set Venusaur 15/102 vs
        # Base Set 2 15/130: real PSA photos, Dec 3, called confidently wrong); the picture can't decide, so the
        # second look reads the card
        conf = min(conf, 0.75)
    card.update({"catalog_id": top["catalog_id"], "name": top["name"], "number": top["number"],
                 "sim": top["sim"], "confidence": round(conf, 2), "alternatives": [c["catalog_id"] for c in cands[1:4]]})


SECOND_LOOK_MAX = 6  # a whole binder page of unsure cards would take too long; the least sure go first


async def _second_look(card: dict, sem: asyncio.Semaphore) -> None:
    """An unsure card gets read like a single scan: the model reads its name, HP and attacks off the crop, and the
    single-card matcher (name-filtered image match, catalog attack/HP check, geometric tie-break) picks the printing.
    The picture-only match stays unless the second look is more confident."""
    from . import pipeline, vision

    async with sem:
        try:
            flat, _ = await local_llm.vision_json(card["jpeg"], vision.FLAT_PROMPT, vision.CARD_SCHEMA, one_line=True)
            read = vision._to_read(flat, "local:second-look")
            if not read.get("name") or not read.get("is_pokemon_card", True):
                return
            ranked, _, conf = await pipeline.identify(read, None, [], card["jpeg"], None)
        except Exception as e:
            log.warning("second look failed: %s", e)
            return
    if ranked and conf > card.get("confidence", 0):
        top = ranked[0]
        card.update({"catalog_id": top["catalog_id"], "name": top.get("name") or read["name"], "number": top.get("number"),
                     "confidence": round(conf, 2), "second_look": True,
                     "alternatives": [c["catalog_id"] for c in ranked[1:4]]})


async def run_multi(db: AsyncSession, *, image: bytes, token_id: str | None, session_id: str | None,
                    source: str = "simulator", ebay_asks: bool = True) -> dict:
    t0 = time.perf_counter()
    timings: dict[str, int] = {}
    photo = prepare_image(image, max_side=2048)
    scan = Scan(session_id=session_id, token_id=token_id, source=source, status="pending")
    db.add(scan)
    await db.flush()
    path = image_dir() / f"{scan.id}.jpg"
    path.write_bytes(photo)
    scan.image_path = str(path)

    s = time.perf_counter()
    cards = await _detect(photo)
    timings["detect"] = int((time.perf_counter() - s) * 1000)
    s = time.perf_counter()
    cands = await matcher.search_many([c["jpeg"] for c in cards])
    sem = asyncio.Semaphore(4)

    async def ident(c, cd):
        async with sem:
            await _identify(c, cd)

    await asyncio.gather(*(ident(c, cd) for c, cd in zip(cards, cands)))
    timings["identify"] = int((time.perf_counter() - s) * 1000)
    s = time.perf_counter()
    unsure_cards = sorted((c for c in cards if c.get("confidence", 0) < 0.8), key=lambda c: c.get("confidence", 0))
    await asyncio.gather(*(_second_look(c, sem) for c in unsure_cards[:SECOND_LOOK_MAX]))
    timings["second_look"] = int((time.perf_counter() - s) * 1000)
    _layout(cards)

    s = time.perf_counter()

    async def price(c):
        if not c.get("catalog_id") or c["confidence"] < 0.6:
            return
        async with sem:
            try:
                info = await catalog.get_card(c["catalog_id"])
                m = await pricing.market_prices(c["catalog_id"], ebay_asks=ebay_asks)
            except catalog.CatalogError:
                return
        c["set_name"] = ((info or {}).get("set") or {}).get("name")
        c["set_total"] = (((info or {}).get("set") or {}).get("cardCount") or {}).get("official")
        c["reference_price_usd"] = m["reference_price_usd"]
        c["reference_basis"] = m["reference_basis"]
        a = m.get("ebay_asks") or {}
        if a.get("available") and not a.get("suspect"):
            c["ebay_asks"] = {k: a[k] for k in ("n", "floor", "median")}

    await asyncio.gather(*(price(c) for c in cards))
    timings["pricing"] = int((time.perf_counter() - s) * 1000)

    out_cards = []
    for c in cards:
        out_cards.append({
            "position": c["position"], "detected_by": c["via"], "confidence": c["confidence"],
            "card": {"catalog_id": c["catalog_id"], "name": c.get("name"), "number": c.get("number"),
                     "set_name": c.get("set_name"), "set_total": c.get("set_total")} if c.get("catalog_id") else None,
            "reference_price_usd": c.get("reference_price_usd"), "reference_basis": c.get("reference_basis"),
            "ebay_asks": c.get("ebay_asks"), "alternatives": c.get("alternatives", []), "inliers": c.get("inliers"),
        })
    priced = [c for c in out_cards if c["reference_price_usd"]]
    priced.sort(key=lambda c: -c["reference_price_usd"])
    total = round(sum(c["reference_price_usd"] for c in priced), 2)
    unsure = [c for c in out_cards if c["confidence"] < 0.8]
    timings["total"] = int((time.perf_counter() - t0) * 1000)

    pages = _pages(out_cards, priced, total, unsure)
    result = {
        "id": scan.id, "kind": "multi", "created_at": datetime.now(timezone.utc).isoformat(), "session_id": session_id,
        "status": "complete" if out_cards else "failed", "count": len(out_cards), "total_value_usd": total,
        "cards": sorted(out_cards, key=lambda c: (c["position"]["row"], c["position"]["col"])),
        "display": pages[0], "display_pages": pages, "glance_pages": glance.multi(out_cards, priced, total),
        "spoken": f"{len(out_cards)} cards, about {glance._money0(total)} in all." if out_cards else "I couldn't find any cards.",
        "timings_ms": timings,
        "errors": [] if out_cards else ["No cards found; get the whole page or table in frame, avoid strong glare."],
        "image_url": f"/api/v1/scans/{scan.id}/image",
    }
    scan.status = result["status"]
    scan.card_name = f"{len(out_cards)} cards"
    scan.reference_price_usd = total
    scan.verdict = None
    scan.duration_ms = timings["total"]
    scan.result = result
    await db.commit()
    return result


def _pages(cards, priced, total, unsure) -> list[dict]:
    if not cards:
        return [display.error("No cards found", ["Fit the page or table in view", "avoid strong glare"])]
    money = display._money
    top = [f"{c['position']['label']} {c['card']['name'][:16]} {money(c['reference_price_usd'])}" + ("?" if c["confidence"] < 0.8 else "")
           for c in priced[:5]]
    p1 = {"layout": "scan_result", "headline": f"{len(cards)} cards · {money(total)}", "subhead": "Most valuable first",
          "lines": top or ["No prices found"], "verdict": None, "accent": "blue",
          "footer": f"{len(unsure)} unsure (?): look closer to confirm" if unsure else None}
    pages = [p1]
    rest = priced[5:]
    for i in range(0, len(rest), 6):
        pages.append(display.message("More cards", [f"{c['position']['label']} {c['card']['name'][:16]} {money(c['reference_price_usd'])}"
                                                    for c in rest[i:i + 6]]))
    if unsure:
        pages.append(display.message("Unsure", [f"{c['position']['label']} {(c['card'] or {}).get('name', '?')[:18]}?" for c in unsure[:6]], "amber"))
    n = len(pages)
    for i, p in enumerate(pages):
        p["footer"] = f"{i + 1}/{n}" + (f" · {p['footer']}" if p.get("footer") else "")
    return pages
