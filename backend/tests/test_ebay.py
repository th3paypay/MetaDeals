"""eBay listing flow with a mocked eBay (TEST FIXTURES — no real eBay calls)."""

import json
import os
from pathlib import Path

import httpx
import pytest

from app.services import ebay, listings

NS = 'xmlns="urn:ebay:apis:eBLBaseComponents"'


@pytest.fixture
def ebay_secrets(tmp_path):
    from app.config import get_settings

    f = tmp_path / "ebay.json"
    f.write_text(json.dumps({"app_id": "APP-TEST", "cert_id": "CERT-TEST", "dev_id": "DEV-TEST", "user_token": "USER-TOKEN-TEST",
                             "oauth_refresh_token": "REFRESH-TEST", "oauth_scope": "", "promo_campaign_id": "999"}))
    os.environ["EBAY_SECRETS_FILE"] = str(f)
    get_settings.cache_clear()
    ebay._secrets = None
    ebay._tokens.clear()
    listings._campaign_cache = None
    yield
    os.environ["EBAY_SECRETS_FILE"] = "/nonexistent/ebay.json"
    get_settings.cache_clear()
    ebay._secrets = None


@pytest.fixture
def ebay_mock(tcgdex_mock, ebay_secrets):
    """Mocks eBay OAuth, Browse and the (ENDED) promo campaign; tests add their own Trading handler."""
    tcgdex_mock.post("https://api.ebay.com/identity/v1/oauth2/token").mock(return_value=httpx.Response(200, json={"access_token": "t", "expires_in": 7200}))
    tcgdex_mock.get("https://api.ebay.com/sell/marketing/v1/ad_campaign/999").mock(return_value=httpx.Response(200, json={"campaignStatus": "ENDED"}))
    tcgdex_mock.get("https://api.ebay.com/buy/browse/v1/item_summary/search").mock(return_value=httpx.Response(200, json={"itemSummaries": [
        {"title": "Charizard 4/102 Base Set Holo", "price": {"value": "300.00", "currency": "USD"}, "itemWebUrl": "https://www.ebay.com/itm/1"}]}))
    return tcgdex_mock


def _trading(calls):
    def handler(request: httpx.Request):
        call = request.headers["X-EBAY-API-CALL-NAME"]
        body = request.content.decode(errors="ignore")
        assert "USER-TOKEN-TEST" in body  # token sent in RequesterCredentials, never elsewhere
        calls.append(call)
        if call == "UploadSiteHostedPictures":
            xml = f'<UploadSiteHostedPicturesResponse {NS}><Ack>Success</Ack><SiteHostedPictureDetails><FullURL>https://i.ebayimg.com/x.jpg</FullURL></SiteHostedPictureDetails></UploadSiteHostedPicturesResponse>'
        elif call in ("VerifyAddFixedPriceItem", "AddFixedPriceItem"):
            assert "<CategoryID>183454</CategoryID>" in body and "<ConditionID>4000</ConditionID>" in body
            assert "<Value>400015</Value>" in body  # LP descriptor
            assert "247407044024" not in body  # forbidden SurePost policy
            assert "<MinimumBestOfferPrice" in body and "BestOfferAutoDecline" not in body
            item = "" if call.startswith("Verify") else "<ItemID>1234567890</ItemID>"
            xml = (f'<{call}Response {NS}><Ack>Warning</Ack><Errors><ErrorCode>23015</ErrorCode><SeverityCode>Warning</SeverityCode>'
                   f'<ShortMessage>Best Offer</ShortMessage></Errors>{item}<Fees><Fee><Name>ListingFee</Name><Fee currencyID="USD">0.0</Fee></Fee></Fees></{call}Response>')
        elif call == "GetItem":
            xml = f'<GetItemResponse {NS}><Ack>Success</Ack><Item><ItemID>1234567890</ItemID><Title>t</Title><SellingStatus><ListingStatus>Active</ListingStatus><CurrentPrice>99.99</CurrentPrice></SellingStatus></Item></GetItemResponse>'
        else:
            xml = f'<{call}Response {NS}><Ack>Failure</Ack></{call}Response>'
        return httpx.Response(200, text=xml)
    return handler


async def _scan(client, auth, tcgdex_mock, condition="LP"):
    from tests.test_api import _jpeg
    r = await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")},
                          data={"hint": "Charizard 4/102", "condition": condition, "variant": "holo"})
    return r.json()


async def test_fee_and_price_helpers():
    f = listings.fee_estimate(100.0, free_shipping=True)
    assert f["fee"] == pytest.approx(0.1325 * 108 + 0.40, abs=0.01)
    assert f["net"] == pytest.approx(100 - f["fee"] - 6.50, abs=0.01)
    assert listings.suggest_price(100.0, "LP") == 84.99
    assert listings.suggest_floor(84.99) == 72.0


def test_title_is_80_chars_and_structured():
    card = {"name": "Charizard", "set_name": "Base Set", "number": "4", "set_total": 102, "variant": "holo"}
    t = listings.build_title(card, "1999", "LP", {"language": "English"})
    assert t == "1999 Pokemon Base Set Charizard 4/102 Holo LP WOTC Vintage"
    long = {**card, "name": "Charizard & Braixen-GX Tag Team Alternate Art Secret", "set_name": "Cosmic Eclipse Extended"}
    assert len(listings.build_title(long, "2019", "NM", None)) <= 80


async def test_draft_preview(client, auth, ebay_mock):
    scan = await _scan(client, auth, ebay_mock)
    assert any(i["kind"] == "active_listing" for i in scan["comps"]["items"])  # Browse asks now appear in comps
    r = await client.post("/api/v1/listings/draft", headers=auth, json={"scan_id": scan["id"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "draft" and d["preview"]["condition"] == "LP"
    assert d["preview"]["promote"] is False and any("campaign ENDED" in n for n in d["preview"]["notes"])
    assert d["preview"]["display"]["footer"].startswith("Say APPROVE")


async def test_approve_gate_and_publish_order(client, auth, ebay_mock):
    scan = await _scan(client, auth, ebay_mock)
    calls: list[str] = []
    ebay_mock.post("https://api.ebay.com/ws/api.dll").mock(side_effect=_trading(calls))

    d = (await client.post("/api/v1/listings/draft", headers=auth, json={"scan_id": scan["id"], "price": 99.99})).json()
    url = f"/api/v1/listings/{d['id']}/approve"
    # wrong word, wrong hash -> refused, nothing sent
    assert (await client.post(url, headers=auth, json={"confirmation": "yes", "preview_hash": d["preview_hash"]})).status_code == 409
    assert (await client.post(url, headers=auth, json={"confirmation": "APPROVE", "preview_hash": "stale"})).status_code == 409
    assert calls == []
    # edit changes the hash; old hash no longer approves
    d2 = (await client.patch(f"/api/v1/listings/{d['id']}", headers=auth, json={"price": 89.99})).json()
    assert d2["preview_hash"] != d["preview_hash"] and d2["preview"]["floor"] < 89.99
    assert (await client.post(url, headers=auth, json={"confirmation": "APPROVE", "preview_hash": d["preview_hash"]})).status_code == 409
    assert calls == []

    res = (await client.post(url, headers=auth, json={"confirmation": "approve", "preview_hash": d2["preview_hash"]})).json()
    assert res["status"] == "listed" and res["item_id"] == "1234567890"
    assert res["url"] == "https://www.ebay.com/itm/1234567890"
    assert calls == ["UploadSiteHostedPictures", "VerifyAddFixedPriceItem", "AddFixedPriceItem", "GetItem"]
    # second approve cannot double-list
    again = await client.post(url, headers=auth, json={"confirmation": "APPROVE", "preview_hash": d2["preview_hash"]})
    assert again.status_code == 409 and calls.count("AddFixedPriceItem") == 1


async def test_verify_failure_stops_before_listing(client, auth, ebay_mock):
    scan = await _scan(client, auth, ebay_mock, condition="NM")
    calls: list[str] = []

    def handler(request):
        call = request.headers["X-EBAY-API-CALL-NAME"]
        calls.append(call)
        if call == "UploadSiteHostedPictures":
            return httpx.Response(200, text=f'<R {NS}><Ack>Success</Ack><SiteHostedPictureDetails><FullURL>https://i/x.jpg</FullURL></SiteHostedPictureDetails></R>')
        return httpx.Response(200, text=f'<R {NS}><Ack>Failure</Ack><Errors><ErrorCode>21919303</ErrorCode><SeverityCode>Error</SeverityCode><ShortMessage>Item specific missing</ShortMessage></Errors></R>')

    ebay_mock.post("https://api.ebay.com/ws/api.dll").mock(side_effect=handler)
    d = (await client.post("/api/v1/listings/draft", headers=auth, json={"scan_id": scan["id"], "price": 50})).json()
    res = (await client.post(f"/api/v1/listings/{d['id']}/approve", headers=auth,
                             json={"confirmation": "APPROVE", "preview_hash": d["preview_hash"]})).json()
    assert res["status"] == "failed" and res["failed_step"] == "VerifyAddFixedPriceItem"
    assert "AddFixedPriceItem" not in calls


async def test_voice_list_then_cancel(client, auth, ebay_mock):
    scan = await _scan(client, auth, ebay_mock)
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "list it for 120", "scan_id": scan["id"]})).json()
    assert v["intent"] == "list_item" and v["draft"]["preview"]["price"] == 120
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "floor 100", "draft_id": v["draft"]["id"]})).json()
    assert v["draft"]["preview"]["floor"] == 100
    v = (await client.post("/api/v1/voice", headers=auth, json={"text": "cancel", "draft_id": v["draft"]["id"]})).json()
    assert v["draft"]["status"] == "cancelled"


async def test_unknown_condition_blocks_draft(client, auth, ebay_mock):
    from tests.test_api import _jpeg
    scan = (await client.post("/api/v1/scans", headers=auth, files={"image": ("c.jpg", _jpeg(), "image/jpeg")},
                              data={"hint": "Charizard 4/102"})).json()
    r = await client.post("/api/v1/listings/draft", headers=auth, json={"scan_id": scan["id"]})
    assert r.status_code == 409 and "Condition needed" in r.json()["detail"]


def test_photo_size_check():
    import io
    from PIL import Image
    def jpg(w, h):
        b = io.BytesIO(); Image.new("RGB", (w, h)).save(b, "JPEG"); return b.getvalue()
    listings.check_photo_size(jpg(630, 880))
    listings.check_photo_size(jpg(500, 300))
    for bad in (jpg(320, 450), b"not an image"):
        try:
            listings.check_photo_size(bad)
            assert False, "should refuse"
        except listings.DraftError as e:
            assert "photo" in str(e).lower()
