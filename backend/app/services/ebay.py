"""eBay client for your eBay store: Trading API (XML) + REST (Browse, Marketing).

Credentials come from a read-only secrets file mounted into the container (EBAY_SECRETS_FILE).
Short-lived OAuth access tokens are refreshed in memory and never written anywhere.
Nothing in this module decides *whether* to write: write calls are only reached from
listings.publish(), which enforces the APPROVE gate.
"""

import base64
import json
import logging
import math
import re
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import httpx

from ..config import get_settings
from . import http

log = logging.getLogger(__name__)

TRADING_URL = "https://api.ebay.com/ws/api.dll"
TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
BROWSE_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
MARKETING_URL = "https://api.ebay.com/sell/marketing/v1"
NS = "{urn:ebay:apis:eBLBaseComponents}"
COMPAT_LEVEL = "1371"

_secrets: dict | None = None
_tokens: dict[str, tuple[str, float]] = {}


class EbayError(Exception):
    def __init__(self, message: str, errors: list[dict] | None = None):
        super().__init__(message)
        self.errors = errors or []


def secrets() -> dict | None:
    """Load once; returns None when no secrets file is mounted."""
    global _secrets
    if _secrets is None:
        path = Path(get_settings().ebay_secrets_file)
        if not path.is_file():
            return None
        try:
            _secrets = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            log.error("eBay secrets file unreadable: %s", e.__class__.__name__)
            return None
    return _secrets


def configured() -> bool:
    s = secrets()
    return bool(s and s.get("app_id") and s.get("cert_id"))


def seller_configured() -> bool:
    s = secrets()
    return bool(configured() and s.get("user_token"))


# ---------------------------------------------------------------- OAuth (REST)

async def _token(kind: str) -> str:
    """kind='app' (client credentials, public data) or 'user' (refresh token, seller data)."""
    hit = _tokens.get(kind)
    if hit and hit[1] > time.time() + 300:
        return hit[0]
    s = secrets()
    if not s:
        raise EbayError("eBay secrets not configured")
    basic = base64.b64encode(f"{s['app_id']}:{s['cert_id']}".encode()).decode()
    if kind == "app":
        form = {"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"}
    else:
        form = {"grant_type": "refresh_token", "refresh_token": s["oauth_refresh_token"]}
        if s.get("oauth_scope"):
            form["scope"] = s["oauth_scope"]
    try:
        r = await http.client().post(TOKEN_URL, data=form, headers={"Authorization": f"Basic {basic}"})
    except httpx.HTTPError as e:
        raise EbayError(f"eBay OAuth request failed: {e.__class__.__name__}") from e
    if r.status_code != 200:
        raise EbayError(f"eBay OAuth ({kind}) failed: HTTP {r.status_code}")
    data = r.json()
    _tokens[kind] = (data["access_token"], time.time() + int(data.get("expires_in", 7200)))
    return data["access_token"]


async def browse_search(q: str, limit: int = 10, category_id: str = "183454") -> list[dict]:
    """Live asks (active listings). eBay's public APIs do not expose sold prices."""
    key = f"{q}|{limit}|{category_id}"
    cached = cache_get("browse", key)
    if cached is not None:
        return cached
    if not await browse_allowed():
        raise EbayError("eBay quota low today: live asks paused to protect the API key")
    tok = await _token("app")
    note_browse_call()
    r = await http.client().get(BROWSE_URL, params={"q": q, "category_ids": category_id, "limit": limit},
                                headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
    if r.status_code != 200:
        raise EbayError(f"Browse search failed: HTTP {r.status_code}")
    out = []
    for it in r.json().get("itemSummaries") or []:
        price = it.get("price") or {}
        if price.get("value") is None:
            continue
        out.append({"title": it.get("title", ""), "price": float(price["value"]), "currency": price.get("currency", "USD"),
                    "condition": it.get("condition"), "url": it.get("itemWebUrl"), "seller": (it.get("seller") or {}).get("username")})
    cache_put("browse", key, out)
    return out


async def campaign_status() -> dict:
    s = secrets() or {}
    cid = s.get("promo_campaign_id")
    if not cid:
        return {"id": None, "status": "NONE"}
    tok = await _token("user")
    r = await http.client().get(f"{MARKETING_URL}/ad_campaign/{cid}", headers={"Authorization": f"Bearer {tok}"})
    if r.status_code != 200:
        return {"id": cid, "status": f"HTTP {r.status_code}"}
    d = r.json()
    return {"id": cid, "name": d.get("campaignName"), "status": d.get("campaignStatus"),
            "model": (d.get("fundingStrategy") or {}).get("fundingModel")}


async def promote_listing(item_id: str, bid_percentage: float) -> dict:
    """WRITE. Only called from listings.publish() after APPROVE."""
    s = secrets() or {}
    tok = await _token("user")
    r = await http.client().post(
        f"{MARKETING_URL}/ad_campaign/{s['promo_campaign_id']}/ad",
        json={"listingId": item_id, "bidPercentage": f"{bid_percentage:.1f}"},
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
    )
    if r.status_code not in (200, 201):
        raise EbayError(f"Promoted Listings ad failed: HTTP {r.status_code}: {r.text[:200]}")
    return {"ok": True}


# ---------------------------------------------------------------- Trading API (XML)

def _xml(call: str, body: str) -> str:
    tok = escape((secrets() or {})["user_token"])
    return (f'<?xml version="1.0" encoding="utf-8"?><{call}Request xmlns="urn:ebay:apis:eBLBaseComponents">'
            f"<RequesterCredentials><eBayAuthToken>{tok}</eBayAuthToken></RequesterCredentials>"
            f"<ErrorLanguage>en_US</ErrorLanguage><WarningLevel>High</WarningLevel>{body}</{call}Request>")


def _headers(call: str) -> dict:
    s = secrets() or {}
    return {"X-EBAY-API-SITEID": "0", "X-EBAY-API-COMPATIBILITY-LEVEL": COMPAT_LEVEL, "X-EBAY-API-CALL-NAME": call,
            "X-EBAY-API-APP-NAME": s.get("app_id", ""), "X-EBAY-API-DEV-NAME": s.get("dev_id", ""),
            "X-EBAY-API-CERT-NAME": s.get("cert_id", "")}


def _parse(text: str) -> tuple[ET.Element, str, list[dict]]:
    root = ET.fromstring(text)
    ack = root.findtext(f"{NS}Ack") or "Failure"
    errors = [{"code": e.findtext(f"{NS}ErrorCode"), "severity": e.findtext(f"{NS}SeverityCode"),
               "short": e.findtext(f"{NS}ShortMessage"), "long": e.findtext(f"{NS}LongMessage")}
              for e in root.findall(f"{NS}Errors")]
    return root, ack, errors


async def trading(call: str, body: str = "") -> tuple[ET.Element, str, list[dict]]:
    if not seller_configured():
        raise EbayError("eBay seller token not configured")
    try:
        r = await http.client().post(TRADING_URL, content=_xml(call, body).encode(),
                                     headers={**_headers(call), "Content-Type": "text/xml"}, timeout=60)
    except httpx.HTTPError as e:
        raise EbayError(f"{call} request failed: {e.__class__.__name__}") from e
    root, ack, errors = _parse(r.text)
    if ack == "Failure":
        raise EbayError(f"{call} failed: " + "; ".join(f"{e['code']} {e['short']}" for e in errors), errors)
    return root, ack, errors


def _t(el: ET.Element | None, path: str) -> str | None:
    if el is None:
        return None
    return el.findtext("/".join(f"{NS}{p}" for p in path.split("/")))


async def account_summary() -> dict:
    root, _, _ = await trading("GetUser", "<DetailLevel>ReturnAll</DetailLevel>")
    u = root.find(f"{NS}User")
    return {"user_id": _t(u, "UserID"), "feedback_score": _t(u, "FeedbackScore"),
            "positive_percent": _t(u, "PositiveFeedbackPercent"), "top_rated": _t(u, "SellerInfo/TopRatedSeller")}


def _items(container: ET.Element | None) -> list[dict]:
    out = []
    if container is None:
        return out
    for it in container.iter(f"{NS}Item"):
        out.append({
            "item_id": _t(it, "ItemID"), "title": _t(it, "Title"),
            "price": float(_t(it, "SellingStatus/CurrentPrice") or _t(it, "StartPrice") or 0),
            "watchers": _t(it, "WatchCount"), "offers": _t(it, "SellingStatus/BestOfferCount"),
            "url": f"https://www.ebay.com/itm/{_t(it, 'ItemID')}",
        })
    return out


async def my_selling(active_limit: int = 10, sold_days: int = 30) -> dict:
    body = (f"<ActiveList><Include>true</Include><Sort>TimeLeft</Sort><Pagination><EntriesPerPage>{active_limit}</EntriesPerPage></Pagination></ActiveList>"
            f"<SoldList><Include>true</Include><DurationInDays>{sold_days}</DurationInDays><Pagination><EntriesPerPage>{active_limit}</EntriesPerPage></Pagination></SoldList>")
    root, _, _ = await trading("GetMyeBaySelling", body)
    active, sold = root.find(f"{NS}ActiveList"), root.find(f"{NS}SoldList")
    sold_items = []
    if sold is not None:
        for tx in sold.iter(f"{NS}OrderTransaction"):
            it = tx.find(f".//{NS}Item")
            if it is not None:
                sold_items.append({"item_id": _t(it, "ItemID"), "title": _t(it, "Title"),
                                   "price": float(_t(tx, "Transaction/TotalTransactionPrice") or _t(it, "SellingStatus/CurrentPrice") or 0)})
    return {"active_total": int(_t(active, "PaginationResult/TotalNumberOfEntries") or 0), "active": _items(active),
            "sold_total": int(_t(sold, "PaginationResult/TotalNumberOfEntries") or 0), "sold": sold_items, "sold_days": sold_days}


async def get_item(item_id: str) -> dict:
    root, _, _ = await trading("GetItem", f"<ItemID>{escape(item_id)}</ItemID>")
    it = root.find(f"{NS}Item")
    return {"item_id": _t(it, "ItemID"), "title": _t(it, "Title"), "status": _t(it, "SellingStatus/ListingStatus"),
            "price": float(_t(it, "SellingStatus/CurrentPrice") or 0), "quantity": _t(it, "Quantity"),
            "best_offer_floor": _t(it, "ListingDetails/MinimumBestOfferPrice"),
            "url": _t(it, "ListingDetails/ViewItemURL") or f"https://www.ebay.com/itm/{item_id}"}


async def best_offers() -> list[dict]:
    root, _, _ = await trading("GetBestOffers", "<BestOfferStatus>Active</BestOfferStatus><DetailLevel>ReturnAll</DetailLevel>")
    out = []
    for bo in root.iter(f"{NS}BestOffer"):
        out.append({"offer_id": _t(bo, "BestOfferID"), "price": float(_t(bo, "Price") or 0),
                    "buyer": _t(bo, "Buyer/UserID"), "expires": _t(bo, "ExpirationTime"), "status": _t(bo, "Status")})
    for it in root.iter(f"{NS}ItemBestOffers"):
        item = it.find(f"{NS}Item")
        for bo in it.iter(f"{NS}BestOffer"):
            for o in out:
                if o["offer_id"] == _t(bo, "BestOfferID"):
                    o["item_id"], o["title"] = _t(item, "ItemID"), _t(item, "Title")
    return out


async def upload_picture(jpeg: bytes, name: str) -> str:
    """WRITE (hosts the photo on eBay). Only called from listings.publish() after APPROVE."""
    call = "UploadSiteHostedPictures"
    body = f"<PictureName>{escape(name[:80])}</PictureName><PictureSet>Supersize</PictureSet>"
    boundary = "cs" + uuid.uuid4().hex
    payload = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"XML Payload\"\r\n"
               f"Content-Type: text/xml;charset=utf-8\r\n\r\n{_xml(call, body)}\r\n"
               f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"card.jpg\"\r\n"
               f"Content-Transfer-Encoding: binary\r\nContent-Type: image/jpeg\r\n\r\n").encode() + jpeg + f"\r\n--{boundary}--\r\n".encode()
    try:
        r = await http.client().post(TRADING_URL, content=payload, timeout=90,
                                     headers={**_headers(call), "Content-Type": f"multipart/form-data; boundary={boundary}"})
    except httpx.HTTPError as e:
        raise EbayError(f"picture upload failed: {e.__class__.__name__}") from e
    root, ack, errors = _parse(r.text)
    url = _t(root, "SiteHostedPictureDetails/FullURL")
    if ack == "Failure" or not url:
        raise EbayError("picture upload failed: " + "; ".join(f"{e['code']} {e['short']}" for e in errors), errors)
    return url


async def verify_add_item(item_xml: str) -> dict:
    """Dry run: eBay validates the listing and quotes fees; nothing is listed."""
    root, ack, errors = await trading("VerifyAddFixedPriceItem", item_xml)
    fees = {f.findtext(f"{NS}Name"): float(f.findtext(f"{NS}Fee") or 0) for f in root.iter(f"{NS}Fee")}
    return {"ack": ack, "warnings": errors, "fees": {k: v for k, v in fees.items() if v}}


async def add_item(item_xml: str) -> dict:
    """WRITE (creates a live listing). Only called from listings.publish() after APPROVE."""
    root, ack, errors = await trading("AddFixedPriceItem", item_xml)
    return {"ack": ack, "item_id": root.findtext(f"{NS}ItemID"), "warnings": errors}


# ---------------------------------------------------------------- live asks for one exact card

EXCLUDE = re.compile(r"\b(psa|bgs|beckett|cgc|sgc|tag|ace|graded|slab|lot|lots|bundle|proxy|custom|orica|fan ?art|repack|mystery|"
                     r"choose|pick|select your|you pick|digital|code card|online|empty|sleeve|binder|metal card|gold card|"
                     r"jumbo|oversize|damaged|read description|celebrations?|classic collection|25th|anniversary|reprint|replica|"
                     r"japanese|korean|chinese|german|french|italian|spanish|keychain|key chain|skin|sticker|decal|display|case|"
                     r"metal|gold|art card|collector card|glitch|poster|playmat|magnet|acrylic|charm|pin|frame|framed|"
                     r"coin|figure|plush|stand|toploader only|minty|3d|lenticular)\b", re.I)


def _matches(card: dict, title: str) -> bool:
    t = title.lower()
    name_tokens = [w for w in re.split(r"[^a-z0-9]+", (card.get("name") or "").lower()) if len(w) > 1]
    if not all(w in t for w in name_tokens):
        return False
    num = str(card.get("number") or "").lstrip("0") or "0"
    total = card.get("set_total")
    if total:
        return re.search(rf"(?<![0-9a-z])0*{re.escape(num)}\s*/\s*0*{total}(?![0-9])", t, re.I) is not None
    return re.search(rf"(?<![0-9a-z])0*{re.escape(num.lower())}(?![0-9])", t) is not None


async def market_asks(card: dict, limit: int = 100) -> dict:
    """Active fixed-price, ungraded, US listings of this exact card (name + number/total in title).
    Prices include shipping. These are ASKS (what a buyer can pay now), not sales."""
    if not configured():
        return {"available": False, "reason": "eBay app keys not configured"}
    number = f"{card.get('number')}/{card['set_total']}" if card.get("set_total") else str(card.get("number") or "")
    q = f"{card.get('name', '')} {number}".strip()
    cached = cache_get("asks", q)
    if cached is not None:
        return {**cached, "cached": True}
    if not await browse_allowed():
        return {"available": False, "reason": "eBay quota low today: live asks paused to protect the API key"}
    tok = await _token("app")
    note_browse_call()
    try:
        r = await http.client().get(BROWSE_URL, params={
            "q": q, "category_ids": "183454", "limit": limit, "sort": "price",
            "filter": "buyingOptions:{FIXED_PRICE},conditionIds:{4000},itemLocationCountry:US,priceCurrency:USD"},
            headers={"Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
    except httpx.HTTPError as e:
        return {"available": False, "reason": f"eBay Browse failed: {e.__class__.__name__}"}
    if r.status_code != 200:
        return {"available": False, "reason": f"eBay Browse HTTP {r.status_code}"}
    items, seen_total = [], 0
    for it in r.json().get("itemSummaries") or []:
        seen_total += 1
        title = it.get("title", "")
        if EXCLUDE.search(title) or not _matches(card, title):
            continue
        price = float((it.get("price") or {}).get("value") or 0)
        ship_opts = it.get("shippingOptions") or []
        ship = min((float((o.get("shippingCost") or {}).get("value") or 0) for o in ship_opts), default=0.0)
        if price <= 0:
            continue
        items.append({"title": title, "price": round(price + ship, 2), "item_price": price, "shipping": ship,
                      "currency": "USD", "url": it.get("itemWebUrl"), "seller": (it.get("seller") or {}).get("username"),
                      "condition": it.get("condition")})
    items.sort(key=lambda x: x["price"])
    if len(items) >= 4:  # drop accessory-priced stragglers far below the pack
        med = items[len(items) // 2]["price"]
        items = [x for x in items if x["price"] >= 0.3 * med]
    prices = [x["price"] for x in items]
    if not prices:
        out = {"available": False, "reason": f"no matching ungraded listings ({seen_total} results, all filtered)", "query": q}
        cache_put("asks", q, out)  # a definite "none" is an answer too: don't re-ask eBay on every rescan
        return out

    def pct(p: float) -> float:
        k = (len(prices) - 1) * p
        lo, hi = math.floor(k), math.ceil(k)
        return round(prices[lo] + (prices[hi] - prices[lo]) * (k - lo), 2)

    out = {"available": True, "query": q, "n": len(prices), "floor": prices[0], "p25": pct(0.25), "median": pct(0.5),
           "items": items[:8], "filtered_out": seen_total - len(prices)}
    cache_put("asks", q, out)
    return out


# ---------------------------------------------------------------- quota protection (Browse is capped at 5,000 calls/day)

CACHE_TTL_S = 30 * 60
QUOTA_IMAGE_SEARCH_MIN = 300  # below this, skip image search (2nd call per item) to save the rest for real scans
QUOTA_HARD_MIN = 100  # below this, no Browse calls at all; scans say "eBay quota low"
_quota: tuple[int | None, float] = (None, 0.0)


def _cache_file(kind: str, key: str):
    import hashlib
    from pathlib import Path

    d = Path(get_settings().data_dir) / "ebay_cache" / kind
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def cache_get(kind: str, key: str):
    f = _cache_file(kind, key)
    try:
        if f.is_file() and time.time() - f.stat().st_mtime < CACHE_TTL_S:
            return json.loads(f.read_text())
    except (OSError, ValueError):
        pass
    return None


def cache_put(kind: str, key: str, value) -> None:
    try:
        _cache_file(kind, key).write_text(json.dumps(value))
    except OSError:
        pass


async def browse_remaining() -> int | None:
    """Remaining Browse calls today, from eBay's Developer Analytics API (its own quota; checked every 5 minutes)."""
    global _quota
    if _quota[0] is not None and time.time() - _quota[1] < 300:
        return _quota[0]
    if not configured():
        return None
    try:
        tok = await _token("app")
        r = await http.client().get("https://api.ebay.com/developer/analytics/v1_beta/rate_limit/",
                                    params={"api_context": "buy", "api_name": "Browse"},
                                    headers={"Authorization": f"Bearer {tok}"}, timeout=10)
        r.raise_for_status()
        rem = None
        for ctx in r.json().get("rateLimits", []):
            for res in ctx.get("resources", []):
                if res.get("name") == "buy.browse":
                    rem = min(rt.get("remaining", 0) for rt in res.get("rates", [])) if res.get("rates") else None
    except Exception:  # the quota check must never break a scan: fall back to the last known value / "unknown"
        return _quota[0]
    _quota = (rem, time.time())
    return rem


async def browse_allowed(kind: str = "search") -> bool:
    rem = await browse_remaining()
    if rem is None:
        return True  # unknown: don't block real scans
    return rem >= (QUOTA_IMAGE_SEARCH_MIN if kind == "image" else QUOTA_HARD_MIN)


def note_browse_call() -> None:
    global _quota
    if _quota[0] is not None:
        _quota = (_quota[0] - 1, _quota[1])
