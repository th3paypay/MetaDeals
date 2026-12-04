"""Latency/quota caches: fresh card records for 10 min, eBay active listings for 30 min."""

import time

import httpx
import respx

from app.services import catalog, comps, ebay


async def test_fresh_card_record_is_reused_for_ten_minutes(monkeypatch):
    calls = []

    async def get(url):
        calls.append(url)
        return {"id": "base1-4", "name": "Charizard", "pricing": {}}
    monkeypatch.setattr(catalog, "_get", get)
    catalog._card_cache.clear()
    await catalog.get_card("base1-4", fresh=True)
    await catalog.get_card("base1-4", fresh=True)
    assert len(calls) == 1
    catalog._card_at["base1-4"] = time.time() - catalog.FRESH_TTL_S - 1  # older than 10 min: fetch again
    await catalog.get_card("base1-4", fresh=True)
    assert len(calls) == 2
    catalog._card_cache.clear()


async def test_active_listings_are_cached(monkeypatch):
    async def allowed(kind="any"):
        return True

    async def token(scope):
        return "tok"
    monkeypatch.setattr(ebay, "browse_allowed", allowed)
    monkeypatch.setattr(comps, "_ebay_token", token)
    card = {"name": "Charizard", "number": "4", "set_name": "Base Set", "set_total": 102}
    with respx.mock() as m:
        route = m.get(comps.EBAY_BROWSE_URL).mock(return_value=httpx.Response(200, json={"itemSummaries": [
            {"title": "Charizard 4/102 Base Set", "price": {"value": "450", "currency": "USD"}, "itemWebUrl": "u"}]}))
        a, _ = await comps.ebay_active(card)
        b, _ = await comps.ebay_active(card)
    assert a == b and a[0]["price"] == 450.0 and route.call_count == 1


async def test_no_match_asks_are_cached_too(monkeypatch):
    async def allowed(kind="any"):
        return True

    async def token(scope):
        return "tok"
    monkeypatch.setattr(ebay, "configured", lambda: True)
    monkeypatch.setattr(ebay, "browse_allowed", allowed)
    monkeypatch.setattr(ebay, "_token", token)
    card = {"name": "Charizard", "number": "4", "set_total": 102}
    with respx.mock() as m:
        route = m.get(ebay.BROWSE_URL).mock(return_value=httpx.Response(200, json={"itemSummaries": [
            {"title": "Pikachu 58/102 lot", "price": {"value": "5"}}]}))
        a = await ebay.market_asks(card)
        b = await ebay.market_asks(card)
    assert not a["available"] and not b["available"] and b.get("cached") and route.call_count == 1


async def test_prefetch_only_for_a_clear_image_match(monkeypatch):
    from app.services import matcher, pipeline
    fetched = []

    async def detect(img):
        return b"crop"

    async def get_card(cid, fresh=False):
        fetched.append(cid)
        return {"id": cid, "name": "Charizard", "localId": "4", "set": {"cardCount": {"official": 102}}}

    async def asks(card):
        fetched.append("asks:" + card["name"])
        return {"available": False}
    monkeypatch.setattr(matcher, "detect", detect)
    monkeypatch.setattr(catalog, "get_card", get_card)
    monkeypatch.setattr(ebay, "market_asks", asks)

    async def clear(crop, name):
        return {"global": [{"catalog_id": "base1-4", "name": "Charizard", "sim": 0.95}, {"catalog_id": "base4-4", "name": "Charizard", "sim": 0.92}]}
    monkeypatch.setattr(matcher, "search_index", clear)
    assert await pipeline.prefetch_prices(b"img") == "base1-4" and fetched == ["base1-4", "asks:Charizard"]

    async def tie(crop, name):  # reprints within 0.01: don't spend an eBay call on a coin flip
        return {"global": [{"catalog_id": "sv06-130", "name": "X", "sim": 0.957}, {"catalog_id": "me02.5-160", "name": "X", "sim": 0.952}]}
    monkeypatch.setattr(matcher, "search_index", tie)
    fetched.clear()
    assert await pipeline.prefetch_prices(b"img") is None and fetched == []
