"""eBay Browse quota protection (5,000 calls/day): cache, guard, no silent overuse."""

import json
import os

import httpx
import pytest

from app.services import ebay, items


@pytest.fixture
def ebay_on(tmp_path, monkeypatch):
    from app.config import get_settings
    f = tmp_path / "e.json"
    f.write_text(json.dumps({"app_id": "a", "cert_id": "c", "user_token": "u", "oauth_refresh_token": "r"}))
    os.environ["EBAY_SECRETS_FILE"] = str(f)
    get_settings.cache_clear(); ebay._secrets = None; ebay._tokens.clear()
    ebay._tokens["app"] = ("tok", 9e12)
    yield
    os.environ["EBAY_SECRETS_FILE"] = "/nonexistent/ebay.json"
    get_settings.cache_clear(); ebay._secrets = None; ebay._tokens.clear()


def _quota(monkeypatch, remaining):
    monkeypatch.setattr(ebay, "_quota", (remaining, 9e12))


async def test_search_is_cached(ebay_on, tcgdex_mock, monkeypatch):
    _quota(monkeypatch, 4000)
    route = tcgdex_mock.get("https://api.ebay.com/buy/browse/v1/item_summary/search").mock(
        return_value=httpx.Response(200, json={"itemSummaries": [{"itemId": "1", "title": "x", "price": {"value": "5"}}]}))
    params = {"q": "Pyrex bowl quota-test", "limit": 5}
    a = await items._browse(params)
    b = await items._browse(params)
    assert a == b and route.call_count == 1  # second call served from cache


async def test_low_quota_skips_image_search_then_everything(ebay_on, tcgdex_mock, monkeypatch):
    img = tcgdex_mock.post("https://api.ebay.com/buy/browse/v1/item_summary/search_by_image").mock(
        return_value=httpx.Response(200, json={"itemSummaries": []}))
    txt = tcgdex_mock.get("https://api.ebay.com/buy/browse/v1/item_summary/search").mock(
        return_value=httpx.Response(200, json={"itemSummaries": []}))
    _quota(monkeypatch, 250)  # under the image-search reserve
    assert await items._browse_image(b"photo-quota-1") == [] and img.call_count == 0
    await items._browse({"q": "quota-test-2"})
    assert txt.call_count == 1  # text search still allowed
    _quota(monkeypatch, 50)  # under the hard floor
    await items._browse({"q": "quota-test-3"})
    assert txt.call_count == 1  # nothing more spent


async def test_market_asks_reports_quota_low(ebay_on, monkeypatch):
    _quota(monkeypatch, 10)
    out = await ebay.market_asks({"name": "Zzyzx quota", "number": "1", "set_total": 9})
    assert out["available"] is False and "quota" in out["reason"]
