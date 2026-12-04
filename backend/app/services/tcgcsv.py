"""TCGplayer prices from TCGCSV (tcgcsv.com): free, no key, a daily dump of TCGplayer's own catalog and prices.

Once a day (TCGCSV updates around 20:00 UTC) we fetch the Pokémon groups (sets) and each group's products and prices
(~450 small requests, 4 at a time, as TCGCSV asks: be polite) into one local index keyed by collector number. A card is
then matched by number + name, with the set code / set name / printed total breaking ties. This keeps real TCGplayer
market prices available even when TCGdex is down. Prices are TCGplayer's; nothing is estimated here.
"""

import asyncio
import json
import logging
import re
import time
from pathlib import Path

import httpx

from ..config import get_settings
from . import http

log = logging.getLogger(__name__)
BASE = "https://tcgcsv.com/tcgplayer/3"  # category 3 = Pokémon (English)
UA = {"User-Agent": "CardScout/1.0 (personal price lookups; one pass per day)"}
MAX_AGE_S = 24 * 3600
SUBTYPES = {"normal": "normal", "holofoil": "holofoil", "reverse holofoil": "reverse-holofoil",
            "1st edition holofoil": "1st-edition-holofoil", "1st edition normal": "1st-edition",
            "unlimited holofoil": "unlimited-holofoil", "unlimited normal": "unlimited",
            # Base Set (Shadowless) lists its non-holo cards by printing alone; without these the whole set but the
            # 15 holos was dropped (a shadowless Pikachu priced as the $7 unlimited one; Dec 2)
            "unlimited": "unlimited", "1st edition": "1st-edition"}
_index: dict | None = None
_refreshing: asyncio.Task | None = None


def _path() -> Path:
    p = Path(get_settings().data_dir) / "cache" / "tcgcsv"
    p.mkdir(parents=True, exist_ok=True)
    return p / "index.json"


def norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace("&", "and").replace("é", "e"))


def set_code(s: str | None) -> str:
    """'SWSH07' / 'swsh7' / 'SV03.5' / 'sv03.5' -> 'swsh7' / 'sv35': comparable set codes."""
    return re.sub(r"(?<=[a-z])0+(?=\d)", "", norm(s))


def num_key(n: str | None) -> tuple[str, str | None]:
    """'215/203' -> ('215', '203'); '025' -> ('25', None); 'TG05/TG30' -> ('TG5', 'TG30')."""
    left, _, total = (n or "").upper().replace(" ", "").partition("/")
    left = re.sub(r"(?<=[A-Z])0+(?=\d)|^0+(?=\d)", "", left)
    return left, (total.lstrip("0") or None) if total else None


def build_index(groups: list[dict], products: dict[int, list[dict]], prices: dict[int, list[dict]]) -> dict:
    """{number: [entry]} with entry = product + set + one price row per printing (subType)."""
    by_num: dict[str, list[dict]] = {}
    for g in groups:
        gid, gname = g["groupId"], g["name"]
        code, _, sname = gname.partition(":") if ":" in gname else ("", "", gname)
        pr: dict[int, list[dict]] = {}
        for p in prices.get(gid, []):
            pr.setdefault(p["productId"], []).append(p)
        for prod in products.get(gid, []):
            ext = {e["name"]: e["value"] for e in prod.get("extendedData") or []}
            if not ext.get("Number"):
                continue  # sealed product, not a card
            left, total = num_key(ext["Number"])
            rows = []
            for p in pr.get(prod["productId"], []):
                sub = SUBTYPES.get((p.get("subTypeName") or "").lower())
                if sub and (p.get("marketPrice") or p.get("lowPrice") or p.get("midPrice")):
                    rows.append({"v": sub, "market": p.get("marketPrice"), "low": p.get("lowPrice"), "mid": p.get("midPrice"),
                                 "high": p.get("highPrice")})
            if rows:
                by_num.setdefault(left, []).append({
                    "pid": prod["productId"], "name": prod.get("cleanName") or prod.get("name"), "total": total,
                    "group": gname, "code": set_code(code), "set": norm(sname), "rarity": ext.get("Rarity"),
                    "url": prod.get("url"), "prices": rows})
    return {"built_at": time.time(), "groups": len(groups), "cards": sum(len(v) for v in by_num.values()), "by_num": by_num}


async def _get(path: str) -> list[dict]:
    r = await http.client().get(f"{BASE}/{path}", headers=UA, timeout=30)
    r.raise_for_status()
    return r.json().get("results") or []


async def refresh() -> dict:
    """Download today's dump and save the index. ~1-2 minutes."""
    t0 = time.time()
    groups = await _get("groups")
    sem = asyncio.Semaphore(4)
    products: dict[int, list[dict]] = {}
    prices: dict[int, list[dict]] = {}

    async def one(g):
        async with sem:
            try:
                products[g["groupId"]] = await _get(f"{g['groupId']}/products")
                prices[g["groupId"]] = await _get(f"{g['groupId']}/prices")
            except (httpx.HTTPError, ValueError) as e:
                log.warning("tcgcsv group %s failed: %s", g["groupId"], e)

    await asyncio.gather(*(one(g) for g in groups))
    idx = build_index(groups, products, prices)
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(idx))
    tmp.replace(_path())
    global _index
    _index = idx
    log.info("TCGCSV index: %d cards from %d sets in %.0fs", idx["cards"], idx["groups"], time.time() - t0)
    return idx


def _load() -> dict | None:
    global _index
    if _index is None and _path().is_file():
        try:
            _index = json.loads(_path().read_text())
        except ValueError:
            _index = None
    return _index


def ensure_fresh() -> None:
    """Start a background refresh when the index is missing or a day old (never blocks a scan)."""
    global _refreshing
    if not get_settings().tcgcsv_enabled:
        return
    idx = _load()
    if idx and time.time() - idx.get("built_at", 0) < MAX_AGE_S:
        return
    if _refreshing is None or _refreshing.done():
        _refreshing = asyncio.create_task(refresh())


def match(card: dict, idx: dict | None = None) -> dict | None:
    """Best TCGCSV entry for a card summary {name, number, set_id, set_name, set_total}, or None if not sure."""
    idx = idx or _load()
    if not idx or not card.get("number") or not card.get("name"):
        return None
    left, total = num_key(str(card["number"]))
    want_total = num_key(f"x/{card.get('set_total')}")[1] if card.get("set_total") else total
    name = norm(card["name"])
    best, best_score = None, -1.0
    for e in idx["by_num"].get(left, []):
        en = norm(e["name"])
        if not (en == name or en.startswith(name)):
            continue  # a different card with the same number
        score = 2.0 if en == name else 1.0
        if card.get("set_id") and e["code"] and set_code(card["set_id"]) == e["code"]:
            score += 3
        if card.get("set_name") and e["set"] and (norm(card["set_name"]) == e["set"] or norm(card["set_name"]) in e["set"]):
            score += 3
        if want_total and e["total"] and e["total"] == want_total:
            score += 2
        if score > best_score:
            best, best_score = e, score
    # name-only matches are ambiguous (the same card is reprinted across sets): need set or total evidence
    return best if best is not None and best_score >= 3 else None


def price_points(e: dict, updated: float | None) -> list[dict]:
    when = time.strftime("%Y-%m-%d", time.gmtime(updated)) if updated else None
    out = []
    for row in e["prices"]:
        for field, label in (("market", "market"), ("low", "low"), ("mid", "mid")):
            val = row.get(field)
            if isinstance(val, (int, float)) and val > 0:
                out.append({"source": "TCGplayer (via TCGCSV)", "currency": "USD", "price": float(val), "price_type": label,
                            "variant": row["v"], "updated_at": when, "url": e.get("url"), "price_usd": float(val),
                            "is_fixture": False})
    return out
