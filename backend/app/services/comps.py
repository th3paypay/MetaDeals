"""Comparable sales.

Individual sold listings only come from eBay's Marketplace Insights API, which eBay restricts to approved
applications. Without it we return (a) Cardmarket's published average *sale* prices, labelled as aggregates,
and (b) active eBay listings via the Browse API when eBay keys exist, labelled as asks, not sales.
"""

import base64
import time

import httpx

from ..config import get_settings
from . import ebay, http

EBAY_TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
EBAY_INSIGHTS_URL = "https://api.ebay.com/buy/marketplace_insights/v1_beta/item_sales/search"
EBAY_BROWSE_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
EBAY_CCG_CATEGORY = "183454"  # CCG Individual Cards
SCOPE_BASE = "https://api.ebay.com/oauth/api_scope"
SCOPE_INSIGHTS = "https://api.ebay.com/oauth/api_scope/buy.marketplace.insights"

_tokens: dict[str, tuple[str, float]] = {}


def _ebay_keys() -> tuple[str, str] | None:
    s = get_settings()
    if s.ebay_client_id and s.ebay_client_secret:
        return s.ebay_client_id, s.ebay_client_secret
    sec = ebay.secrets()
    if sec and sec.get("app_id") and sec.get("cert_id"):
        return sec["app_id"], sec["cert_id"]
    return None


async def _ebay_token(scope: str) -> str | None:
    s = get_settings()
    keys = _ebay_keys()
    if not keys:
        return None
    hit = _tokens.get(scope)
    if hit and hit[1] > time.time() + 60:
        return hit[0]
    basic = base64.b64encode(f"{keys[0]}:{keys[1]}".encode()).decode()
    try:
        r = await http.client().post(
            EBAY_TOKEN_URL,
            headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
            data={"grant_type": "client_credentials", "scope": scope},
        )
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    _tokens[scope] = (data["access_token"], time.time() + int(data.get("expires_in", 7200)))
    return data["access_token"]


def search_query(card: dict) -> str:
    parts = [card.get("name") or ""]
    if card.get("number"):
        total = card.get("set_total")
        parts.append(f"{card['number']}/{total}" if total else str(card["number"]))
    if card.get("set_name"):
        parts.append(card["set_name"])
    return " ".join(p for p in parts if p).strip()


async def ebay_sold(card: dict, limit: int = 12) -> tuple[list[dict], str | None]:
    s = get_settings()
    if not _ebay_keys():
        return [], "EBAY_CLIENT_ID/EBAY_CLIENT_SECRET not set"
    if not s.ebay_marketplace_insights:
        return [], "eBay sold prices are not in the public API (Marketplace Insights is restricted; set EBAY_MARKETPLACE_INSIGHTS=true if eBay approves it)"
    token = await _ebay_token(SCOPE_INSIGHTS)
    if not token:
        return [], "eBay OAuth failed for the Marketplace Insights scope"
    try:
        r = await http.client().get(
            EBAY_INSIGHTS_URL,
            params={"q": search_query(card), "category_ids": EBAY_CCG_CATEGORY, "limit": limit},
            headers={"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": s.ebay_marketplace},
        )
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        return [], f"eBay Marketplace Insights request failed: {e.__class__.__name__}"
    out = []
    for it in data.get("itemSales") or []:
        price = (it.get("lastSoldPrice") or {})
        if price.get("value") is None:
            continue
        out.append({
            "title": it.get("title", ""), "price": float(price["value"]), "currency": price.get("currency", "USD"),
            "sold_at": it.get("lastSoldDate"), "url": it.get("itemWebUrl"), "source": "eBay sold (Marketplace Insights)",
            "kind": "sold", "is_fixture": False,
        })
    return out, None


async def ebay_active(card: dict, limit: int = 8) -> tuple[list[dict], str | None]:
    s = get_settings()
    key = f"{search_query(card)}|{limit}"
    cached = ebay.cache_get("active", key)  # same 30-min cache as the other Browse calls: rescans cost no quota
    if cached is not None:
        return cached, None
    if not await ebay.browse_allowed():
        return [], "eBay quota low today: live listings paused to protect the API key"
    token = await _ebay_token(SCOPE_BASE)
    ebay.note_browse_call()
    if not token:
        return [], "EBAY_CLIENT_ID/EBAY_CLIENT_SECRET not set (needed for active eBay listings)"
    try:
        r = await http.client().get(
            EBAY_BROWSE_URL,
            params={"q": search_query(card), "category_ids": EBAY_CCG_CATEGORY, "limit": limit},
            headers={"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": s.ebay_marketplace},
        )
        r.raise_for_status()
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        return [], f"eBay Browse request failed: {e.__class__.__name__}"
    out = []
    for it in data.get("itemSummaries") or []:
        price = it.get("price") or {}
        if price.get("value") is None:
            continue
        out.append({
            "title": it.get("title", ""), "price": float(price["value"]), "currency": price.get("currency", "USD"),
            "sold_at": None, "url": it.get("itemWebUrl"), "source": "eBay active listing (Browse API)",
            "kind": "active_listing", "is_fixture": False,
        })
    ebay.cache_put("active", key, out)
    return out, None


def cardmarket_aggregates(market_sources: list[dict]) -> list[dict]:
    out = []
    labels = {"average_sale_7d": "7-day", "average_sale_30d": "30-day", "average_sale": "all-time"}
    for p in market_sources:
        if p["source"].startswith("Cardmarket") and p["price_type"] in labels:
            out.append({
                "title": f"Cardmarket average sale price, {labels[p['price_type']]} ({p['variant']})",
                "price": p["price"], "currency": p["currency"], "sold_at": p.get("updated_at"), "url": p.get("url"),
                "source": "Cardmarket (via TCGdex)", "kind": "aggregate_sold_average", "is_fixture": False,
            })
    return out


async def comparable_sales(card: dict, market_sources: list[dict], ebay_asks: dict | None = None) -> dict:
    sold, sold_reason = await ebay_sold(card)
    active, active_reason = ([], None)
    if ebay_asks and ebay_asks.get("available"):
        active = [{"title": i["title"], "price": i["price"], "currency": "USD", "sold_at": None, "url": i["url"],
                   "source": "eBay live ask (incl. shipping)", "kind": "active_listing", "is_fixture": False}
                  for i in ebay_asks["items"][:6]]
    elif not sold:
        active, active_reason = await ebay_active(card)
    aggregates = cardmarket_aggregates(market_sources)
    items = sold + aggregates + active
    reasons = [r for r in (sold_reason, active_reason) if r]
    if len(reasons) == 2 and "EBAY_CLIENT_ID" in reasons[0] and "EBAY_CLIENT_ID" in reasons[1]:
        reasons = ["eBay API keys not set (EBAY_CLIENT_ID/EBAY_CLIENT_SECRET)"]
    if sold:
        reason = None
    else:
        reason = "No individual sold listings: " + "; ".join(reasons) if reasons else "No individual sold listings found"
        if aggregates:
            reason += ". Showing Cardmarket aggregate sale averages instead."
    return {"available": bool(items), "reason": reason, "items": items}
