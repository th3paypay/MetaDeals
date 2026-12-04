"""Live checks against the real public APIs. Run: pytest -m live"""

import pytest

from app.services import catalog, pricing

pytestmark = pytest.mark.live


@pytest.mark.parametrize("name,number,total,expected", [
    ("Charizard", "4", "102", "base1-4"),
    ("Umbreon VMAX", "215", "203", "swsh7-215"),
    ("Charizard ex", "199", "165", "sv03.5-199"),
])
async def test_live_catalog_match(name, number, total, expected):
    ranked = await catalog.search_cards(name, number, total)
    assert ranked and ranked[0]["catalog_id"] == expected


async def test_live_prices_are_real_and_fresh():
    m = await pricing.market_prices("base1-4", "holo")
    assert m["reference_price_usd"] and m["reference_price_usd"] > 50
    assert any(p["source"].startswith("TCGplayer") for p in m["sources"])
    assert all(not p["is_fixture"] for p in m["sources"])


async def test_live_fx():
    rate, date = await pricing.fx_to_usd("EUR")
    assert rate and 0.5 < rate < 2.0 and date


async def test_live_end_to_end_hint_scan(client, auth):
    r = await client.post("/api/v1/scans", headers=auth, data={"hint": "Umbreon VMAX 215/203", "asking_price": "900"})
    body = r.json()
    assert body["card"]["catalog_id"] == "swsh7-215"
    assert body["market"]["reference_price_usd"] > 0
    assert body["offer"] is not None


async def test_live_ebay_readonly():
    """Read-only checks against the real seller account (skipped when no secrets are mounted)."""
    import os

    from app.config import get_settings
    from app.services import ebay

    os.environ["EBAY_SECRETS_FILE"] = "/run/secrets/ebay.json"
    get_settings.cache_clear()
    ebay._secrets = None
    if not ebay.seller_configured():
        pytest.skip("eBay secrets not mounted")
    acct = await ebay.account_summary()
    assert acct["user_id"]
    sel = await ebay.my_selling(active_limit=1)
    assert sel["active_total"] >= 0
    asks = await ebay.browse_search("Charizard 4/102 Base Set", limit=3)
    assert asks and all(a["price"] > 0 for a in asks)
