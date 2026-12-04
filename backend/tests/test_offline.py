"""Catalog outage resilience (TCGdex down, e.g. its certificate expired)."""

import json
import os

import pytest

from app.services import catalog


@pytest.fixture
def fake_index(monkeypatch):
    from app.services import matcher
    meta = [{"id": "base1-4", "name": "Charizard", "number": "4", "image": "https://assets.tcgdex.net/en/base/base1/4"},
            {"id": "base4-4", "name": "Charizard", "number": "4", "image": "https://assets.tcgdex.net/en/base/base4/4"},
            {"id": "base1-58", "name": "Pikachu", "number": "58", "image": "https://assets.tcgdex.net/en/base/base1/58"}]
    monkeypatch.setattr(matcher, "_load_index", lambda: (None, meta, [matcher._norm(m["name"]) for m in meta], 0))


@pytest.fixture
def tcgdex_down(monkeypatch):
    async def down(url, params=None):
        raise catalog.CatalogError("catalog request failed: ConnectError")
    monkeypatch.setattr(catalog, "_get", down)
    catalog._card_cache.clear()


async def test_get_card_saves_and_serves_saved_copy(monkeypatch, fake_index):
    async def up(url, params=None):
        return {"id": "base1-4", "name": "Charizard", "localId": "4", "pricing": {"tcgplayer": {"unit": "USD"}}, "set": {"name": "Base Set"}}
    monkeypatch.setattr(catalog, "_get", up)
    catalog._card_cache.clear()
    assert (await catalog.get_card("base1-4", fresh=True))["set"]["name"] == "Base Set"

    async def down(url, params=None):
        raise catalog.CatalogError("down")
    monkeypatch.setattr(catalog, "_get", down)
    assert "_offline" not in await catalog.get_card("base1-4", fresh=True)  # within 10 min: the live record is reused
    catalog._card_cache.clear()  # later: the saved copy stands in
    rec = await catalog.get_card("base1-4", fresh=True)
    assert rec["set"]["name"] == "Base Set" and rec["_offline"]["source"] == "saved copy"


async def test_get_card_falls_back_to_index_without_prices(fake_index, tcgdex_down):
    rec = await catalog.get_card("base1-58", fresh=True)
    assert rec["name"] == "Pikachu" and rec["pricing"] == {} and "local index" in rec["_offline"]["source"]
    with pytest.raises(catalog.CatalogError):
        await catalog.get_card("nope-1", fresh=True)


async def test_search_falls_back_to_local_index(fake_index, tcgdex_down):
    hits = await catalog.search_cards("Charizard", "4")
    assert {h["catalog_id"] for h in hits} == {"base1-4", "base4-4"} and all(h["offline"] for h in hits)
    assert (await catalog.search_cards("Pikachu", "58"))[0]["catalog_id"] == "base1-58"


async def test_listing_refused_while_prices_unverified(client, auth, tcgdex_mock, tmp_path):
    from app.config import get_settings
    from app.db import sessionmaker
    from app.models import Scan
    from app.services import ebay, listings

    f = tmp_path / "e.json"
    f.write_text(json.dumps({"app_id": "a", "cert_id": "c", "user_token": "u", "oauth_refresh_token": "r"}))
    os.environ["EBAY_SECRETS_FILE"] = str(f)
    get_settings.cache_clear(); ebay._secrets = None
    try:
        img = tmp_path / "x.jpg"; img.write_bytes(b"\xff\xd8\xff")
        async with sessionmaker()() as db:
            scan = Scan(source="test", status="complete", image_path=str(img), result={
                "card": {"name": "Charizard", "number": "4", "catalog_id": "base1-4"}, "identification": {"confidence": 0.95},
                "condition": {"grade_estimate": "NM", "confidence": 0.9}, "market": {"reference_price_usd": 40.0, "offline": True}})
            db.add(scan); await db.commit()
            with pytest.raises(listings.DraftError, match="offline"):
                await listings.create_draft(db, scan)
    finally:
        os.environ["EBAY_SECRETS_FILE"] = "/nonexistent/ebay.json"
        get_settings.cache_clear(); ebay._secrets = None


async def test_circuit_breaker_fails_fast_after_connect_error(monkeypatch):
    import httpx

    from app.services import http

    calls = []

    class FakeClient:
        async def get(self, url, params=None):
            calls.append(url)
            raise httpx.ConnectError("certificate has expired")

    monkeypatch.setattr(http, "client", lambda: FakeClient())
    monkeypatch.setattr(catalog, "_down_until", 0.0)
    with pytest.raises(catalog.CatalogError):
        await catalog._get("https://api.tcgdex.net/v2/en/cards/base1-4")
    assert len(calls) == 1 and catalog.catalog_down()  # no retries on a connect/TLS failure
    with pytest.raises(catalog.CatalogError, match="circuit open"):
        await catalog._get("https://api.tcgdex.net/v2/en/cards/base1-2")
    assert len(calls) == 1  # second call never touched the network
    monkeypatch.setattr(catalog, "_down_until", 0.0)
