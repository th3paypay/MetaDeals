"""Market prices from real sources. Never invents numbers: a source without data is reported as unavailable."""

import time

import httpx

from ..config import get_settings
from . import catalog, ebay, http, tcgcsv

_fx_cache: dict[str, tuple[float, float, str]] = {}  # ccy -> (rate_to_usd, fetched_at, date)


async def fx_to_usd(ccy: str) -> tuple[float | None, str | None]:
    ccy = ccy.upper()
    if ccy == "USD":
        return 1.0, None
    hit = _fx_cache.get(ccy)
    if hit and time.time() - hit[1] < 6 * 3600:
        return hit[0], hit[2]
    try:
        r = await http.client().get(f"{get_settings().fx_base}/latest", params={"base": ccy, "symbols": "USD"}, timeout=8)
        r.raise_for_status()
        data = r.json()
        rate = float(data["rates"]["USD"])
    except (httpx.HTTPError, KeyError, ValueError):
        return None, None
    _fx_cache[ccy] = (rate, time.time(), data.get("date"))
    return rate, data.get("date")


TCGPLAYER_FIELDS = {"marketPrice": "market", "lowPrice": "low", "midPrice": "mid", "directLowPrice": "direct_low"}
CARDMARKET_FIELDS = {
    "trend": "trend",
    "avg": "average_sale",
    "avg30": "average_sale_30d",
    "avg7": "average_sale_7d",
    "low": "lowest_listing",
}


def variant_key_preferences(variant: str | None, first_edition: bool = False) -> list[str]:
    v = (variant or "").lower()
    prefs: list[str] = []
    if first_edition:
        prefs += ["1st-edition-holofoil", "1st-edition", "1stEditionHolofoil", "1stEditionNormal"]
    if "reverse" in v:
        prefs += ["reverse-holofoil", "reverseHolofoil"]
    elif "holo" in v or "full" in v:
        prefs += ["holofoil", "unlimited-holofoil", "unlimitedHolofoil"]
    elif v in ("normal", "none", "non-holo"):
        prefs += ["normal", "unlimited", "unlimitedNormal"]
    return prefs + ["holofoil", "normal", "reverse-holofoil"]


def shadowless_printings(card: dict) -> list[dict]:
    """TCGplayer's Base Set (Shadowless) products for this card number and name, e.g. "Pikachu" and "Pikachu Red
    Cheeks" (which tells them apart is a question about the photo, see pipeline.pick_printing)."""
    summ = catalog.card_summary(card)
    left, _ = tcgcsv.num_key(str(summ.get("number") or ""))
    name = tcgcsv.norm(summ.get("name"))
    idx = tcgcsv._load() or {"by_num": {}}
    return [e for e in idx["by_num"].get(left, []) if "shadowless" in e["group"].lower() and tcgcsv.norm(e["name"]).startswith(name)]


def shadowless_price(card: dict, first_edition: bool, printing: str | None = None) -> tuple[list[dict], float | None, str | None]:
    """A Base Set card read as Shadowless: TCGplayer prices it as its own set ("Base Set (Shadowless)"), often several
    times the unlimited printing. [printing]: the product name when the photo told look-alike printings apart.
    Returns (price points, reference, basis), or ([], None, None) when not listed."""
    options = shadowless_printings(card)
    hit = next((e for e in options if e["name"] == printing), None) or \
        min(options, key=lambda e: len(e["name"]), default=None)  # the plain printing unless the photo said otherwise
    if not hit:
        return [], None, None
    points = tcgcsv.price_points(hit, (tcgcsv._load() or {}).get("built_at"))
    want = ("1st-edition", "1st-edition-holofoil") if first_edition else ("unlimited", "unlimited-holofoil", "normal", "holofoil")
    for row in hit["prices"]:
        if row["v"] in want and row.get("market"):
            return points, float(row["market"]), f"TCGplayer market, Base Set (Shadowless) {hit['name']} {row['v']}"
    return points, None, None


async def market_prices(catalog_id: str, variant: str | None = None, first_edition: bool = False,
                        ebay_asks: bool = True, shadowless: bool = False, printing: str | None = None) -> dict:
    """Returns {"sources": [PricePoint...], "reference_price_usd", "reference_basis", "unavailable": [...]}."""
    s = get_settings()
    sources: list[dict] = []
    unavailable: list[dict] = []

    import asyncio

    card = await catalog.get_card(catalog_id, fresh=True)
    if not card:
        return {"sources": [], "reference_price_usd": None, "reference_basis": None,
                "unavailable": [{"source": "tcgdex", "reason": f"card {catalog_id} not found"}]}
    pricing = card.get("pricing") or {}
    offline = card.get("_offline")
    if offline:
        unavailable.append({"source": "TCGdex", "reason": f"catalog unreachable; using {offline['source']}"
                                                        + (f" from {offline['saved_at']}" if offline.get("saved_at") else "")})
    async def no_asks():
        return {"available": False, "reason": "eBay asks skipped for this request (identification benchmark)"}
    # eBay asks run while we parse prices (benchmarks that only measure identification skip them to save quota)
    asks_task = asyncio.create_task(ebay.market_asks(catalog.card_summary(card)) if ebay_asks else no_asks())

    tp = pricing.get("tcgplayer") or {}
    tp_variants = {k: v for k, v in tp.items() if isinstance(v, dict)}
    for vkey, fields in tp_variants.items():
        for f, label in TCGPLAYER_FIELDS.items():
            val = fields.get(f)
            if isinstance(val, (int, float)) and val > 0:
                sources.append({
                    "source": "TCGplayer (via TCGdex)", "currency": tp.get("unit", "USD"), "price": float(val),
                    "price_type": label, "variant": vkey, "updated_at": tp.get("updated"),
                    "url": f"https://www.tcgplayer.com/product/{fields['productId']}" if fields.get("productId") else None,
                    "price_usd": float(val), "is_fixture": False,
                })
    tcgcsv_hit = None
    if not tp_variants:
        # TCGdex has no TCGplayer price (or is down): TCGplayer's own daily dump via TCGCSV, matched by number + name
        tcgcsv.ensure_fresh()
        tcgcsv_hit = tcgcsv.match(catalog.card_summary(card))
        if tcgcsv_hit:
            sources += tcgcsv.price_points(tcgcsv_hit, (tcgcsv._load() or {}).get("built_at"))
        else:
            unavailable.append({"source": "TCGplayer", "reason": "no TCGplayer price for this card (TCGdex or TCGCSV)"})

    cm = pricing.get("cardmarket") or {}
    if cm:
        rate, fx_date = await fx_to_usd(cm.get("unit", "EUR"))
        for base_key, label in CARDMARKET_FIELDS.items():
            for suffix, vlabel in (("", "normal"), ("-holo", "foil/reverse")):
                val = cm.get(base_key + suffix)
                if isinstance(val, (int, float)) and val > 0:
                    sources.append({
                        "source": "Cardmarket (via TCGdex)", "currency": cm.get("unit", "EUR"), "price": float(val),
                        "price_type": label, "variant": vlabel, "updated_at": cm.get("updated"),
                        "url": f"https://www.cardmarket.com/en/Pokemon/Products?idProduct={cm['idProduct']}" if cm.get("idProduct") else None,
                        "price_usd": round(float(val) * rate, 2) if rate else None, "is_fixture": False,
                    })
        if rate is None:
            unavailable.append({"source": "FX (frankfurter.dev)", "reason": "EUR->USD rate unavailable; Cardmarket prices shown in EUR only"})
    else:
        unavailable.append({"source": "Cardmarket (via TCGdex)", "reason": "no Cardmarket price for this card"})

    if s.pricecharting_token:
        sources += await pricecharting_prices(card)
    else:
        unavailable.append({"source": "PriceCharting", "reason": "PRICECHARTING_TOKEN not set (paid API)"})

    ref, basis = choose_reference(sources, variant, first_edition)
    if shadowless and str(card.get("set", {}).get("id") or catalog_id).startswith("base1"):
        tcgcsv.ensure_fresh()
        s_points, s_ref, s_basis = shadowless_price(card, first_edition, printing)
        if s_ref:
            sources = s_points + sources
            ref, basis = s_ref, s_basis
        else:
            unavailable.append({"source": "TCGplayer", "reason": "read as Shadowless, but no Shadowless price listed; "
                                                                 "showing the unlimited printing"})

    # eBay live asks for this exact card: you can't resell above what buyers can pay right now.
    asks = await asks_task
    if asks.get("available"):
        for label, key in (("ask_floor", "floor"), ("ask_p25", "p25"), ("ask_median", "median")):
            sources.append({"source": "eBay live asks (Browse API)", "currency": "USD", "price": asks[key], "price_type": label,
                            "variant": f"ungraded, n={asks['n']}, incl. shipping", "updated_at": None, "url": None,
                            "price_usd": asks[key], "is_fixture": False})
        if ref and asks["n"] >= 3 and asks["median"] < 0.4 * ref:
            asks["suspect"] = True  # far below the catalog: probably reprints/other printings mixed in; don't trust
            unavailable.append({"source": "eBay live asks", "reason": f"median ask ${asks['median']:,.2f} is far below the catalog "
                                f"price; likely a different printing, not used"})
        elif ref and asks["n"] >= 3 and asks["median"] < ref:
            basis = f"{basis}; capped at eBay median ask ${asks['median']:,.2f} ({asks['n']} ungraded listings)"
            ref = asks["median"]
        elif not ref and asks["n"] >= 3:
            ref, basis = asks["median"], f"eBay median ask of {asks['n']} ungraded listings (no catalog price)"
    else:
        unavailable.append({"source": "eBay live asks", "reason": asks.get("reason")})
    if offline and basis:
        basis += f" [catalog offline: {offline['source']}" + (f", saved {offline['saved_at']}]" if offline.get("saved_at") else "]")
    # With TCGplayer's own prices (via TCGCSV) the price is verified even while TCGdex is down.
    priced_offline = bool(offline) and not (tcgcsv_hit and ref and basis.startswith("TCGplayer"))
    return {"sources": sources, "reference_price_usd": ref, "reference_basis": basis, "unavailable": unavailable, "ebay_asks": asks,
            "offline": priced_offline, "catalog_offline": bool(offline)}


def choose_reference(sources: list[dict], variant: str | None, first_edition: bool = False) -> tuple[float | None, str | None]:
    """Pick one USD reference price for offer maths: TCGplayer market for the matching variant first."""
    tp_market = {p["variant"]: p for p in sources if p["source"].startswith("TCGplayer") and p["price_type"] == "market"}
    for key in variant_key_preferences(variant, first_edition):
        if key in tp_market:
            p = tp_market[key]
            return p["price_usd"], f"TCGplayer market price ({key}), updated {p['updated_at']}"
    if tp_market:
        key, p = next(iter(tp_market.items()))
        return p["price_usd"], f"TCGplayer market price ({key}; variant not confirmed), updated {p['updated_at']}"
    want_foil = bool(variant and ("reverse" in variant.lower()))
    for p in sources:
        if p["source"].startswith("Cardmarket") and p["price_type"] == "trend" and p["price_usd"]:
            if (p["variant"] != "normal") == want_foil:
                return p["price_usd"], f"Cardmarket trend ({p['variant']}) converted EUR->USD, updated {p['updated_at']}"
    for p in sources:
        if p["source"] == "PriceCharting" and p["price_type"] == "ungraded" and p["price_usd"]:
            return p["price_usd"], "PriceCharting ungraded price"
    return None, None


async def pricecharting_prices(card: dict) -> list[dict]:
    """PriceCharting API (requires a paid token). Prices are returned in pennies."""
    token = get_settings().pricecharting_token
    s = card.get("set") or {}
    q = f"pokemon {s.get('name', '')} {card.get('name', '')} {card.get('localId', '')}"
    try:
        r = await http.client().get("https://www.pricecharting.com/api/products", params={"t": token, "q": q}, timeout=10)
        r.raise_for_status()
        products = r.json().get("products") or []
        if not products:
            return []
        pid = products[0]["id"]
        r = await http.client().get("https://www.pricecharting.com/api/product", params={"t": token, "id": pid}, timeout=10)
        r.raise_for_status()
        prod = r.json()
    except (httpx.HTTPError, KeyError, ValueError):
        return []
    out = []
    for field, label in (("loose-price", "ungraded"), ("graded-price", "graded_9"), ("manual-only-price", "psa_10")):
        cents = prod.get(field)
        if isinstance(cents, (int, float)) and cents > 0:
            out.append({
                "source": "PriceCharting", "currency": "USD", "price": cents / 100, "price_type": label,
                "variant": prod.get("product-name"), "updated_at": None,
                "url": f"https://www.pricecharting.com/offers?product={pid}", "price_usd": cents / 100, "is_fixture": False,
            })
    return out
